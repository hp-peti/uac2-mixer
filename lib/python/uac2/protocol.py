"""
Pure protocol code for the ZOOM UAC-2 mixer: value encodings, message builders and the parser.
No I/O here. All constants and tables come from the generated .spec module.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .spec import *  # noqa: F401,F403  (generated constants)
from . import spec as _spec

# ----------------------------------------------------------------------------- encodings


def q86_to_db(v: int) -> float:
    """14-bit two's-complement Q8.6 -> dB."""
    v &= 0x3FFF
    if v & 0x2000:
        v -= 0x4000
    return v / 64.0


def db_to_q86(db: float) -> int:
    """dB -> 14-bit two's-complement Q8.6. -inf (or <= -127) maps to the fader floor 0x2040."""
    if db is None or db <= Q86_NEG_INF_DB:
        return Q86_NEG_INF_RAW
    v = max(-0x2000, min(0x1FFF, int(round(db * 64))))
    return v & 0x3FFF


def split14(v: int) -> tuple[int, int]:
    return v & 0x7F, (v >> 7) & 0x7F


def join14(lo: int, hi: int) -> int:
    return (lo & 0x7F) | ((hi & 0x7F) << 7)


# ----------------------------------------------------------------------------- generic message codec
# Interprets the declarative layouts in spec.MESSAGES (see spec/uac2.json "message_layout_types").
# A port to another language needs exactly this, plus the encodings above.


def _single(item: list) -> str | None:
    return item[0]["name"] if len(item) == 1 else None


def _encode(layout: list, fields: dict, out: list, where: str):
    for el in layout:
        t = el["type"]
        if t == "const":
            out += el["bytes"]
            continue
        name = el["name"]
        if name not in fields:
            raise ValueError(f"{where}: missing field '{name}'")
        v = fields[name]
        if t == "u7":
            if not 0 <= int(v) <= 0x7F:
                raise ValueError(f"{where}.{name}: {v} is not 0..127")
            out.append(int(v))
        elif t == "u14":
            if not 0 <= int(v) <= 0x3FFF:
                raise ValueError(f"{where}.{name}: {v} is not 0..16383")
            out += split14(int(v))
        elif t == "ascii":
            b = str(v).encode("ascii")
            if len(b) != el["length"]:
                raise ValueError(f"{where}.{name}: needs {el['length']} ASCII characters")
            out += b
        elif t == "list":
            items = list(v)
            if el["count"] == "u14":
                out += split14(len(items))
            one = _single(el["item"])
            for it in items:
                _encode(el["item"], {one: it} if one else it, out, f"{where}.{name}[]")


def build(name: str, **fields) -> bytes:
    """Encode message `name` from spec.MESSAGES. List items: dicts, or plain values for one-field items."""
    if name not in MESSAGES:
        raise ValueError(f"unknown message {name!r}")
    out: list[int] = []
    _encode(MESSAGES[name]["layout"], fields, out, name)
    return bytes(out)


def _decode(layout: list, d, i: int, end: int):
    """Returns (fields, next_index) or None if `d` doesn't match. `end` = index of the closing F7."""
    out = {}
    for el in layout:
        t = el["type"]
        if t == "const":
            n = len(el["bytes"])
            if list(d[i:i + n]) != el["bytes"]:
                return None
            i += n
        elif t == "u7":
            if i >= end or d[i] > 0x7F:
                return None
            out[el["name"]], i = d[i], i + 1
        elif t == "u14":
            if i + 2 > end or d[i] > 0x7F or d[i + 1] > 0x7F:
                return None
            out[el["name"]], i = join14(d[i], d[i + 1]), i + 2
        elif t == "ascii":
            n = el["length"]
            if i + n > end:
                return None
            out[el["name"]], i = bytes(d[i:i + n]).decode("ascii", "replace"), i + n
        elif t == "list":
            one, items = _single(el["item"]), []
            if el["count"] == "u14":
                if i + 2 > end:
                    return None
                count, i = join14(d[i], d[i + 1]), i + 2
            else:
                count = None
            while (len(items) < count) if count is not None else (i < end):
                r = _decode(el["item"], d, i, end)
                if r is None:
                    return None
                f, i = r
                items.append(f[one] if one else f)
            out[el["name"]] = items
    return out, i


