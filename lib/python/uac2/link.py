"""
MIDI I/O for the UAC-2: port discovery, a blocking Device for scripts and the CLI,
a callback-driven Link for GUIs and servers, and SimLink (a simulated UAC-2).

Uses mido + python-rtmidi (CoreMIDI on macOS, ALSA on Linux, WinMM on Windows).
"""
from __future__ import annotations

import math
import re
import threading
import time

from .protocol import (BY_NAME, DEVICE_ID, FORBIDDEN_SECTIONS, MANUFACTURER_ID, PARAMS, PORT_FALLBACK_INDEX,
                       PORT_NAME_REGEX, Q86_NEG_INF_RAW, build, db_to_q86, is_factory_reset, msg_bulk,
                       msg_dump_request, parse, q86_to_db)

_PORT_RE = re.compile(PORT_NAME_REGEX, re.I)


def _mido():
    try:
        import mido
        mido.set_backend("mido.backends.rtmidi")
        return mido
    except ImportError:
        raise RuntimeError("needs:  pip install mido python-rtmidi") from None


def pick_port(names: list[str], override: str | None = None) -> str | None:
    """Choose the UAC-2 control port from a list of MIDI port names."""
    if override:
        hits = [n for n in names if override.lower() in n.lower()]
        return hits[0] if hits else None
    hits = [n for n in names if _PORT_RE.search(n)]
    if hits:
        return hits[0]
    uac = [n for n in names if "UAC-2" in n]
    return uac[PORT_FALLBACK_INDEX] if len(uac) > PORT_FALLBACK_INDEX else None


def list_ports() -> tuple[list[str], list[str]]:
    mido = _mido()
    return mido.get_input_names(), mido.get_output_names()


# ----------------------------------------------------------------------------- blocking device (CLI/scripts)

