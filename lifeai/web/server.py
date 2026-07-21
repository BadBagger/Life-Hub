"""FastAPI backend for the Life Hub web/desktop UI.

Reuses the existing db / ai_provider / relay / chat modules as-is -- this
is a thin HTTP layer over the same logic the terminal REPL already used.
Conversation state (messages, relay session) lives in memory for the
lifetime of the server process; the on-disk conversation.json history is
still read/written so a restart doesn't lose context.
"""

from __future__ import annotations

import base64
import json
import queue
import sys
import threading
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import auth
from .. import db
from ..chat import (
    DEFAULT_HISTORY_PATH,
    _load_history,
    _provider_label,
    _save_history,
    _system_prompt,
    handle_user_message,
)
from ..cli import DEFAULT_DATABASE, _build_provider_pool
from ..providers.provider_pool import ProviderExhaustedError
from ..relay import PROGRESS_MARKER, RelaySession

STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_AUTH_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "auth.json"
DEFAULT_UPLOAD_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "uploads"

_ALLOWED_IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
_MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB -- generous for a phone photo, bounded so a
# mistaken/huge upload can't fill the disk or blow past a provider's request size limit


# Request bodies -- these must live at module scope, not nested inside
# create_app(). With `from __future__ import annotations`, FastAPI resolves
# parameter annotations like `body: FridgeAdd` as strings against the
# endpoint function's *module* globals; a class defined inside create_app()
# isn't reachable that way, so FastAPI silently fails to treat it as a JSON
# body and instead expects "body" as a query parameter (422 "Field required").


class FridgeAdd(BaseModel):
    name: str
    quantity: float = 1
    unit: str = ""
    expires_on: str | None = None
    notes: str = ""


class CleanAdd(BaseModel):
    name: str
    area: str = ""
    frequency_days: int
    notes: str = ""


class WorkAdd(BaseModel):
    title: str
    due_at: str | None = None
    notes: str = ""


class Attachment(BaseModel):
    path: str
    kind: str  # "image" or "file"
    mime_type: str
    filename: str


class ChatMessage(BaseModel):
    message: str
    attachment: Attachment | None = None


class LoginRequest(BaseModel):
    pin: str


class _AppState:
    """Everything that needs to persist across requests, built once at startup."""

    def __init__(
        self,
        *,
        database: Path,
        history_path: Path,
        auth_path: Path,
        upload_dir: Path,
        trust_localhost: bool,
    ) -> None:
        self.database = database
        self.history_path = history_path
        self.upload_dir = upload_dir
        self.trust_localhost = trust_localhost
        self.lock = threading.Lock()  # conversation state isn't safe for concurrent requests

        self.pin, self.auth_secret = auth.load_or_create_pin(auth_path)

        db.initialize_database(db.connect(database))

        try:
            self.provider = _build_provider_pool()
            self.provider_error: str | None = None
        except RuntimeError as exc:
            self.provider = None
            self.provider_error = str(exc)

        saved = _load_history(history_path)
        self.messages: list[dict[str, Any]] = [
            {"role": "system", "content": _system_prompt()},
            *saved,
        ]
        self.relay_session = RelaySession()

    def connect(self):
        return db.connect(self.database)


