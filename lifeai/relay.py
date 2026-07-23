"""Session-based relay: route chat messages to Claude Code CLI, Codex CLI,
HomeMind, or the internal life-hub tools.

How routing works
-----------------
Every message is classified into one of five destinations:

  internal    -- fridge / cleaning / work / briefing (handled by existing tools)
  homemind    -- leads, outreach, website, agency work (HomeMind CLI)
  claude_code -- general coding, scripts, Python, automation, web dev
  codex       -- phone / Android / iOS / React Native / Flutter / mobile

Routing is sticky: once a backend session is active, subsequent messages go
to the same backend unless the router detects a clear switch signal ("stop
session", "switch to claude", explicit internal keywords, etc.).

Backend invocation
------------------
Both CLIs run as subprocesses with JSON/JSONL streaming output so results
flow back into the hub window without opening a separate terminal.

  Claude Code: claude.exe -p --output-format stream-json [--session-id / --resume] "prompt"
  Codex:       npx @openai/codex exec [--json] "prompt"
               npx @openai/codex exec resume <id> --json "prompt"
  HomeMind:    python -m homemind <command>

Claude Code always tries the headless CLI subprocess first -- it works
whether the CLI is authenticated via `claude login` (an existing Claude
subscription) or ANTHROPIC_API_KEY, since `claude -p` itself resolves
either. Desktop-app UI automation (relay_ui.py) is only a fallback for
when the CLI executable can't be found at all, or the subprocess reports
it isn't authenticated -- never the default path.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

# ---------------------------------------------------------------------------
# Progress vs. content
# ---------------------------------------------------------------------------
#
# Every backend reports two different kinds of thing through print_fn:
# transient progress ("[Routing to Codex]", "[Claude] Waiting for response to
# start...") and the actual reply. Both used to look identical to callers --
# a plain string -- which forced a bad choice: either drop progress entirely
# (silent multi-second wait) or persist it (permanent clutter, one bubble per
# status line, exactly what it looked like piling up in the screenshot that
# prompted this). PROGRESS_MARKER lets a caller tell the two apart: prefix a
# line with it to mean "transient -- show it live, never persist it". A
# consuming layer (server.py's SSE stream) strips the marker and routes
# marked lines to a live-updating status ticker instead of the permanent
# chat log; unmarked lines (actual replies, real errors) are persisted as
# before. The terminal REPL doesn't do this stripping -- print(marker + text)
# just shows the marker's raw characters, an acceptable minor cosmetic
# artifact in the less-used terminal path.
PROGRESS_MARKER = "\x00PROGRESS\x00"


def _progress(print_fn: Callable[[str], None], text: str) -> None:
    print_fn(PROGRESS_MARKER + text)


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

def _find_claude_exe() -> Path | None:
    """Locate the Claude Code executable.

    Tries (in order):
    1. PATH — works if the user has claude on their PATH.
    2. The AppData\\Roaming junction — this is a package junction on Windows
       and Python 3.14's Path.is_dir() does not follow it, so we fall through
       to the resolved LocalCache target instead.
    3. The resolved LocalCache\\Packages target of that junction.
    """
    import shutil, os

    on_path = shutil.which("claude")
    if on_path:
        return Path(on_path)

    # The Roaming path is a junction; os.path.realpath resolves it.
    roaming = r"C:\Users\KyleB\AppData\Roaming\Claude\claude-code"
    real_root = Path(os.path.realpath(roaming))
    if real_root != Path(roaming) and real_root.is_dir():
        candidates = sorted(real_root.glob("*/claude.exe"), reverse=True)
        if candidates:
            return candidates[0]

    # Direct LocalCache fallback for Windows Store / MSIX package installs.
    import glob as _glob
    pattern = r"C:\Users\KyleB\AppData\Local\Packages\Claude_*\LocalCache\Roaming\Claude\claude-code\*\claude.exe"
    hits = sorted(_glob.glob(pattern), reverse=True)
    if hits:
        return Path(hits[0])

    return None


CLAUDE_EXE: Path | None = _find_claude_exe()
HOMEMIND_ROOT = Path(
    r"C:\Users\KyleB\Documents\Codex\2026-07-16\system-prompt-homemind-web-improvement-agency"
)


def _resolve_windows_shim(name: str) -> str:
    """Resolve a command name to its full path, following Windows .cmd shims.

    subprocess.Popen(["npx", ...], shell=False) fails with WinError 2 on
    Windows: npx is installed as npx.cmd (a batch-file shim, not a real
    .exe), and CreateProcess -- unlike cmd.exe -- doesn't consult PATHEXT
    to resolve a bare name to its .cmd/.bat variant. shutil.which() does
    that resolution (it checks PATHEXT itself), so use its result when
    available; fall back to the bare name otherwise so behavior degrades
    to the previous (broken-on-Windows-shims, fine-elsewhere) behavior
    rather than raising here.
    """
    import shutil

    resolved = shutil.which(name)
    return resolved or name


def _shorten(text: str, limit: int) -> str:
    """Collapse newlines and truncate for a single-line progress display."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"

