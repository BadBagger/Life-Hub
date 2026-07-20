"""
relay_ui.py — UI-automation relay for the Claude desktop app.

Controls the Claude Electron window (already logged in) to send messages
and return responses, with no API key required.

Requires:  pip install pywinauto pyautogui pyperclip
"""

from __future__ import annotations

import subprocess
import time
from typing import Callable

# ── constants ────────────────────────────────────────────────────────────────

_CLAUDE_APP_ID       = r"Claude_pzs8sxrjxfjjc!Claude"
_LAUNCH_TIMEOUT      = 25     # seconds to wait after launching
_SETTLE_AFTER_LAUNCH = 3.0
_STREAM_POLL         = 0.7    # seconds between text-stability checks
_STABLE_NEEDED       = 5      # consecutive identical polls = done
_GROWTH_TIMEOUT      = 30     # seconds to wait for response to START
_MAX_WAIT            = 150    # total timeout

# How far above the window's bottom edge the chat input bar sits.
# Measured from a screenshot of the Claude desktop app: the "Type / for
# commands" placeholder sits with its vertical centre ~55 px above the
# window's bottom edge (plus taskbar chrome).
_INPUT_OFFSET_PX     = 55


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
    print_fn("[Claude] Launching Claude desktop app...")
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
    2. Try UIA to locate the actual input control and click its centre.
    3. Fall back to clicking at _INPUT_OFFSET_PX above the window bottom.
    """
    import pyautogui

    try:
        if win.is_minimized():
            win.restore()
        win.set_focus()
    except Exception:
        pass
    time.sleep(0.5)

    # ── attempt 1: UIA-located input control ──────────────────────────────
    ctrl = _find_input_control(win)
    if ctrl:
        try:
            cr = ctrl.rectangle()
            cx = (cr.left + cr.right) // 2
            cy = (cr.top + cr.bottom) // 2
            pyautogui.click(cx, cy)
            time.sleep(0.3)
            print_fn(f"[Claude] Clicked input via UIA control at ({cx}, {cy})")
            return True
        except Exception:
            pass

    # ── attempt 2: fixed pixel offset from window bottom ─────────────────
    r = win.rectangle()
    cx = (r.left + r.right) // 2
    cy = r.bottom - _INPUT_OFFSET_PX
    pyautogui.click(cx, cy)
    time.sleep(0.3)
    print_fn(f"[Claude] Clicked input at pixel fallback ({cx}, {cy}), -{_INPUT_OFFSET_PX}px from bottom")
    return True


def _paste_message(message: str, win) -> None:
    """
    Put message on clipboard, paste it into the Claude input, and submit.

    We re-focus the window immediately before sending to prevent focus loss
    between the click (in _focus_and_click_input) and the key sequence here.
    The entire Ctrl+V + Enter sequence is sent via pywinauto's keyboard module
    so the OS dispatches it as one coherent burst to the same focused window.
    """
    import pyperclip
    from pywinauto import keyboard

    saved = ""
    try:
        saved = pyperclip.paste()
    except Exception:
        pass

    pyperclip.copy(message)
    time.sleep(0.2)

    # Re-assert focus so the key sequence goes to the right window.
    try:
        win.set_focus()
    except Exception:
        pass
    time.sleep(0.15)

    # ^v = Ctrl+V (paste);  {ENTER} = submit.  pause= sets inter-key delay.
    keyboard.send_keys("^v", pause=0.05)
    time.sleep(0.3)
    keyboard.send_keys("{ENTER}", pause=0.05)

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
    print_fn("[Claude] Waiting for response to start...")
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
    print_fn("[Claude] Response started, waiting for completion...")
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

    print_fn("[Claude] Finding Claude window...")
    win = _ensure_window(print_fn=print_fn)
    if win is None:
        print_fn("[Claude] Could not open Claude desktop app.")
        return

    # Snapshot BEFORE sending so we can diff out old content.
    before_chunks = _snapshot_chunks(win)
    before_set    = set(before_chunks)
    print_fn(f"[Claude] Baseline: {len(before_chunks)} text chunks in window.")

    # Click the input and send.
    _focus_and_click_input(win, print_fn=print_fn)
    print_fn("[Claude] Pasting message...")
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
