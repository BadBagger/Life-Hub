"""Native desktop window for Life Hub: runs the FastAPI server in a
background thread and opens it in a pywebview window, so it feels like a
real app instead of a terminal or a browser tab.

The server also binds to 0.0.0.0, so the same UI is reachable from a phone
on the same network at http://<this-PC's-LAN-IP>:8765 while the desktop
window is open.
"""

from __future__ import annotations

import socket
import threading
from pathlib import Path


def _lan_ip() -> str:
    """Best-effort guess at this machine's LAN IP, for the "open on phone" hint."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main(*, database: Path | None = None, port: int = 8765) -> int:
    import uvicorn
    import webview

    from .web.server import create_app

    app = create_app(database=database)
    config = uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning")
    server = uvicorn.Server(config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    lan_ip = _lan_ip()
    print(f"Life Hub desktop window starting…")
    print(f"  On this PC:    http://127.0.0.1:{port}")
    print(f"  On your phone: http://{lan_ip}:{port}  (same wifi network)")

    webview.create_window("Life Hub", f"http://127.0.0.1:{port}", width=1100, height=760, min_size=(720, 480))
    webview.start()

    server.should_exit = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