def decode(raw: bytes) -> tuple[str, dict] | None:
    """Match `raw` against every layout in spec.MESSAGES; returns (name, fields) or None."""
    d = list(raw)
    if len(d) < 3 or d[0] != 0xF0 or d[-1] != 0xF7:
        return None
    for name, m in MESSAGES.items():
        r = _decode(m["layout"], d, 0, len(d) - 1)
        if r is not None and r[1] == len(d):
            return name, r[0]
    return None


# ----------------------------------------------------------------------------- convenience builders

def msg_identity_request() -> bytes:
    return build("identity_request")


def msg_dump_request() -> bytes:
    return build("edit_buffer_request")


def msg_param(section: int, channel: int, param: int, value: int) -> bytes:
    return build("param_change", section=section, channel=channel, param=param, value=value)


def msg_bulk(units) -> bytes:
    """Edit-buffer write: units = [(section, channel, param, value), ...]."""
    return build("edit_buffer_dump", units=[dict(section=s, channel=c, param=p, value=v) for s, c, p, v in units])


def msg_factory_reset() -> bytes:
    return msg_param(*FACTORY_RESET)


def touched_sections(raw: bytes) -> set[int]:
    r = decode(raw)
    if not r:
        return set()
    name, f = r
    if "section" in f:
        return {f["section"]}
    return {u["section"] for u in f.get("units", []) if isinstance(u, dict)}


def is_factory_reset(raw: bytes) -> bool:
    """True if a message would touch a forbidden section (factory reset)."""
    return bool(touched_sections(raw) & set(FORBIDDEN_SECTIONS))


# ----------------------------------------------------------------------------- parameters

@dataclass(frozen=True)
class Param:
    name: str
    section: int
    channel: int
    param: int
    kind: str            # bool | int | db | enum | raw
    lo: float
    hi: float
    default: float
    default_raw: int
    access: str          # rw | ro
    label: str
    note: str = ""
    enum: tuple = ()

    @property
    def key(self) -> tuple[int, int, int]:
        return (self.section, self.channel, self.param)

    @property
    def writable(self) -> bool:
        return self.access == "rw"

    def encode(self, text) -> int:
        """User text ('on', '-6', '-inf', 'HALL1', '42') -> raw value. Raises ValueError."""
        t = str(text).strip().lower()
        if self.kind == "bool":
            if t in ("1", "on", "true", "yes"):
                return 1
            if t in ("0", "off", "false", "no"):
                return 0
            raise ValueError(f"{self.name}: expected on/off")
        if self.kind == "enum":
            names = [x.lower() for x in self.enum]
            if t in names:
                return names.index(t)
            v = int(t, 0)
            if not 0 <= v < len(self.enum):
                raise ValueError(f"{self.name}: 0..{len(self.enum) - 1} or one of {list(self.enum)}")
            return v
        if self.kind == "db":
            db = -math.inf if t in ("-inf", "inf", "off", "mute") else float(t)
            if not math.isinf(db) and not (self.lo <= db <= self.hi):
                raise ValueError(f"{self.name}: {self.lo:g}..{self.hi:+g} dB or -inf")
            return db_to_q86(db)
        v = int(t, 0)
        if not self.lo <= v <= self.hi:
            raise ValueError(f"{self.name}: {self.lo:g}..{self.hi:g}")
        return v

    def decode(self, raw: int) -> str:
        if self.kind == "bool":
            return "on" if raw else "off"
        if self.kind == "enum":
            return self.enum[raw] if 0 <= raw < len(self.enum) else f"#{raw}"
        if self.kind == "db":
            db = q86_to_db(raw)
            return "-inf dB" if db <= Q86_NEG_INF_DB else f"{db:+.2f} dB"
        return str(raw)