# ---------------------------------------------------------------------------
# Routing — explicit override patterns (always respected, no AI needed)
# ---------------------------------------------------------------------------

_STOP_RE = re.compile(
    r"\b(stop session|end session|go back|switch to internal|switch to home|"
    r"cancel session|reset|back to hub|back to life hub)\b",
    re.IGNORECASE,
)
_SWITCH_CLAUDE_RE = re.compile(
    r"\b(switch to claude|use claude|claude code please|ask claude|tell claude|"
    r"have claude|get claude to)\b",
    re.IGNORECASE,
)
_SWITCH_CODEX_RE = re.compile(
    r"\b(switch to codex|use codex|open codex|ask codex|codex please|tell codex|"
    r"have codex|get codex to)\b",
    re.IGNORECASE,
)
_SWITCH_HOMEMIND_RE = re.compile(
    r"\b(switch to homemind|use homemind|ask homemind|open homemind|tell homemind|"
    r"have homemind|get homemind to)\b",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# AI classifier — understands intent rather than keyword-matching
# ---------------------------------------------------------------------------

_CLASSIFIER_SYSTEM = """You are a routing assistant for a personal AI hub called Life Hub.
Your only job is to read the user's message and decide which backend should handle it.

The four destinations are:

  internal    — personal life management: what's in the fridge, food expiring,
                cleaning tasks (vacuum, mop, laundry, dishes), recurring chores,
                work todo items / deadlines, and daily briefings about all three.

  claude_code — any software development or technical work: building a feature,
                changing something in a website or app, writing or editing code,
                fixing a bug, setting something up, working on a file or project,
                technical questions, automation. If the job involves a computer
                doing work on a codebase, this is it.

  codex       — specifically mobile or phone app development: Android, iOS,
                React Native, Flutter, Swift, Kotlin. Use this when the task is
                explicitly about a phone/tablet native app.

  homemind    — business lead generation and agency work: reaching out to local
                businesses, starter website pitches, prospect research, outreach
                drafts, checking which leads are ready to contact, business
                findings and audits.

Current active session: {current}

If a session is already active (not "internal"), lean toward keeping it unless
the message is clearly asking for something different.

Respond with JSON only — no explanation, no markdown:
{{"destination": "internal" | "claude_code" | "codex" | "homemind", "reason": "one short sentence"}}"""


def _ai_classify(message: str, current: str) -> str:
    """Use a small fast model to classify intent. Falls back to sticky/internal on error."""
    # Try OpenAI first (gpt-4o-mini is cheap and fast for this).
    openai_key = os.environ.get("OPENAI_API_KEY")
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY")

    prompt = _CLASSIFIER_SYSTEM.format(current=current or "internal")

    if openai_key:
        try:
            from openai import OpenAI
            client = OpenAI(api_key=openai_key)
            resp = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": message},
                ],
                max_tokens=60,
                temperature=0,
            )
            raw = resp.choices[0].message.content or ""
            data = json.loads(raw.strip())
            dest = data.get("destination", "")
            if dest in {"internal", "claude_code", "codex", "homemind"}:
                return dest
        except Exception:  # noqa: BLE001
            pass

    if anthropic_key:
        try:
            import anthropic
            client = anthropic.Anthropic(api_key=anthropic_key)
            resp = client.messages.create(
                model="claude-haiku-4-5-20251001",
                max_tokens=60,
                system=prompt,
                messages=[{"role": "user", "content": message}],
            )
            raw = resp.content[0].text if resp.content else ""
            data = json.loads(raw.strip())
            dest = data.get("destination", "")
            if dest in {"internal", "claude_code", "codex", "homemind"}:
                return dest
        except Exception:  # noqa: BLE001
            pass

    # Fallback: keep current session, or internal.
    return current if current in {"claude_code", "codex", "homemind"} else "internal"


