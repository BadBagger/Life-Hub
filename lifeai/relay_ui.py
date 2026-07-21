"""
relay_ui.py — UI-automation relay for the Claude desktop app.

Controls the Claude Electron window (already logged in) to send messages
and return responses, with no API key required.

Input-box targeting uses a local vision model (Ollama, qwen2.5vl:7b) to
look at a screenshot of the window and report where the chat input is,
instead of relying on brittle hardcoded pixel offsets or UIA tree lookups.

Requires:  pip install pywinauto pyautogui pyperclip pillow requests
           Ollama running locally with a vision model pulled (qwen2.5vl:7b)
"""

from __future__ import annotations

import io
import subprocess
import time
from typing import Callable

from .relay import _progress

# pywinauto's UIA backend reports window rectangles in real physical pixels.
# pyautogui/PIL screenshot+click calls follow the *process's* DPI-awareness
# setting — if this process isn't marked DPI-aware, Windows silently scales
# those calls into a virtualized coordinate space that does NOT line up with
# pywinauto's rect on any display running above 100% scaling. That mismatch
# is what caused clicks/screenshots to land on the wrong physical pixels
# entirely (observed: window rect reported as 1950x2175 on a 1920x1080
# screen). Must be set before any pyautogui/screenshot call is made.
def _make_dpi_aware() -> None:
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            import ctypes
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


_make_dpi_aware()

# ── constants ────────────────────────────────────────────────────────────────

_CLAUDE_APP_ID       = r"Claude_pzs8sxrjxfjjc!Claude"
_LAUNCH_TIMEOUT      = 25     # seconds to wait after launching
_SETTLE_AFTER_LAUNCH = 3.0
_STREAM_POLL         = 0.7    # seconds between text-stability checks
_STABLE_NEEDED       = 5      # consecutive identical polls = done
_GROWTH_TIMEOUT      = 30     # seconds to wait for response to START
_MAX_WAIT            = 150    # total timeout

# Local vision model used to locate the chat input box in a screenshot.
_OLLAMA_URL          = "http://localhost:11434/api/generate"
_VISION_MODEL        = "qwen2.5vl:7b"
_VISION_TIMEOUT       = 20    # seconds to wait for a vision response

# Fallback: how far above the window's bottom edge the chat input bar sits,
# used only if the vision model and UIA lookup both fail. Measured directly
# from a real captured screenshot after fixing the DPI-awareness bug that
# made earlier pixel measurements (taken pre-fix) unreliable.
_INPUT_OFFSET_PX     = 210


# ── window helpers ────────────────────────────────────────────────────────────

def _find_window():
    """Return the Claude desktop-app window, or None."""
    try:
        from pywinauto import Desktop
        wins = Desktop(backend="uia").windows(
            title_re=r"^Claude",
            class_name="Chrome_WidgetWin_1",
        )
        for w in wins:
            try:
                if not w.is_minimized():
                    return w
            except Exception:
                pass
        return wins[0] if wins else None
    except Exception:
        return None


def _launch_claude(*, print_fn: Callable[[str], None]):
    _progress(print_fn, "[Claude] Launching Claude desktop app...")
    subprocess.Popen(
        ["cmd", "/c", "start", "", f"shell:AppsFolder\\{_CLAUDE_APP_ID}"],
        shell=False,
    )
    for _ in range(_LAUNCH_TIMEOUT):
        time.sleep(1)
        w = _find_window()
        if w:
            time.sleep(_SETTLE_AFTER_LAUNCH)
            return w
    return None


def _ensure_window(*, print_fn: Callable[[str], None]):
    w = _find_window()
    if w is None:
        w = _launch_claude(print_fn=print_fn)
    return w


# ── text snapshot ─────────────────────────────────────────────────────────────