PARAMS: list[Param] = [
    Param(d["name"], d["section"], d["channel"], d["param"], d["type"], d["min"], d["max"], d["default"],
          d["default_raw"], d["access"], d["label"], d["notes"], ENUMS.get(d["enum"], ()) if d["enum"] else ())
    for d in _spec.PARAMS
]
BY_NAME = {p.name: p for p in PARAMS}
BY_KEY = {p.key: p for p in PARAMS}
SETTABLE = [p for p in PARAMS if p.writable]


def describe_unit(s: int, c: int, p: int, v: int) -> str:
    prm = BY_KEY.get((s, c, p))
    if prm:
        return f"{prm.name:<13} = {prm.decode(v):<12} (raw 0x{v:04x})"
    sec = SECTIONS.get(s, f"0x{s:02x}")
    return f"?{sec}[{c}].p{p:<6} = raw 0x{v:04x} ({v})"


def sample_rate(state: dict) -> int | None:
    """state: {(section, channel, param): raw} -> sample rate in Hz, if known."""
    hi, lo = state.get(BY_NAME["extra.fs_hi"].key), state.get(BY_NAME["extra.fs_lo"].key)
    if hi is None or lo is None:
        return None
    return ((hi << 14) & 0x0FFFC000) | lo


def clip_active(peak_raw: int, gain_raw: int | None) -> bool:
    return q86_to_db(peak_raw) >= CLIP_THRESHOLD_DB[1 if not gain_raw else 0]


# ----------------------------------------------------------------------------- parser

def parse(msg: bytes) -> dict:
    """Decode one SysEx message into {"kind": <message name>, **fields, "bytes": [...]}.

    kind is a key of spec.MESSAGES, or "invalid" / "unknown". For convenience, param_change gets
    "unit" = (section, channel, param, value) and edit_buffer_dump gets "unit_tuples".
    """
    d = list(msg)
    r = decode(msg)
    if r is None:
        return {"kind": "invalid" if len(d) < 3 or d[0] != 0xF0 or d[-1] != 0xF7 else "unknown", "bytes": d}
    name, f = r
    m = {"kind": name, **f, "bytes": d}
    if name == "param_change":
        m["unit"] = (f["section"], f["channel"], f["param"], f["value"])
    if name == "edit_buffer_dump":
        m["unit_tuples"] = [(u["section"], u["channel"], u["param"], u["value"]) for u in f["units"]]
    return m


def fmt(m: dict, show_meters: bool = True) -> str | None:
    """One-line human description of a parsed message (None for meters when hidden)."""
    k = m["kind"]
    hx = " ".join(f"{b:02X}" for b in m["bytes"])
    if k == "param_change":
        return f"PARAM  {describe_unit(*m['unit'])}   [{hx}]"
    if k == "edit_buffer_dump":
        return "\n".join([f"DUMP   {len(m['units'])} units"] + ["       " + describe_unit(*u) for u in m["unit_tuples"]])
    if k == "meters":
        if not show_meters:
            return None
        parts = []
        for i, v in enumerate(m["values"]):
            db = q86_to_db(v)
            name = METERS[i] if i < len(METERS) else f"m{i}"
            parts.append(f"{name}={'-inf' if db <= Q86_NEG_INF_DB else f'{db:.1f}'}")
        return "METERS " + " ".join(parts)
    if k == "identity_reply":
        return f"ID     mfr=0x{m['manufacturer']:02X} family=0x{m['family']:02X} firmware={m['version']!r}   [{hx}]"
    return f"{k.upper():<6} [{hx}]"


_HEX_SYSEX = re.compile(r"\bF0(?:[\s,]+[0-9A-Fa-f]{2})*?[\s,]+F7\b", re.I)


def extract_sysex(blob: bytes) -> list[bytes]:
    """Find SysEx messages in raw .syx bytes or in any text containing spaced hex dumps."""
    if blob[:1] == b"\xF0":
        out, cur = [], None
        for b in blob:
            if b == 0xF0:
                cur = [b]
            elif cur is not None:
                cur.append(b)
                if b == 0xF7:
                    out.append(bytes(cur))
                    cur = None
        return out
    text = blob.decode("utf-8", "replace")
    return [bytes(int(x, 16) for x in re.findall(r"[0-9A-Fa-f]{2}", m.group(0))) for m in _HEX_SYSEX.finditer(text)]