def _classify(message: str, current: str) -> str:
    """Classify a message into a routing destination.

    Explicit override commands are handled instantly with regex. Everything
    else goes to the AI classifier so intent — not surface keywords — decides.
    """
    # Explicit imperative overrides — always respected.
    if _STOP_RE.search(message):
        return "internal"
    if _SWITCH_CLAUDE_RE.search(message):
        return "claude_code"
    if _SWITCH_CODEX_RE.search(message):
        return "codex"
    if _SWITCH_HOMEMIND_RE.search(message):
        return "homemind"

    return _ai_classify(message, current)


# ---------------------------------------------------------------------------
# Session state
# ---------------------------------------------------------------------------

@dataclass
class RelaySession:
    backend: str = "internal"          # current destination
    claude_session_id: str = ""        # UUID used with --session-id / --resume
    codex_session_id: str = ""         # Codex session UUID from JSONL events
    work_dir: Path = field(default_factory=Path.cwd)


# ---------------------------------------------------------------------------
# Backend: Claude Code CLI
# ---------------------------------------------------------------------------

_CLAUDE_AUTH_FALLBACK_NOTICE = (
    "[Claude Code CLI isn't authenticated for headless mode — falling back to "
    "desktop-app automation for this reply.]\n"
    "Fix (one-time, in your own terminal, not here): run `claude login` and "
    "sign in with your Claude account, OR set ANTHROPIC_API_KEY:\n"
    "  setx ANTHROPIC_API_KEY \"sk-ant-...\"  (get a key at console.anthropic.com)\n"
    "Once either is done, Claude Code routes headlessly — no window, no automation."
)


def _run_claude_code(
    message: str,
    session: RelaySession,
    *,
    print_fn: Callable[[str], None],
) -> None:
    """
    Send a message to Claude Code.

    Strategy:
    1. Always try the CLI subprocess first (`claude -p`) — it authenticates
       via whatever the CLI itself already has, `claude login` (subscription
       OAuth) or ANTHROPIC_API_KEY, so this works without any code here
       needing to know which one is configured.
    2. Fall back to automating the Claude desktop-app window only if the CLI
       executable can't be found, or the subprocess reports it isn't
       authenticated.
    """
    exe = CLAUDE_EXE
    if exe is None:
        _progress(
            print_fn,
            "[Claude Code CLI not found — using desktop app automation instead. "
            "Install Claude Code or add it to PATH to enable headless mode.]",
        )
        from . import relay_ui
        relay_ui.send_and_receive(message, print_fn=print_fn)
        return

    if not session.claude_session_id:
        session.claude_session_id = str(uuid.uuid4())
        resume_args: list[str] = ["--session-id", session.claude_session_id]
    else:
        resume_args = ["--resume", session.claude_session_id]

    cmd = [
        str(exe),
        "-p",
        "--verbose",
        "--output-format", "stream-json",
        *resume_args,
        message,
    ]

    _progress(print_fn, f"[Claude Code | session {session.claude_session_id[:8]}...]")
    auth_failed = [False]

    def _mark_auth_failed() -> None:
        auth_failed[0] = True

    def _parser(line: str, pf: Callable[[str], None]) -> None:
        _parse_claude_json(line, pf, _mark_auth_failed)

    _stream_subprocess(
        cmd,
        cwd=session.work_dir,
        print_fn=print_fn,
        parser=_parser,
        on_auth_failure=_mark_auth_failed,
    )

    if auth_failed[0]:
        print_fn(_CLAUDE_AUTH_FALLBACK_NOTICE)
        from . import relay_ui
        relay_ui.send_and_receive(message, print_fn=print_fn)


