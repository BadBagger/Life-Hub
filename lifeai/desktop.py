"""Native desktop window for Life Hub: runs the FastAPI server in a
background thread and opens it in a pywebview window, so it feels like a
real app instead of a terminal or a browser tab.

The server also binds to 0.0.0.0, so the same UI is reachable from a phone
on the same network at http://<this-PC's-LAN-IP>:<port> while the desktop
window is open.
"""

from __future__ import annotations

import socket
import sys
import threading
import time
from pathlib import Path

# NOT 8765 -- that's the port Claude Code's own Remote Control feature uses
# for its local pairing server. Life Hub picking the same default meant our
# uvicorn server failed to bind (silently, in a background thread) and
# pywebview opened Remote Control's pairing UI instead, with no visible
# error anywhere. Picking a distinct default avoids the collision outright;
# _find_free_port() below is a second layer of defense against whatever
# else might be squatting on it.
DEFAULT_PORT = 8791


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


def _tailscale_ip() -> str | None:
    """This machine's Tailscale IP, if Tailscale is installed and running.

    The LAN IP only works when the phone is on the same home wifi -- off
    that network it's a private address the phone simply can't route to.
    A Tailscale IP is reachable from anywhere the phone has a connection
    (it's a private mesh VPN, not a public exposure), so when available
    it's the "works away from home" alternative to the LAN URL below.
    Silently returns None if Tailscale isn't installed/running rather
    than failing the whole startup over an optional feature.
    """
    import subprocess

    try:
        result = subprocess.run(
            ["tailscale", "ip", "-4"],
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None
    ip = result.stdout.strip()
    return ip if result.returncode == 0 and ip else None


TAILSCALE_CERT_DIR = Path(__file__).resolve().parent.parent / "data" / "tailscale"


def _tailscale_hostname() -> str | None:
    """This machine's Tailscale MagicDNS name (e.g. beast.tailXXXXX.ts.net), if any."""
    import json
    import subprocess

    try:
        result = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if result.returncode != 0:
            return None
        name = json.loads(result.stdout).get("Self", {}).get("DNSName", "")
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None
    return name.rstrip(".") or None


def _ensure_tailscale_cert() -> tuple[str, Path, Path] | None:
    """Issue/refresh a real trusted HTTPS cert for this device's Tailscale
    hostname, via `tailscale cert`. Returns (hostname, cert_path, key_path),
    or None if Tailscale/the HTTPS Certificates feature isn't available --
    callers should fall back to plain HTTP over the Tailscale IP in that
    case rather than failing startup over an optional feature.

    Re-running `tailscale cert` on every launch is intentional and cheap:
    it's how a Let's Encrypt-backed cert (which expires) gets renewed
    without needing separate scheduled-renewal logic of our own.
    """
    import subprocess

    hostname = _tailscale_hostname()
    if not hostname:
        return None

    TAILSCALE_CERT_DIR.mkdir(parents=True, exist_ok=True)
    cert_path = TAILSCALE_CERT_DIR / f"{hostname}.crt"
    key_path = TAILSCALE_CERT_DIR / f"{hostname}.key"

    try:
        result = subprocess.run(
            [
                "tailscale", "cert",
                f"--cert-file={cert_path}",
                f"--key-file={key_path}",
                hostname,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None

    if result.returncode != 0 or not cert_path.is_file() or not key_path.is_file():
        return None
    return hostname, cert_path, key_path


def _is_port_free(port: int) -> bool:
    """Test-bind on 0.0.0.0, matching uvicorn's actual bind target below.

    Binding to "127.0.0.1" here instead would give a false "free" verdict
    on Windows: a specific-address bind can succeed even while another
    process already holds the wildcard (0.0.0.0) address on the same port,
    since Windows doesn't treat those as conflicting the way POSIX does.
    That mismatch let this check pass right before uvicorn's real 0.0.0.0
    bind failed with WinError 10048.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _find_free_port(
    preferred: int,
    *,
    attempts: int = 20,
    retry_preferred_for: float = 5.0,
) -> int:
    """Return `preferred` if free, otherwise the next free port after it.

    Bookmarked/home-screen URLs bake in a specific port -- silently
    drifting to a different one on every relaunch breaks them. The most
    common reason the preferred port looks busy is entirely transient: the
    previous Life Hub instance is still finishing shutdown (or, on
    Windows, the OS hasn't released the socket from TIME_WAIT yet) at the
    exact moment this check runs. So before treating it as genuinely
    taken and moving on, retry the preferred port for a few seconds --
    long enough to ride out that common case -- and only fall back to
    scanning forward for a different port if it's still busy after that.
    """
    deadline = time.time() + retry_preferred_for
    while time.time() < deadline:
        if _is_port_free(preferred):
            return preferred
        time.sleep(0.3)

    for port in range(preferred, preferred + attempts):
        if _is_port_free(port):
            return port
    raise RuntimeError(f"No free port found in range {preferred}-{preferred + attempts - 1}")


def _wait_until_serving(port: int, *, timeout: float = 10.0) -> bool:
    """Poll until something answers on 127.0.0.1:port, or timeout."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.settimeout(0.3)
            s.connect(("127.0.0.1", port))
            return True
        except OSError:
            time.sleep(0.2)
        finally:
            s.close()
    return False


def start_https_listener(app, *, preferred_port: int) -> tuple[str, int] | None:
    """Start a second uvicorn listener with a real Tailscale-issued cert,
    alongside the plain-HTTP one callers already run. Returns (hostname,
    https_port) on success, or None if Tailscale/HTTPS Certificates isn't
    available -- callers should fall back to the plain-HTTP Tailscale IP
    in that case, not fail startup over an optional feature.

    A cert is only valid for the exact hostname it was issued for (here,
    the Tailscale MagicDNS name), never an IP -- that's why this needs its
    own listener rather than just adding ssl_* to the existing 0.0.0.0
    server the desktop app/LAN clients already use over plain HTTP.
    """
    import uvicorn

    cert = _ensure_tailscale_cert()
    if cert is None:
        return None
    hostname, cert_path, key_path = cert

    https_port = _find_free_port(preferred_port)
    config = uvicorn.Config(
        app,
        host="0.0.0.0",
        port=https_port,
        ssl_certfile=str(cert_path),
        ssl_keyfile=str(key_path),
        log_level="warning",
    )
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()

    if not _wait_until_serving(https_port, timeout=10.0):
        return None
    return hostname, https_port


def main(*, database: Path | None = None, port: int = DEFAULT_PORT) -> int:
    import uvicorn
    import webview

    from .web.server import create_app

    chosen_port = _find_free_port(port)
    if chosen_port != port:
        print(
            f"[Life Hub] Port {port} is in use by something else; using {chosen_port} instead.",
            file=sys.stderr,
        )

    app = create_app(database=database, trust_localhost=True)
    config = uvicorn.Config(app, host="0.0.0.0", port=chosen_port, log_level="warning")
    server = uvicorn.Server(config)

    server_error: list[BaseException] = []

    def _run_server() -> None:
        try:
            server.run()
        except BaseException as exc:  # noqa: BLE001 -- must not vanish silently in the thread
            server_error.append(exc)

    thread = threading.Thread(target=_run_server, daemon=True)
    thread.start()

    if not _wait_until_serving(chosen_port, timeout=10.0):
        if server_error:
            print(f"[Life Hub] Server failed to start: {server_error[0]}", file=sys.stderr)
        else:
            print("[Life Hub] Server did not respond within 10s.", file=sys.stderr)
        return 1

    lan_ip = _lan_ip()
    https = start_https_listener(app, preferred_port=chosen_port + 1)

    print("Life Hub desktop window starting…")
    print(f"  On this PC:    http://127.0.0.1:{chosen_port}")
    print(f"  On your phone: http://{lan_ip}:{chosen_port}  (same wifi network)")
    if https:
        hostname, https_port = https
        print(f"  Away from home: https://{hostname}:{https_port}  (via Tailscale, works anywhere)")
    else:
        tailscale_ip = _tailscale_ip()
        if tailscale_ip:
            print(f"  Away from home: http://{tailscale_ip}:{chosen_port}  (via Tailscale, works anywhere)")
    print(f"  PIN (for phone access only): {app.state.lifehub.pin}")

    webview.create_window(
        "Life Hub",
        f"http://127.0.0.1:{chosen_port}",
        width=1100,
        height=760,
        min_size=(720, 480),
    )
    webview.start()

    server.should_exit = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