def create_app(
    *,
    database: Path | None = None,
    history_path: Path | None = None,
    auth_path: Path | None = None,
    upload_dir: Path | None = None,
    trust_localhost: bool = False,
) -> FastAPI:
    state = _AppState(
        database=database or DEFAULT_DATABASE,
        history_path=history_path or DEFAULT_HISTORY_PATH,
        auth_path=auth_path or DEFAULT_AUTH_PATH,
        upload_dir=upload_dir or DEFAULT_UPLOAD_DIR,
        trust_localhost=trust_localhost,
    )

    app = FastAPI(title="Life Hub")
    app.state.lifehub = state

    # ---- PIN gate -------------------------------------------------------------
    # Runs before every request. The server binds 0.0.0.0 so it's reachable
    # from a phone on the same wifi network -- without this, anyone on that
    # network gets full read/write access plus the ability to route messages
    # through Claude Code/Codex/HomeMind (real command execution on this PC).
    #
    # When trust_localhost is set (the desktop app only -- see desktop.py),
    # requests from 127.0.0.1/::1 skip the PIN entirely: pywebview's window
    # always talks to 127.0.0.1, and if you're already sitting at this PC
    # running the desktop launcher, prompting for a PIN protects against
    # nothing a phone/LAN client couldn't already be blocked from. A request
    # from any other IP -- i.e. your phone over wifi -- still requires it.

    @app.middleware("http")
    async def require_pin(request: Request, call_next):
        if request.url.path == "/api/login":
            return await call_next(request)

        if state.trust_localhost and request.client and request.client.host in ("127.0.0.1", "::1"):
            return await call_next(request)

        cookie = request.cookies.get(auth.COOKIE_NAME)
        if auth.is_valid_cookie(cookie, state.pin, state.auth_secret):
            return await call_next(request)

        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "PIN required"}, status_code=401)
        return HTMLResponse(auth.LOGIN_PAGE_HTML)

    @app.post("/api/login")
    def login(body: LoginRequest) -> JSONResponse:
        if not auth.is_correct_pin(body.pin, state.pin):
            raise HTTPException(401, "Incorrect PIN")
        response = JSONResponse({"ok": True})
        response.set_cookie(
            auth.COOKIE_NAME,
            auth.cookie_value(state.pin, state.auth_secret),
            max_age=auth.COOKIE_MAX_AGE,
            httponly=True,
            samesite="lax",
        )
        return response

    # ---- dashboard data -----------------------------------------------------

    @app.get("/api/dashboard")
    def get_dashboard() -> dict[str, Any]:
        connection = state.connect()
        try:
            return {
                "fridge": db.list_fridge_items(connection),
                "cleaning": db.list_cleaning_tasks(connection),
                "work": db.list_work_items(connection),
                "briefing": db.build_briefing(connection),
                "provider_label": (
                    _provider_label(state.provider) if state.provider else None
                ),
                "provider_error": state.provider_error,
            }
        finally:
            connection.close()

    # ---- fridge ---------------------------------------------------------------

    @app.post("/api/fridge")
    def add_fridge(body: FridgeAdd) -> dict[str, Any]:
        connection = state.connect()
        try:
            item_id = db.add_fridge_item(
                connection,
                name=body.name,
                quantity=body.quantity,
                unit=body.unit,
                expires_on=body.expires_on,
                notes=body.notes,
            )
        except db.LifeHubError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            connection.close()
        return {"item_id": item_id}

    @app.post("/api/fridge/{item_id}/consume")
    def consume_fridge(item_id: str) -> dict[str, Any]:
        connection = state.connect()
        try:
            db.consume_fridge_item(connection, item_id)
        except db.LifeHubError as exc:
            raise HTTPException(404, str(exc)) from exc
        finally:
            connection.close()
        return {"status": "consumed"}

    # ---- cleaning ---------------------------------------------------------------

    @app.post("/api/clean")
    def add_clean(body: CleanAdd) -> dict[str, Any]:
        connection = state.connect()
        try:
            task_id = db.add_cleaning_task(
                connection,
                name=body.name,
                area=body.area,
                frequency_days=body.frequency_days,
                notes=body.notes,
            )
        except db.LifeHubError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            connection.close()
        return {"task_id": task_id}

    @app.post("/api/clean/{task_id}/done")
    def done_clean(task_id: str) -> dict[str, Any]:
        connection = state.connect()
        try:
            db.mark_cleaning_done(connection, task_id)
        except db.LifeHubError as exc:
            raise HTTPException(404, str(exc)) from exc
        finally:
            connection.close()
        return {"status": "done"}

    # ---- work ---------------------------------------------------------------

    @app.post("/api/work")
    def add_work(body: WorkAdd) -> dict[str, Any]:
        connection = state.connect()
        try:
            item_id = db.add_work_item(
                connection, title=body.title, due_at=body.due_at, notes=body.notes
            )
        except db.LifeHubError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            connection.close()
        return {"item_id": item_id}

    @app.post("/api/work/{item_id}/done")
    def done_work(item_id: str) -> dict[str, Any]:
        connection = state.connect()
        try:
            db.mark_work_done(connection, item_id)
        except db.LifeHubError as exc:
            raise HTTPException(404, str(exc)) from exc
        finally:
            connection.close()
        return {"status": "done"}

    # ---- uploads (mic/photo/file attachments) --------------------------------

    @app.post("/api/upload")
    async def upload(file: UploadFile) -> dict[str, Any]:
        state.upload_dir.mkdir(parents=True, exist_ok=True)
        ext = Path(file.filename or "").suffix
        dest = state.upload_dir / f"{uuid.uuid4().hex}{ext}"

        size = 0
        with dest.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > _MAX_UPLOAD_BYTES:
                    out.close()
                    dest.unlink(missing_ok=True)
                    raise HTTPException(413, "File too large (max 15MB)")
                out.write(chunk)

        mime_type = file.content_type or "application/octet-stream"
        kind = "image" if mime_type in _ALLOWED_IMAGE_TYPES else "file"
        return {
            "path": str(dest),
            "filename": file.filename or dest.name,
            "kind": kind,
            "mime_type": mime_type,
        }

    def _resolve_attachment_path(attachment: Attachment) -> Path:
        """Confirm a chat request's attachment path is actually one this
        server saved, not an arbitrary path the client supplied. The path
        round-trips through the client between /api/upload and /api/chat,
        so a buggy or malicious client could otherwise point this at any
        file on disk -- which would then get read and either embedded as
        image data or hand a real filesystem path to Claude Code/Codex.
        """
        resolved = Path(attachment.path).resolve()
        upload_dir_resolved = state.upload_dir.resolve()
        if upload_dir_resolved not in resolved.parents:
            raise HTTPException(400, "invalid attachment path")
        if not resolved.is_file():
            raise HTTPException(400, "attachment file not found")
        return resolved

    # ---- chat ---------------------------------------------------------------

    @app.get("/api/chat/history")
    def chat_history() -> dict[str, Any]:
        with state.lock:
            visible = [m for m in state.messages if m.get("role") in ("user", "assistant")]
        return {"messages": visible, "backend": state.relay_session.backend}

    @app.post("/api/chat")
    def chat(body: ChatMessage) -> StreamingResponse:
        """Stream progress as it happens instead of blocking silently.

        Relay backends (Claude Code, Codex, HomeMind) can take anywhere from
        a few seconds to over a minute -- with a plain request/response the
        client had nothing to show but a static "..." for the whole wait.
        handle_user_message already emits intermediate status lines via
        print_fn as they happen (e.g. "[Codex | starting new session...]");
        this forwards each one to the client immediately over
        text/event-stream instead of batching them all into the final JSON
        body, so the UI can show live progress and an elapsed timer.
        """
        text = body.message.strip()
        if not text and not body.attachment:
            raise HTTPException(400, "message or attachment is required")

        # Attachments are handled two ways, both from the same upload:
        #   - image_data (base64) is passed to handle_user_message so the
        #     internal AI providers (Ollama/OpenAI/Claude) can actually see
        #     it via their vision APIs -- built here, not in chat.py, since
        #     reading the file and validating its path is a web-layer concern.
        #   - a short note with the real file path is appended to the prompt
        #     text itself, so relay-routed messages (Claude Code/Codex/
        #     HomeMind -- CLI agents with real filesystem access) can open
        #     and look at the file directly rather than needing vision.
        image_data: dict[str, str] | None = None
        if body.attachment:
            resolved = _resolve_attachment_path(body.attachment)
            if body.attachment.kind == "image":
                image_data = {
                    "mime_type": body.attachment.mime_type,
                    "base64": base64.b64encode(resolved.read_bytes()).decode("ascii"),
                }
            note = f"[Attached {body.attachment.kind}: {body.attachment.filename} at {resolved}]"
            text = f"{text}\n\n{note}" if text else note

        def event_stream():
            events: queue.Queue[tuple[str, Any]] = queue.Queue()

            def _print(line: str) -> None:
                # See relay.PROGRESS_MARKER -- transient status ("[Routing to
                # Codex]", "[Claude] Waiting for response to start...") is
                # tagged so it can go to a live-updating ticker on the client
                # instead of becoming a permanent chat bubble. Everything
                # else (actual replies, real errors) persists as before.
                if line.startswith(PROGRESS_MARKER):
                    events.put(("progress", line[len(PROGRESS_MARKER):]))
                else:
                    # Include the backend alongside the text, not just in the
                    # final "done" event: the client only learns the backend
                    # from "done", which arrives *after* the actual reply
                    # content for relay-routed messages (their reply IS a
                    # "line" event, not "done".reply) -- rendering that
                    # bubble before "done" fires meant it fell back to
                    # whatever backend the *previous* turn had, mislabeling
                    # e.g. a Claude Code reply as "Codex" if the prior
                    # message happened to be routed there. state.relay_
                    # session.backend is already correct by this point --
                    # route_and_dispatch sets it before invoking the backend.
                    events.put(("line", {"text": line, "backend": state.relay_session.backend}))

            def worker() -> None:
                with state.lock:
                    if state.provider is None:
                        events.put((
                            "error",
                            state.provider_error
                            or "No AI provider configured. Set ANTHROPIC_API_KEY or OPENAI_API_KEY.",
                        ))
                        events.put(("__end__", None))
                        return
                    connection = state.connect()
                    try:
                        reply = handle_user_message(
                            connection,
                            state.provider,
                            state.messages,
                            state.relay_session,
                            text,
                            print_fn=_print,
                            image_data=image_data,
                        )
                    except ProviderExhaustedError as exc:
                        events.put(("error", f"All providers are rate-limited: {exc}"))
                        events.put(("__end__", None))
                        return
                    except Exception as exc:  # noqa: BLE001 -- surface any backend failure to the UI
                        events.put(("error", f"Backend error: {exc}"))
                        events.put(("__end__", None))
                        return
                    finally:
                        connection.close()
                    _save_history(state.history_path, state.messages)

                events.put((
                    "done",
                    {
                        "reply": reply,
                        "backend": state.relay_session.backend,
                        "provider_label": _provider_label(state.provider),
                    },
                ))
                events.put(("__end__", None))

            threading.Thread(target=worker, daemon=True).start()

            while True:
                kind, payload = events.get()
                if kind == "__end__":
                    break
                yield f"data: {json.dumps({'type': kind, 'payload': payload})}\n\n"

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ---- static frontend -----------------------------------------------------

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    # Must be served from "/" (not "/static/service-worker.js") -- a service
    # worker's default scope is the directory of its own URL, so serving it
    # from under /static/ would only ever let it control /static/* requests,
    # not the app shell at "/" that actually needs it for PWA installability.
    @app.get("/service-worker.js")
    def service_worker() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "service-worker.js",
            media_type="application/javascript",
        )

    return app


def run(
    *,
    host: str = "127.0.0.1",
    port: int = 8791,
    database: Path | None = None,
    auth_path: Path | None = None,
) -> None:
    import uvicorn

    # Lazy imports -- avoid a module-load-time circular import with desktop.py.
    from ..desktop import _tailscale_ip, start_https_listener

    app = create_app(database=database, auth_path=auth_path)
    state: _AppState = app.state.lifehub
    print(f"Life Hub running at http://{host}:{port}  (Ctrl+C to stop)", file=sys.stderr)

    https = start_https_listener(app, preferred_port=port + 1)
    if https:
        hostname, https_port = https
        print(
            f"Away from home: https://{hostname}:{https_port}  (via Tailscale, works anywhere)",
            file=sys.stderr,
        )
    else:
        tailscale_ip = _tailscale_ip()
        if tailscale_ip:
            print(
                f"Away from home: http://{tailscale_ip}:{port}  (via Tailscale, works anywhere)",
                file=sys.stderr,
            )
    print(f"PIN: {state.pin}", file=sys.stderr)
    uvicorn.run(app, host=host, port=port, log_level="warning")