def _parse_claude_json(
    line: str,
    print_fn: Callable[[str], None],
    on_auth_failure: Callable[[], None],
) -> None:
    """Extract assistant text and play-by-play progress from a Claude Code
    stream-json event line.

    Content blocks inside "assistant" events follow the standard Anthropic
    Messages API content-block schema. Alongside {"type":"text",...} blocks
    (the reply text), tool use shows up as {"type":"tool_use","name":...,
    "input":{...}} -- surfacing those gives a step-by-step activity view
    similar to what Claude Code's own UI shows, instead of a silent wait
    followed by one final reply.
    """
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        # Plain-text lines from the CLI (e.g. "Not logged in") — surface them.
        stripped = line.strip()
        if stripped:
            print_fn(stripped)
        return
    if event.get("type") == "assistant":
        message = event.get("message", {})
        for block in message.get("content", []):
            block_type = block.get("type")
            if block_type == "text" and block.get("text"):
                print_fn(block["text"])
            elif block_type == "tool_use":
                name = block.get("name", "tool")
                summary = _shorten(json.dumps(block.get("input", {})), 120)
                _progress(print_fn, f"[Claude Code] using {name}: {summary}")
    elif event.get("type") == "result" and event.get("is_error"):
        result = event.get("result", "unknown")
        if "not logged in" in result.lower() or "login" in result.lower():
            on_auth_failure()
        else:
            print_fn(f"[Claude Code error: {result}]")


# ---------------------------------------------------------------------------
# Backend: OpenAI Codex CLI
# ---------------------------------------------------------------------------

def _run_codex(
    message: str,
    session: RelaySession,
    *,
    print_fn: Callable[[str], None],
) -> None:
    """Send a message to the Codex CLI and stream the response."""
    npx = _resolve_windows_shim("npx")
    if not session.codex_session_id:
        cmd = [npx, "--yes", "@openai/codex", "exec", "--json", message]
        _progress(print_fn, "[Codex | starting new session...]")
    else:
        cmd = [
            npx, "--yes", "@openai/codex",
            "exec", "resume", session.codex_session_id,
            "--json", message,
        ]
        _progress(print_fn, f"[Codex | session {session.codex_session_id[:8]}...]")

    captured_id: list[str] = []

    def _parser(line: str, pf: Callable[[str], None]) -> None:
        _parse_codex_jsonl(line, pf, captured_id)

    _stream_subprocess(cmd, cwd=session.work_dir, print_fn=print_fn, parser=_parser)

    if captured_id and not session.codex_session_id:
        session.codex_session_id = captured_id[0]
        _progress(print_fn, f"[Codex session started: {session.codex_session_id[:8]}...]")