class Device:
    """Blocking request/response access. Raises RuntimeError if the port isn't found."""

    def __init__(self, port: str | None = None):
        self.mido = _mido()
        in_name = pick_port(self.mido.get_input_names(), port)
        out_name = pick_port(self.mido.get_output_names(), port)
        if not in_name or not out_name:
            raise RuntimeError("ZOOM UAC-2 Reserved Port not found (see `uac2 ports`, or pass --port)")
        self.inp = self.mido.open_input(in_name)
        self.out = self.mido.open_output(out_name)
        self.names = (in_name, out_name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self.inp.close()
        self.out.close()

    def send(self, raw: bytes):
        assert raw[0] == 0xF0 and raw[-1] == 0xF7
        self.out.send(self.mido.Message("sysex", data=list(raw[1:-1])))

    def recv(self, timeout: float):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            msg = self.inp.poll()
            if msg is None:
                time.sleep(0.002)
            elif msg.type == "sysex":
                yield parse(bytes([0xF0, *msg.data, 0xF7]))
            else:
                yield {"kind": "channel", "bytes": list(msg.bytes()), "mido": msg}

    def request(self, raw: bytes, want: str, timeout: float = 2.0) -> dict | None:
        for _ in self.inp.iter_pending():
            pass
        self.send(raw)
        return next((m for m in self.recv(timeout) if m["kind"] == want), None)

    def dump(self) -> dict[tuple, int]:
        m = self.request(msg_dump_request(), "edit_buffer_dump")
        if not m:
            raise RuntimeError("no edit-buffer dump (0x28) received within 2 s")
        return {(s, c, p): v for s, c, p, v in m["unit_tuples"]}


# ----------------------------------------------------------------------------- callback link (GUIs/servers)

class Link:
    """Callback-driven connection.

    on_message(raw: bytes) is called from the MIDI backend's thread for every SysEx received.
    on_state(connected: bool, names) is called on connect/disconnect.
    Call poll() every second or two: it (re)connects after hot-plug and notices unplugging.
    """

    def __init__(self, on_message, port: str | None = None, on_state=None):
        self.on_message, self.port, self.on_state = on_message, port, on_state
        self.inp = self.out = None
        self.names: tuple[str, str] | None = None

    @property
    def connected(self) -> bool:
        return self.out is not None

    def _cb(self, msg):
        if msg.type == "sysex":
            self.on_message(bytes([0xF0, *msg.data, 0xF7]))

    def open(self) -> bool:
        mido = _mido()
        i = pick_port(mido.get_input_names(), self.port)
        o = pick_port(mido.get_output_names(), self.port)
        if not i or not o:
            return False
        self.inp = mido.open_input(i, callback=self._cb)
        self.out = mido.open_output(o)
        self.names = (i, o)
        if self.on_state:
            self.on_state(True, self.names)
        return True

    def close(self):
        for p in (self.inp, self.out):
            try:
                if p:
                    p.close()
            except Exception:
                pass
        was = self.connected
        self.inp = self.out = None
        self.names = None
        if was and self.on_state:
            self.on_state(False, None)

    def poll(self) -> bool:
        """Returns True when a (re)connection just happened."""
        if self.connected:
            if self.names[0] not in _mido().get_input_names():
                self.close()
            return False
        return self.open()

    def send(self, raw: bytes, allow_factory_reset: bool = False) -> bool:
        if not self.connected or len(raw) < 3 or raw[0] != 0xF0 or raw[-1] != 0xF7:
            return False
        if not allow_factory_reset and _forbidden(raw):
            raise ValueError("refusing to send a factory-reset/forbidden-section message")
        try:
            self.out.send(_mido().Message("sysex", data=list(raw[1:-1])))
            return True
        except Exception:
            self.close()
            return False


def _forbidden(raw: bytes) -> bool:
    return is_factory_reset(raw)


# ----------------------------------------------------------------------------- simulator

class SimLink(Link):
    """A simulated UAC-2 with the same interface as Link (for --simulate and for tests).

    Answers identity and dump requests, applies parameter changes, and streams meters from
    a background thread, the same way the real backend calls on_message.
    """

    NAME = "SIMULATED ZOOM UAC-2 Reserved Port"

    def __init__(self, on_message, port=None, on_state=None, meter_hz: float = 20.0, firmware: str = "1.10"):
        super().__init__(on_message, port, on_state)
        self.state = self.defaults()
        self.sent: list[bytes] = []
        self.meter_hz, self.firmware = meter_hz, firmware
        self._stop = None

    @staticmethod
    def defaults() -> dict:
        st = {p.key: p.default_raw for p in PARAMS}
        st[BY_NAME["extra.fs_hi"].key], st[BY_NAME["extra.fs_lo"].key] = 48000 >> 14, 48000 & 0x3FFF
        return st

    def open(self) -> bool:
        if self.connected:
            return False
        self.out = object()
        self.names = (self.NAME, self.NAME)
        self._stop = threading.Event()
        threading.Thread(target=self._meters, daemon=True).start()
        if self.on_state:
            self.on_state(True, self.names)
        return True

    def close(self):
        if self._stop:
            self._stop.set()
        was = self.connected
        self.out = None
        self.names = None
        if was and self.on_state:
            self.on_state(False, None)

    def poll(self) -> bool:
        return False if self.connected else self.open()

    def _reply(self, raw: bytes):
        threading.Timer(0.01, self.on_message, args=(raw,)).start()

    def send(self, raw: bytes, allow_factory_reset: bool = False) -> bool:
        if not self.connected:
            return False
        if not allow_factory_reset and _forbidden(raw):
            raise ValueError("refusing to send a factory-reset/forbidden-section message")
        self.sent.append(bytes(raw))
        m = parse(raw)
        if m["kind"] == "identity_request":
            self._reply(build("identity_reply", channel=0, manufacturer=MANUFACTURER_ID, family=DEVICE_ID,
                              family_hi=0, member=0, member_hi=0, version=self.firmware))
        elif m["kind"] == "edit_buffer_request":
            self._reply(msg_bulk([(*k, v) for k, v in sorted(self.state.items())]))
        elif m["kind"] == "param_change":
            s, c, p, v = m["unit"]
            if s in FORBIDDEN_SECTIONS:                       # factory reset
                self.state.clear()
                self.state.update(self.defaults())
            else:
                self.state[(s, c, p)] = v
        elif m["kind"] == "edit_buffer_dump":
            for s, c, p, v in m["unit_tuples"]:
                self.state[(s, c, p)] = v
        return True

    def _meters(self):
        stop, t0 = self._stop, time.monotonic()
        st = self.state
        k = {n: BY_NAME[n].key for n in ("mix.in1", "mix.in2", "mix.computer", "out.volume", "out.mute")}
        while not stop.wait(1.0 / self.meter_hz):
            t = time.monotonic() - t0

            def lvl(base, f):
                return max(-127.0, min(0.0, base + 9 * math.sin(t * f) + 3 * math.sin(t * f * 3.7)))
            in1, in2, pcl, pcr = lvl(-14, 2.1), lvl(-20, 1.3), lvl(-12, 0.9), lvl(-13, 1.1)
            out = max(in1 + q86_to_db(st[k["mix.in1"]]), in2 + q86_to_db(st[k["mix.in2"]]),
                      pcl + q86_to_db(st[k["mix.computer"]])) + q86_to_db(st[k["out.volume"]])
            out_raw = Q86_NEG_INF_RAW if st[k["out.mute"]] or out <= -127 else db_to_q86(min(0.0, out))
            vals = [db_to_q86(x) for x in (in1, in2, in1, in2, pcl, pcr)] + [out_raw, out_raw]
            self.on_message(build("meters", values=vals))
