"""Simple PIN gate for the web UI.

The web server binds to 0.0.0.0 so it's reachable from a phone on the same
wifi network -- without this, anyone on that network could open the LAN
URL and get full read/write access to the fridge/cleaning/work data, and
more importantly, the ability to route messages through Claude Code/Codex/
HomeMind (real command execution on this PC). A 6-digit PIN, entered once
per browser/device via a long-lived cookie, closes that gap without
needing real user accounts or HTTPS.

Not meant to withstand a serious attacker -- it's a "person on my wifi
shouldn't get free rein over my PC" gate for a personal home app, not a
security boundary for anything sensitive.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from pathlib import Path

COOKIE_NAME = "lifehub_session"
COOKIE_MAX_AGE = 60 * 60 * 24 * 90  # 90 days -- long-lived so it's a one-time prompt per device


def load_or_create_pin(path: Path) -> tuple[str, str]:
    """Return (pin, secret), generating and persisting both on first run.

    `secret` is a separate random value used to sign the session cookie --
    kept apart from the PIN itself so the cookie's value doesn't just
    reveal the PIN if intercepted.
    """
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            pin, secret = data["pin"], data["secret"]
            if isinstance(pin, str) and isinstance(secret, str) and pin and secret:
                return pin, secret
        except (json.JSONDecodeError, KeyError, OSError):
            pass  # fall through and regenerate

    pin = f"{secrets.randbelow(1_000_000):06d}"
    secret = secrets.token_hex(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pin": pin, "secret": secret}), encoding="utf-8")
    return pin, secret


def cookie_value(pin: str, secret: str) -> str:
    """The value a browser gets after a correct PIN -- an HMAC, not the PIN itself."""
    return hmac.new(secret.encode(), pin.encode(), hashlib.sha256).hexdigest()


def is_valid_cookie(value: str | None, pin: str, secret: str) -> bool:
    if not value:
        return False
    return hmac.compare_digest(value, cookie_value(pin, secret))


def is_correct_pin(candidate: str, pin: str) -> bool:
    return hmac.compare_digest(candidate.strip(), pin)


LOGIN_PAGE_HTML = """<!doctype html>
<html><head><meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Life Hub</title>
<style>
  html, body { height: 100%; margin: 0; background: #101114; color: #f0f1ed;
    font-family: -apple-system, "Segoe UI", Inter, Roboto, sans-serif; }
  body { display: flex; align-items: center; justify-content: center; }
  form { display: flex; flex-direction: column; gap: 14px; width: 220px; text-align: center; }
  h1 { font-size: 18px; margin: 0 0 4px; }
  input { background: #20242a; border: 1px solid #303640; color: #f0f1ed; border-radius: 8px;
    padding: 12px; font-size: 22px; text-align: center; letter-spacing: 4px; }
  input:focus { outline: none; border-color: #3fc7b5; }
  button { background: #3fc7b5; border: none; color: #061815; padding: 10px; border-radius: 8px;
    font-weight: 700; cursor: pointer; font-size: 14px; }
  #err { color: #ff766d; font-size: 13px; min-height: 16px; }
</style></head>
<body>
  <form id="f">
    <h1>Life Hub</h1>
    <input id="pin" inputmode="numeric" pattern="[0-9]*" maxlength="6" placeholder="PIN" autofocus />
    <div id="err"></div>
    <button type="submit">Unlock</button>
  </form>
  <script>
    document.getElementById("f").addEventListener("submit", async (e) => {
      e.preventDefault();
      const pin = document.getElementById("pin").value.trim();
      const res = await fetch("/api/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pin }),
      });
      if (res.ok) {
        location.reload();
      } else {
        document.getElementById("err").textContent = "Wrong PIN";
        document.getElementById("pin").select();
      }
    });
  </script>
</body></html>
"""