def _parse_codex_jsonl(
    line: str,
    print_fn: Callable[[str], None],
    captured_id: list[str],
) -> None:
    """Extract assistant text, play-by-play progress, and the session ID
    from a Codex JSONL event line.

    Handles the event shape the installed `@openai/codex` CLI actually
    emits (verified live: npx --yes @openai/codex exec --json "..."). A
    plain text-only turn looks like:

      {"type":"thread.started","thread_id":"..."}
      {"type":"turn.started"}
      {"type":"item.completed","item":{"type":"agent_message","text":"..."}}
      {"type":"turn.completed","usage":{...}}

    A turn that runs a shell command additionally emits, verified live
    against a real "list files, count .py files" task:

      {"type":"item.started","item":{"id":"item_1","type":"command_execution",
        "command":"...","status":"in_progress"}}
      {"type":"item.completed","item":{"id":"item_1","type":"command_execution",
        "command":"...","aggregated_output":"...","exit_code":0,"status":"completed"}}

    Surfacing command_execution start/finish (matching the step-by-step
    activity view Codex's own UI shows) is what gives the relay a "play by
    play" instead of just a silent wait followed by one final reply.

    The reply text is nested under item.text (not a top-level "message"
    event), and the resumable session ID is thread_id on "thread.started"
    (not session_id/id at the top level) -- an earlier version of this
    parser expected an older/different schema and silently printed nothing
    for every message while never capturing a session ID to resume.

    Also keeps the older top-level "message"/"agent_message"/"output" shapes
    as a fallback in case a different CLI version emits those instead.
    """
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        # Non-JSON lines (startup messages, etc.) — print as-is if non-empty.
        stripped = line.strip()
        if stripped and not stripped.startswith("\x1b"):
            print_fn(stripped)
        return

    event_type = event.get("type", "")

    if event_type == "thread.started":
        thread_id = event.get("thread_id") or ""
        if thread_id and not captured_id:
            captured_id.append(thread_id)
        return

    if event_type == "item.started":
        item = event.get("item") or {}
        if item.get("type") == "command_execution":
            command = _shorten(item.get("command", ""), 160)
            _progress(print_fn, f"[Codex] $ {command}")
        return

    if event_type == "item.completed":
        item = event.get("item") or {}
        item_type = item.get("type")

        if item_type == "agent_message" and item.get("text"):
            print_fn(str(item["text"]))
            return

        if item_type == "command_execution":
            exit_code = item.get("exit_code")
            if exit_code == 0:
                _progress(print_fn, "[Codex] ✓ command finished")
            else:
                output = _shorten(item.get("aggregated_output", ""), 200)
                _progress(print_fn, f"[Codex] ✗ command exited {exit_code}: {output}")
            return

        # Unknown/future item types (patch application, file edits, etc.) --
        # still surface something rather than going silent on real work.
        if item_type and item_type != "agent_message":
            _progress(print_fn, f"[Codex] {item_type} done")
        return

    if event_type == "error":
        print_fn(f"[Codex error: {event.get('message', line)}]")
        return

    if event_type in {"turn.started", "turn.completed", "item.updated"}:
        return  # bookkeeping events with nothing user-facing to show

    # --- fallback: older/different CLI versions' flat event shapes ---
    sid = event.get("session_id") or event.get("id") or ""
    if sid and not captured_id and len(sid) > 8:
        captured_id.append(sid)

    if event_type == "message":
        role = event.get("role", "")
        content = event.get("content", "")
        if role == "assistant" and content:
            if isinstance(content, str):
                print_fn(content)
            elif isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        print_fn(block.get("text", ""))
    elif event_type in {"agent_message", "output"}:
        text = event.get("text") or event.get("content") or ""
        if text:
            print_fn(str(text))


# ---------------------------------------------------------------------------
# Backend: HomeMind CLI
# ---------------------------------------------------------------------------

_HOMEMIND_CMD_MAP: list[tuple[re.Pattern[str], list[str]]] = [
    (re.compile(r"\b(status|how.?is|health|doctor)\b", re.I), ["status"]),
    (re.compile(r"\b(email.?ready|who.?can.?email|ready to contact)\b", re.I), ["acquisition", "email-ready-leads"]),
    (re.compile(r"\b(lead|prospect|opportunit|queue|starter.?site)\b", re.I), ["acquisition", "starter-site-queue"]),
    (re.compile(r"\b(attention|backlog|exception|pending)\b", re.I), ["autonomy", "attention"]),
    (re.compile(r"\b(briefing|plan|today|what.?next)\b", re.I), ["autonomy", "plan"]),
    (re.compile(r"\b(finding|audit)\b", re.I), ["finding", "queue"]),
    (re.compile(r"\b(idea|ideas)\b", re.I), ["idea", "list"]),
    (re.compile(r"\b(usage|activity)\b", re.I), ["usage", "activity"]),
]


def _run_homemind(
    message: str,
    session: RelaySession,
    *,
    print_fn: Callable[[str], None],
) -> None:
    """Map a natural-language message to a HomeMind CLI command and run it."""
    args: list[str] | None = None
    for pattern, cmd_args in _HOMEMIND_CMD_MAP:
        if pattern.search(message):
            args = cmd_args
            break

    if args is None:
        print_fn(
            "[HomeMind] I'm not sure which HomeMind command that maps to. "
            "Try asking about leads, status, attention items, findings, ideas, or usage."
        )
        return

    cmd = [sys.executable, "-m", "homemind", *args]
    _progress(print_fn, f"[HomeMind] Running: homemind {' '.join(args)}")
    _stream_subprocess(cmd, cwd=HOMEMIND_ROOT, print_fn=print_fn, parser=_parse_homemind)