def _snapshot_chunks(win) -> list[str]:
    """
    Return visible text chunks from the Claude window.
    Try the Document control first (gives whole paragraphs), then fall
    back to individual Text nodes joined into sentences by their position.
    """
    chunks: list[str] = []
    try:
        # Electron/WebView2 exposes the page as a 'Document'.  Getting the
        # window_text() of the document element often gives one big string.
        for doc in win.descendants(control_type="Document"):
            try:
                t = doc.window_text().strip()
                if len(t) > 20:
                    chunks.append(t)
            except Exception:
                pass
        if chunks:
            return chunks
    except Exception:
        pass

    # Fallback: collect individual Text nodes, then re-join adjacent
    # word-level fragments that belong to the same paragraph.
    try:
        words: list[tuple[int, int, str]] = []   # (top, left, text)
        for elem in win.descendants(control_type="Text"):
            try:
                t = elem.window_text().strip()
                if not t:
                    continue
                r = elem.rectangle()
                words.append((r.top, r.left, t))
            except Exception:
                pass

        if not words:
            return chunks

        # Sort top-to-bottom, left-to-right.
        words.sort(key=lambda x: (x[0], x[1]))

        # Group words into lines (same top ± 4 px), then lines into
        # paragraphs (gap > 10 px between lines).
        lines: list[tuple[int, str]] = []
        cur_top, cur_words = words[0][0], [words[0][2]]
        for top, _left, text in words[1:]:
            if abs(top - cur_top) <= 4:
                cur_words.append(text)
            else:
                lines.append((cur_top, " ".join(cur_words)))
                cur_top, cur_words = top, [text]
        lines.append((cur_top, " ".join(cur_words)))

        para: list[str] = []
        prev_top = lines[0][0]
        for top, text in lines:
            if top - prev_top > 10 and para:
                chunks.append(" ".join(para))
                para = []
            para.append(text)
            prev_top = top
        if para:
            chunks.append(" ".join(para))

    except Exception:
        pass

    return chunks


def _chunks_to_text(chunks: list[str]) -> str:
    return "\n".join(chunks)


# ── vision-based input locating ─────────────────────────────────────────────

def _screenshot_window(win):
    """Return a PIL Image of just the Claude window's client area, or None."""
    try:
        import pyautogui
        r = win.rectangle()
        width = r.right - r.left
        height = r.bottom - r.top
        if width <= 0 or height <= 0:
            return None
        return pyautogui.screenshot(region=(r.left, r.top, width, height))
    except Exception:
        return None


_VISION_MAX_DIM = 1024   # downscale before sending — keeps prompt within Ollama's context


def _locate_input_via_vision(win, *, print_fn: Callable[[str], None]):
    """
    Ask a local vision model (Ollama / qwen2.5vl) where the chat input box is
    in a screenshot of the Claude window. Returns (x, y) in SCREEN coordinates,
    or None if the model/server isn't available or gives an unusable answer.
    """
    import base64
    import json as _json
    import re as _re

    img = _screenshot_window(win)
    if img is None:
        return None

    try:
        import requests
    except Exception:
        return None

    orig_w, orig_h = img.size

    # Downscale — a full 1950x2175 screenshot alone runs past Ollama's
    # default 4096-token context once the prompt is added (measured: 4112
    # tokens for the unscaled image). Track the scale factor so the model's
    # answer (in resized-image pixels) can be mapped back to real coordinates.
    scale = min(1.0, _VISION_MAX_DIM / max(orig_w, orig_h))
    if scale < 1.0:
        send_img = img.resize((int(orig_w * scale), int(orig_h * scale)))
    else:
        send_img = img
    send_w, send_h = send_img.size

    buf = io.BytesIO()
    send_img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    prompt = (
        "This is a screenshot of the Claude desktop chat app. Find the message "
        "input box at the bottom of the window (the text field where the user "
        "types their message, usually showing placeholder text like "
        "'Reply to Claude...' or 'Type / for commands'). "
        f"The image is {send_w}x{send_h} pixels. "
        "Respond with ONLY a JSON object of the pixel coordinates of the "
        "CENTER of that input box, nothing else: {\"x\": <int>, \"y\": <int>}"
    )

    try:
        resp = requests.post(
            _OLLAMA_URL,
            json={
                "model": _VISION_MODEL,
                "prompt": prompt,
                "images": [b64],
                "stream": False,
                "options": {"temperature": 0, "num_ctx": 8192},
            },
            timeout=_VISION_TIMEOUT,
        )
        resp.raise_for_status()
        raw = resp.json().get("response", "")
    except Exception as exc:
        _progress(print_fn, f"[Claude] Vision locate failed ({exc}); falling back.")
        return None

    match = _re.search(r"\{[^{}]*\}", raw)
    if not match:
        _progress(print_fn, f"[Claude] Vision gave no usable coordinates: {raw[:120]!r}")
        return None
    try:
        data = _json.loads(match.group(0))
        x, y = int(data["x"]), int(data["y"])
    except Exception:
        return None

    if not (0 <= x <= send_w and 0 <= y <= send_h):
        return None

    # Map back from resized-image pixels to real window-relative pixels.
    orig_x = x / scale
    orig_y = y / scale

    r = win.rectangle()
    screen_x = r.left + int(orig_x)
    screen_y = r.top + int(orig_y)
    _progress(print_fn, f"[Claude] Vision located input at ({screen_x}, {screen_y})")
    return (screen_x, screen_y)


