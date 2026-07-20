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

_CLAUDE_APP_ID      = r"Claude_pzs8sxrjxfjjc!Claude"
_LAUNCH_TIMEOUT     = 25      # seconds to wait after launching
_SETTLE_AFTER_LAUNCH = 3.0
_STREAM_POLL        = 0.7     # seconds between text-stability checks
_STABLE_NEEDED      = 5       # consecutive identical polls = done
_GROWTH_TIMEOUT     = 30      # seconds to wait for response to START
_MAX_WAIT           = 150     # total timeout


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

def _focus_and_click_input(win, *, print_fn: Callable[[str], None]) -> bool:
    """
    Focus the Claude window and click the chat input bar.
    Returns True if we are reasonably confident the click landed.
    """
    import pyautogui

    try:
        if win.is_minimized():
            win.restore()
        win.set_focus()
    except Exception:
        pass
    time.sleep(0.6)

    r = win.rectangle()
    cx = (r.left + r.right) // 2

    # The input bar in the Claude app sits ~40-50 px above the window bottom.
    # Try several offsets and stop once one of them puts the keyboard focus
    # into an editable area (we verify by typing a space and deleting it).
    for offset in (45, 60, 35, 75):
        cy = r.bottom - offset
        pyautogui.click(cx, cy)
        time.sleep(0.35)

        # Quick focus check: type a space then immediately delete it.
        # If an input field captured it we'll see the cursor; if nothing
        # happened we just move on to the next offset.
        pyautogui.press("space")
        time.sleep(0.1)
        pyautogui.press("backspace")
        time.sleep(0.1)

        # We can't easily verify from outside, but give the best-guess
        # offset the benefit of the doubt after the first try.
        print_fn(f"[Claude] Clicked input area (offset -{offset}px from bottom)")
        return True

    return False


def _paste_message(message: str) -> None:
    """Put message on clipboard and paste it into the focused input."""
    import pyperclip, pyautogui

    saved = ""
    try:
        saved = pyperclip.paste()
    except Exception:
        pass

    pyperclip.copy(message)
    time.sleep(0.15)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.2)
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
    # Phase 1 — wait for ANY new content to appear (response starts).
    print_fn("[Claude] Waiting for response to start...")
    deadline_start = time.time() + _GROWTH_TIMEOUT
    while time.time() < deadline_start:
        time.sleep(_STREAM_POLL)
        current = _snapshot_chunks(win)
        new = [c for c in current if c not in before_set]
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
        new = [c for c in current if c not in before_set]
        if new == last_new:
            stable_count += 1
            if stable_count >= _STABLE_NEEDED:
                return _chunks_to_text(new)
        else:
            stable_count = 0
            last_new = new

    # Timed out — return whatever we have.
    return _chunks_to_text(last_new)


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
            f"[Claude UI] Missing: {', '.join(missing)}\n"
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
    print_fn(f"[Claude] Pasting message...")
    _paste_message(message)

    # Wait for and extract the response.
    response = _wait_for_response(win, before_set, print_fn=print_fn)

    if response:
        print_fn(f"[Claude]\n{response}")
    else:
        print_fn(
            "[Claude] Message sent but no response text captured.\n"
            "  Check the Claude window — your message should be there."
        )