def _parse_homemind(line: str, print_fn: Callable[[str], None]) -> None:
    """Pretty-print HomeMind JSON output."""
    try:
        data = json.loads(line)
        print_fn(json.dumps(data, indent=2))
    except json.JSONDecodeError:
        if line.strip():
            print_fn(line)


# ---------------------------------------------------------------------------
# Subprocess runner
# ---------------------------------------------------------------------------

def _stream_subprocess(
    cmd: list[str],
    *,
    cwd: Path,
    print_fn: Callable[[str], None],
    parser: Callable[[str, Callable[[str], None]], None],
    on_auth_failure: Callable[[], None] | None = None,
) -> None:
    """Run cmd, stream stdout line by line through parser; also stream stderr."""
    import threading

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            # Codex CLI's `exec` announces "Reading additional input from
            # stdin..." and blocks until stdin hits EOF before it starts
            # working. In an interactive terminal that EOF happens quickly;
            # inherited from a GUI-launched process (pywebview -> uvicorn ->
            # this subprocess) it never arrives, so the whole relay hangs
            # forever with no output and no error. DEVNULL gives it an
            # immediate EOF, matching how a terminal session naturally ends up
            # behaving.
            stdin=subprocess.DEVNULL,
            cwd=str(cwd),
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        print_fn(f"[Could not launch {cmd[0]}: {exc}]")
        return
    except OSError as exc:
        print_fn(f"[Launch error: {exc}]")
        return

    # Drain stderr on a background thread so it doesn't block stdout.
    stderr_lines: list[str] = []

    def _read_stderr() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            stripped = line.rstrip("\n")
            if stripped:
                stderr_lines.append(stripped)

    stderr_thread = threading.Thread(target=_read_stderr, daemon=True)
    stderr_thread.start()

    assert proc.stdout is not None
    for raw_line in proc.stdout:
        parser(raw_line.rstrip("\n"), print_fn)

    proc.wait()
    stderr_thread.join(timeout=2)

    # Surface any stderr — auth errors land here for Claude Code -p mode.
    for line in stderr_lines:
        if "not logged in" in line.lower() or "please run /login" in line.lower():
            if on_auth_failure is not None:
                on_auth_failure()
            else:
                print_fn(
                    f"[Claude Code: not authenticated for subprocess mode.]\n"
                    "Claude Code's interactive login doesn't carry into background processes.\n"
                    "Fix: open a fresh terminal (not this hub) and run:\n"
                    "  setx ANTHROPIC_API_KEY \"sk-ant-...\"\n"
                    "Get a key at: console.anthropic.com  →  API Keys\n"
                    "Then restart the hub — it will pick up the key automatically."
                )
        elif proc.returncode != 0:
            print_fn(f"[stderr] {line[:300]}")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def route_and_dispatch(
    message: str,
    session: RelaySession,
    *,
    print_fn: Callable[[str], None],
) -> bool:
    """Classify message, dispatch to the right backend, update session state.

    Returns True if the message was handled by an external backend (caller
    should NOT also run it through the internal AI provider), False if the
    message should be handled internally.
    """
    destination = _classify(message, session.backend)

    if destination == "internal":
        if session.backend != "internal":
            _progress(print_fn, f"[Leaving {session.backend} session — back to life hub]")
        session.backend = "internal"
        return False

    if destination != session.backend:
        session.backend = destination
        labels = {
            "claude_code": "Claude Code",
            "codex": "Codex",
            "homemind": "HomeMind",
        }
        _progress(print_fn, f"[Routing to {labels.get(destination, destination)}]")

    if destination == "claude_code":
        _run_claude_code(message, session, print_fn=print_fn)
    elif destination == "codex":
        _run_codex(message, session, print_fn=print_fn)
    elif destination == "homemind":
        _run_homemind(message, session, print_fn=print_fn)

    return True