# ── input / send ──────────────────────────────────────────────────────────────

def _find_input_control(win):
    """
    Try to find the chat input control via UIA.

    The Claude Electron app exposes the contenteditable message input as an
    Edit or Custom control near the bottom of the window.  We search for any
    editable control whose centre sits in the bottom 150 px of the window.
    """
    try:
        r = win.rectangle()
        bottom_zone = r.bottom - 150

        for ctrl_type in ("Edit", "Custom", "Document"):
            try:
                for elem in win.descendants(control_type=ctrl_type):
                    try:
                        er = elem.rectangle()
                        # Must be positioned inside the bottom zone and have
                        # a meaningful width (not an icon or small widget).
                        if (er.top >= bottom_zone
                                and er.bottom <= r.bottom + 20
                                and (er.right - er.left) > 200):
                            return elem
                    except Exception:
                        pass
            except Exception:
                pass
    except Exception:
        pass
    return None


def _focus_and_click_input(win, *, print_fn: Callable[[str], None]) -> bool:
    """
    Focus the Claude window and click the chat input bar.
    Returns True when the click has been dispatched.

    Strategy:
    1. Bring the window to the foreground.
    2. Ask a local vision model (qwen2.5vl via Ollama) to look at a screenshot
       and report where the input box is — this generalizes across window
       sizes/positions/layout changes far better than fixed offsets.
    3. Fall back to UIA to locate the actual input control and click its centre.
    4. Fall back to clicking at _INPUT_OFFSET_PX above the window bottom.
    """
    import pyautogui

    try:
        if win.is_minimized():
            win.restore()
        win.set_focus()
    except Exception:
        pass
    time.sleep(0.5)

    # ── attempt 1: vision-located input box ───────────────────────────────
    vision_point = _locate_input_via_vision(win, print_fn=print_fn)
    if vision_point:
        pyautogui.click(*vision_point)
        time.sleep(0.3)
        return True

    # ── attempt 2: UIA-located input control ──────────────────────────────
    ctrl = _find_input_control(win)
    if ctrl:
        try:
            cr = ctrl.rectangle()
            cx = (cr.left + cr.right) // 2
            cy = (cr.top + cr.bottom) // 2
            pyautogui.click(cx, cy)
            time.sleep(0.3)
            _progress(print_fn, f"[Claude] Clicked input via UIA control at ({cx}, {cy})")
            return True
        except Exception:
            pass

    # ── attempt 3: fixed pixel offset from window bottom ─────────────────
    r = win.rectangle()
    cx = (r.left + r.right) // 2
    cy = r.bottom - _INPUT_OFFSET_PX
    pyautogui.click(cx, cy)
    time.sleep(0.3)
    _progress(print_fn, f"[Claude] Clicked input at pixel fallback ({cx}, {cy}), -{_INPUT_OFFSET_PX}px from bottom")
    return True


def _paste_message(message: str, win) -> None:
    """
    Put message on clipboard, paste it into the Claude input, and submit.

    The click in _focus_and_click_input already moved the OS cursor into the
    input field.  We must NOT call win.set_focus() again here — doing so
    re-focuses the Electron window frame and blurs the contenteditable input
    that the click just activated.  Instead we just paste and wait long enough
    for the paste to register before pressing Enter.
    """
    import pyperclip, pyautogui

    saved = ""
    try:
        saved = pyperclip.paste()
    except Exception:
        pass

    pyperclip.copy(message)
    time.sleep(0.25)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.5)        # give Electron time to accept the paste
    pyautogui.press("enter")

    try:
        time.sleep(0.1)
        pyperclip.copy(saved)
    except Exception:
        pass


# ── response extraction ───────────────────────────────────────────────────────

