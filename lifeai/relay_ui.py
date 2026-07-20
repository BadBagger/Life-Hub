"""
relay_ui.py — UI-automation relay for the Claude desktop app.

Instead of spawning a subprocess (which loses OAuth auth), this module
controls the Claude Electron window that is already running and already
logged in. It types your message into the chat input, waits for streaming
to finish, and returns the response text back to Life Hub.

If Claude is not running it launches it automatically.

Requires:  pip install pywinauto pyautogui pyperclip
"""

from __future__ import annotations

import subprocess
import time
from typing import Callable

# ── constants ────────────────────────────────────────────────────────────────

_CLAUDE_APP_ID   = r"Claude_pzs8sxrjxfjjc!Claude"
_LAUNCH_TIMEOUT  = 25    # seconds to wait for the window after launching
_SETTLE_AFTER_LAUNCH = 3.0  # extra settle time once window appears
_STREAM_POLL     = 0.6   # seconds between text-stability checks
_STABLE_NEEDED   = 5     # consecutive identical polls = done streaming
_MAX_WAIT        = 150   # give up after this many seconds
_INPUT_CLICK_OFFSET = 80  # px from window bottom when clicking input area


# ── window helpers ────────────────────────────────────────────────────────────

def _find_window():
    """Return the Claude desktop-app window, or None if it is not open."""
    try:
        from pywinauto import Desktop
        wins = Desktop(backend="uia").windows(
            title_re=r"^Claude",
            class_name="Chrome_WidgetWin_1",
        )
        # Prefer a visible, non-minimised window.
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
    """Launch the Claude MSIX app and wait until its window appears."""
    print_fn("[Claude] Launching Claude desktop app...")
    subprocess.Popen(
        ["cmd", "/c", "start", "", f"shell:AppsFolder\\{_CLAUDE_APP_ID}"],
        shell=False,
    )
    for _ in range(_LAUNCH_TIMEOUT):
        time.sleep(1)
        win = _find_window()
        if win:
            time.sleep(_SETTLE_AFTER_LAUNCH)
            return win
    return None


def _ensure_window(*, print_fn: Callable[[str], None]):
    """Return the Claude window, launching it first if necessary."""
    win = _find_window()
    if win is None:
        win = _launch_claude(print_fn=print_fn)
    return win


# ── text extraction ───────────────────────────────────────────────────────────

def _snapshot(win) -> str:
    """Pull all visible text out of the Claude window via UIA."""
    chunks: list[str] = []
    try:
        for elem in win.descendants(control_type="Text"):
            try:
                t = elem.window_text().strip()
                if t:
                    chunks.append(t)
            except Exception:
                pass
    except Exception:
        pass
    return "\n".join(chunks)


def _extract_response(full_text: str, user_message: str) -> str:
    """
    Given the full text snapshot after streaming, find everything that came
    after the user's message — that is the assistant's response.
    """
    # Try to find the user message in the snapshot and take what follows.
    idx = full_text.rfind(user_message.strip()[:80])  # search last occurrence
    if idx != -1:
        after = full_text[idx + len(user_message.strip()[:80]):].strip()
        if after:
            return after
    # Fallback: return whatever new content appeared.
    return full_text.strip()


# ── input handling ────────────────────────────────────────────────────────────

def _click_input(win) -> None:
    """Click the chat input area. Try UIA element first, fall back to coords."""
    import pyautogui

    # Try UIA: look for an enabled Document or Edit control (contenteditable).
    for ct in ("Document", "Edit"):
        try:
            from pywinauto import findwindows
            candidates = win.descendants(control_type=ct)
            for c in candidates:
                if c.is_enabled() and c.is_visible():
                    c.click_input()
                    return
        except Exception:
            pass

    # Fallback: click bottom-centre of window (where the input bar lives).
    r = win.rectangle()
    pyautogui.click((r.left + r.right) // 2, r.bottom - _INPUT_CLICK_OFFSET)


def _send_via_clipboard(message: str) -> None:
    """Paste message text then press Enter. Uses clipboard to handle any chars."""
    import pyperclip
    import pyautogui

    old_clip = ""
    try:
        old_clip = pyperclip.paste()
    except Exception:
        pass

    pyperclip.copy(message)
    time.sleep(0.1)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.15)
    pyautogui.press("enter")

    # Restore previous clipboard content so we don't clobber anything.
    try:
        time.sleep(0.2)
        pyperclip.copy(old_clip)
    except Exception:
        pass


# ── streaming completion detection ────────────────────────────────────────────

def _wait_for_response(win, user_message: str) -> str:
    """
    Poll the window text until it stabilises (streaming finished).
    Returns the assistant's reply extracted from the full text snapshot.
    """
    # Give the UI a beat to start streaming before we start polling.
    time.sleep(2.5)

    last_snapshot = ""
    stable_count  = 0
    deadline      = time.time() + _MAX_WAIT

    while time.time() < deadline:
        snap = _snapshot(win)
        if snap and snap == last_snapshot:
            stable_count += 1
            if stable_count >= _STABLE_NEEDED:
                return _extract_response(snap, user_message)
        else:
            stable_count = 0
            last_snapshot = snap
        time.sleep(_STREAM_POLL)

    # Timeout — return whatever we managed to capture.
    return _extract_response(last_snapshot, user_message) if last_snapshot else ""


# ── public entry point ────────────────────────────────────────────────────────

def send_and_receive(
    message: str,
    *,
    print_fn: Callable[[str], None],
) -> None:
    """
    Send *message* to the Claude desktop-app window and print the response
    via *print_fn*.  Auto-launches Claude if it is not already open.
    """
    # Dependency check — give a clear install hint before anything else.
    missing = []
    for pkg in ("pywinauto", "pyautogui", "pyperclip"):
        try:
            __import__(pkg)
        except ImportError:
            missing.append(pkg)
    if missing:
        print_fn(
            f"[Claude UI] Missing packages: {', '.join(missing)}\n"
            f"  pip install {' '.join(missing)}"
        )
        return

    import pyautogui
    pyautogui.FAILSAFE = False  # don't crash if mouse reaches screen corner

    print_fn("[Claude] Finding Claude window...")
    win = _ensure_window(print_fn=print_fn)
    if win is None:
        print_fn(
            "[Claude] Could not open the Claude desktop app.\n"
            "  Make sure Claude is installed, then try again."
        )
        return

    # Bring window to front.
    try:
        if win.is_minimized():
            win.restore()
        win.set_focus()
    except Exception:
        pass
    time.sleep(0.5)

    # Click the input field.
    try:
        _click_input(win)
    except Exception:
        pass
    time.sleep(0.25)

    # Send the message.
    print_fn(f"[Claude] Sending message...")
    _send_via_clipboard(message)

    # Wait for streaming to complete, then extract.
    print_fn("[Claude] Waiting for response...")
    response = _wait_for_response(win, message)

    if response:
        print_fn(f"[Claude]\n{response}")
    else:
        print_fn(
            "[Claude] Message sent, but couldn't read the response text.\n"
            "  Check the Claude window directly — your message is there."
        )
