#!/usr/bin/env python3
"""
UAC-2 Mixer web bridge: serves apps/web/index.html and relays SysEx between the browser and the
UAC-2. Use it when the browser has no Web MIDI (Safari, Firefox), or to control the mixer from
another device on your network.

    python3 apps/web/server.py                 # http://127.0.0.1:8580
    python3 apps/web/server.py --simulate      # no hardware needed
    python3 apps/web/server.py --host 0.0.0.0  # reachable on the LAN; prints a URL with an access token

Only the Python standard library is needed, plus mido + python-rtmidi for the MIDI side.

API (same-origin only):
    GET  /api/info                          {"bridge": true, "connected": bool, "port": str}
    GET  /api/events                        Server-Sent Events: data = hex SysEx from the device;
                                            event "status" = {"connected", "port"}
    POST /api/send[?allow_factory_reset=1]  body = hex SysEx to send; needs header X-UAC2-Client: 1
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import queue
import secrets
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
try:
    import uac2 as U
except ImportError:                                   # running from a checkout without pip install
    sys.path.insert(0, str(ROOT / "lib" / "python"))
    import uac2 as U

WEB_DIR = Path(__file__).resolve().parent
JS_DIR = ROOT / "lib" / "js"
STATIC = {"/": WEB_DIR / "index.html", "/index.html": WEB_DIR / "index.html"}
STATIC.update({f"/lib/js/{p.name}": p for p in JS_DIR.glob("*.js")})
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8"}
MAX_SYSEX = 2048


class Hub:
    """Owns the MIDI link and fans device messages out to every SSE client."""

    def __init__(self, port: str | None, simulate: bool):
        self.clients: set[queue.Queue] = set()
        self.lock = threading.Lock()
        cls = U.SimLink if simulate else U.Link
        self.link = cls(self._from_device, port, on_state=self._on_state)
        threading.Thread(target=self._poller, daemon=True).start()

    def status(self) -> dict:
        return {"connected": self.link.connected, "port": self.link.names[0] if self.link.names else ""}

    def _broadcast(self, item):
        with self.lock:
            for q in list(self.clients):
                try:
                    q.put_nowait(item)
                except queue.Full:                    # a stalled client: drop its oldest data
                    pass

    def _from_device(self, raw: bytes):
        self._broadcast(("data", raw.hex().upper()))

    def _on_state(self, ok, names):
        self._broadcast(("status", json.dumps(self.status())))
        print(f"[midi] {'connected to ' + names[0] if ok else 'disconnected'}", flush=True)

    def _poller(self):
        while True:
            try:
                self.link.poll()
            except RuntimeError as e:
                print(f"[midi] {e}", file=sys.stderr, flush=True)
                return
            time.sleep(1.5)

    def subscribe(self) -> queue.Queue:
        q = queue.Queue(maxsize=500)
        with self.lock:
            self.clients.add(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            self.clients.discard(q)


def make_handler(hub: Hub, token: str | None, allowed_hosts: set[str]):
    class Handler(BaseHTTPRequestHandler):
        server_version = "uac2-bridge"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):            # keep the console quiet (meters stream constantly)
            pass

        # ---------------------------------------------------------------- guards
        def _deny(self, code, msg):
            body = msg.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
            return host in allowed_hosts                       # blocks DNS-rebinding

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            if not origin:
                return True
            return urlsplit(origin).netloc.lower() == (self.headers.get("Host") or "").lower()

        def _token_ok(self, qs) -> bool:
            if not token:
                return True
            given = (qs.get("token") or [""])[0] or self.headers.get("X-UAC2-Token", "")
            return secrets.compare_digest(given, token)

        # ---------------------------------------------------------------- routes
        def do_GET(self):
            url = urlsplit(self.path)
            qs = parse_qs(url.query)
            if not self._host_ok():
                return self._deny(HTTPStatus.FORBIDDEN, "bad Host header")
            if url.path in STATIC:
                if url.path in ("/", "/index.html") and not self._token_ok(qs):
                    return self._deny(HTTPStatus.UNAUTHORIZED, "open the URL printed by server.py (it includes ?token=...)")
                f = STATIC[url.path]
                body = f.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", TYPES.get(f.suffix, "application/octet-stream"))
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(body)
                return
            if not self._token_ok(qs):
                return self._deny(HTTPStatus.UNAUTHORIZED, "missing or wrong token")
            if url.path == "/api/info":
                body = json.dumps({"bridge": True, **hub.status()}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if url.path == "/api/events":
                return self._events()
            self._deny(HTTPStatus.NOT_FOUND, "not found")

        def _events(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = hub.subscribe()
            try:
                self.wfile.write(f"event: status\ndata: {json.dumps(hub.status())}\n\n".encode())
                self.wfile.flush()
                while True:
                    try:
                        kind, data = q.get(timeout=15)
                    except queue.Empty:
                        self.wfile.write(b": keep-alive\n\n")
                    else:
                        prefix = "event: status\n" if kind == "status" else ""
                        self.wfile.write(f"{prefix}data: {data}\n\n".encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                hub.unsubscribe(q)

        def do_POST(self):
            url = urlsplit(self.path)
            qs = parse_qs(url.query)
            if not self._host_ok() or not self._origin_ok():
                return self._deny(HTTPStatus.FORBIDDEN, "cross-origin request refused")
            if self.headers.get("X-UAC2-Client") != "1":                 # forces a CORS preflight cross-site
                return self._deny(HTTPStatus.FORBIDDEN, "missing X-UAC2-Client header")
            if not self._token_ok(qs):
                return self._deny(HTTPStatus.UNAUTHORIZED, "missing or wrong token")
            if url.path != "/api/send":
                return self._deny(HTTPStatus.NOT_FOUND, "not found")
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > MAX_SYSEX * 3:
                return self._deny(HTTPStatus.BAD_REQUEST, "bad length")
            try:
                raw = bytes.fromhex(self.rfile.read(n).decode("ascii").replace(" ", ""))
            except ValueError:
                return self._deny(HTTPStatus.BAD_REQUEST, "body must be hex")
            if U.decode(raw) is None:
                return self._deny(HTTPStatus.BAD_REQUEST, "not a UAC-2 message from the spec")
            allow = (qs.get("allow_factory_reset") or ["0"])[0] == "1"
            if U.is_factory_reset(raw) and not allow:
                return self._deny(HTTPStatus.FORBIDDEN, "factory reset needs allow_factory_reset=1")
            if not hub.link.connected:
                return self._deny(HTTPStatus.CONFLICT, "device not connected")
            ok = hub.link.send(raw, allow_factory_reset=allow)
            self.send_response(204 if ok else 503)
            self.send_header("Content-Length", "0")
            self.end_headers()

    return Handler


def main():
    ap = argparse.ArgumentParser(description="UAC-2 Mixer web bridge")
    ap.add_argument("--host", default="127.0.0.1", help="interface to bind (default 127.0.0.1; 0.0.0.0 for LAN)")
    ap.add_argument("--http-port", type=int, default=8580)
    ap.add_argument("--port", help="substring of the MIDI port name (default: *UAC-2*Reserved*)")
    ap.add_argument("--simulate", action="store_true", help="use a simulated UAC-2")
    ap.add_argument("--token", help="access token (generated automatically when not bound to localhost)")
    ap.add_argument("--no-token", action="store_true", help="disable the token even on the LAN (not recommended)")
    a = ap.parse_args()

    loopback = a.host in ("127.0.0.1", "localhost", "::1")
    token = None if a.no_token else (a.token or (None if loopback else secrets.token_urlsafe(16)))
    allowed = {"localhost", "127.0.0.1", "::1"}
    if not loopback:
        import socket
        allowed |= {socket.gethostname().lower(), socket.getfqdn().lower(), f"{socket.gethostname().lower()}.local"}
        try:
            ipaddress.ip_address(a.host)
            if a.host not in ("0.0.0.0", "::"):
                allowed.add(a.host)
        except ValueError:
            allowed.add(a.host.lower())
        try:                                          # this machine's LAN addresses
            for info in socket.getaddrinfo(socket.gethostname(), None):
                allowed.add(info[4][0])
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("192.0.2.1", 9))               # no packet is sent; just picks the outgoing interface
            allowed.add(s.getsockname()[0])
            s.close()
        except OSError:
            pass

    hub = Hub(a.port, a.simulate)
    srv = ThreadingHTTPServer((a.host, a.http_port), make_handler(hub, token, allowed))
    srv.daemon_threads = True
    shown = "127.0.0.1" if loopback else sorted(x for x in allowed if x.count(".") == 3 and not x.startswith("127."))[:1] or [a.host]
    host = shown if isinstance(shown, str) else shown[0]
    print(f"UAC-2 Mixer: http://{host}:{a.http_port}/" + (f"?token={token}" if token else ""), flush=True)
    if not loopback:
        print("Anyone with that URL on your network can change the mixer (including +48V).", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        hub.link.close()


if __name__ == "__main__":
    main()