def _wait_for_response(
    win,
    before_set: set[str],
    *,
    print_fn: Callable[[str], None],
) -> str:
    """
    Wait until new text appears in the window AND stabilises.
    Returns only the chunks that weren't there before sending.
    """
    def _meaningful(chunks: list[str]) -> list[str]:
        """Filter out trivial UI noise (timestamps, short labels) that can drift
        between polls and cause false-positive 'new content' detections."""
        import re
        _NOISE_RE = re.compile(
            r"^\s*(\d+\s+(second|minute|hour|day)s?\s+ago"
            r"|\d{1,2}:\d{2}\s*(am|pm)?"
            r"|just now"
            r"|typing\.{0,3}"
            r")\s*$",
            re.IGNORECASE,
        )
        return [c for c in chunks if len(c) > 30 and not _NOISE_RE.match(c)]

    # Phase 1 — wait for ANY new content to appear (response starts).
    _progress(print_fn, "[Claude] Waiting for response to start...")
    deadline_start = time.time() + _GROWTH_TIMEOUT
    while time.time() < deadline_start:
        time.sleep(_STREAM_POLL)
        current = _snapshot_chunks(win)
        new = _meaningful([c for c in current if c not in before_set])
        if new:
            break
    else:
        print_fn("[Claude] No new content appeared — check the Claude window.")
        return ""

    # Phase 2 — wait for it to stop changing (streaming done).
    _progress(print_fn, "[Claude] Response started, waiting for completion...")
    last_new: list[str] = []
    stable_count = 0
    deadline_done = time.time() + _MAX_WAIT

    while time.time() < deadline_done:
        time.sleep(_STREAM_POLL)
        current = _snapshot_chunks(win)
        new = _meaningful([c for c in current if c not in before_set])
        if new == last_new:
            stable_count += 1
            if stable_count >= _STABLE_NEEDED:
                return _chunks_to_text(new)
        else:
            stable_count = 0
            last_new = new

    # Timed out — return whatever we have.
    return _chunks_to_text(last_new)


# ── diagnostic ────────────────────────────────────────────────────────────────

def dump_controls(win=None) -> None:
    """Print all UIA controls in the Claude window — useful for debugging clicks."""
    if win is None:
        win = _find_window()
    if win is None:
        print("Claude window not found.")
        return
    wr = win.rectangle()
    print(f"Window rect: left={wr.left} top={wr.top} right={wr.right} bottom={wr.bottom}")
    for ctrl in win.descendants():
        try:
            cr = ctrl.rectangle()
            ctype = str(ctrl.element_info.control_type)
            name = (ctrl.window_text() or "")[:50]
            aid = ctrl.element_info.automation_id or ""
            print(
                f"  [{ctype:10}] aid={aid!r:20} name={name!r:40} "
                f"rect=({cr.left},{cr.top},{cr.right},{cr.bottom})"
            )
        except Exception as exc:
            print(f"  [error reading control: {exc}]")


# ── public entry point ────────────────────────────────────────────────────────

def send_and_receive(
    message: str,
    *,
    print_fn: Callable[[str], None],
) -> None:
    """Send *message* to the Claude desktop window and print the response."""
    missing = [p for p in ("pywinauto", "pyautogui", "pyperclip")
               if not __import__("importlib").util.find_spec(p)]
    if missing:
        print_fn(
            f"[Claude UI] Missing packages: {', '.join(missing)}\n"
            f"  pip install {' '.join(missing)}"
        )
        return

    import pyautogui
    pyautogui.FAILSAFE = False

    _progress(print_fn, "[Claude] Finding Claude window...")
    win = _ensure_window(print_fn=print_fn)
    if win is None:
        print_fn("[Claude] Could not open Claude desktop app.")
        return

    # Snapshot BEFORE sending so we can diff out old content.
    before_chunks = _snapshot_chunks(win)
    before_set    = set(before_chunks)
    _progress(print_fn, f"[Claude] Baseline: {len(before_chunks)} text chunks in window.")

    # Click the input and send.
    _focus_and_click_input(win, print_fn=print_fn)
    _progress(print_fn, "[Claude] Pasting message...")
    _paste_message(message, win)

    # Wait for and extract the response.
    response = _wait_for_response(win, before_set, print_fn=print_fn)

    if response:
        print_fn(f"[Claude]\n{response}")
    else:
        print_fn(
            "[Claude] Message sent but no response text captured.\n"
            "  Check the Claude window — your message should be there."
        )
