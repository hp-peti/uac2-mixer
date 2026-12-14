"""
uac2 - command-line control of the ZOOM UAC-2 mixer.

    uac2 ports                     list MIDI ports and which one would be used
    uac2 params                    list every known parameter
    uac2 id                        identity request (firmware version)
    uac2 dump [--json]             read the whole mixer state
    uac2 get NAME...               read selected parameters
    uac2 set NAME VALUE [...]      change parameters, e.g.  uac2 set in1.phantom on mix.in1 -6
    uac2 raw SEC CH PRM VAL        send a raw parameter change (hex or decimal)
    uac2 monitor [--meters]        print everything the device sends
    uac2 watch [--interval S]      poll the state and print what changes (run MixEfx alongside)
    uac2 decode FILE|-             decode SysEx found in a hex dump / MIDI Monitor text / .syx file

Every command accepts --simulate to talk to a simulated UAC-2 instead of the hardware.
Section 0x70 is refused unless you pass --allow-factory-reset: 70/0/0/0 is FACTORY RESET.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from . import protocol as P
from .link import Device, SimLink, list_ports, pick_port


class _SimDevice:
    """Blocking adapter over SimLink, so --simulate works with every command."""

    def __init__(self):
        import queue
        self.q = queue.Queue()
        self.link = SimLink(self.q.put, meter_hz=5)
        self.link.open()
        self.names = self.link.names

    def close(self):
        self.link.close()

    def send(self, raw):
        self.link.send(raw, allow_factory_reset=True)

    def recv(self, timeout):
        import queue
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                yield P.parse(self.q.get(timeout=max(0.0, end - time.monotonic())))
            except queue.Empty:
                return

    def request(self, raw, want, timeout=2.0):
        self.send(raw)
        return next((m for m in self.recv(timeout) if m["kind"] == want), None)

    def dump(self):
        m = self.request(P.msg_dump_request(), "edit_buffer_dump")
        return {(s, c, p): v for s, c, p, v in m["unit_tuples"]}


def _device(a):
    return _SimDevice() if a.simulate else Device(a.port)


def cmd_ports(a):
    ins, outs = list_ports()
    print("inputs:")
    for n in ins:
        print("  ", n)
    print("outputs:")
    for n in outs:
        print("  ", n)
    print("\nwould use:", pick_port(ins, a.port), "/", pick_port(outs, a.port))


def cmd_params(a):
    print(f"{'name':<14}{'sec':>5}{'ch':>4}{'prm':>4}  {'kind':<5} {'acc':<3} {'range':<16} {'default':<10} label")
    for p in P.PARAMS:
        rng = f"{p.lo:g}..{p.hi:g}" if p.kind != "db" else f"-inf..{p.hi:+g} dB"
        note = f"  [{p.note}]" if p.note else ""
        print(f"{p.name:<14}0x{p.section:02x}{p.channel:>4}{p.param:>4}  {p.kind:<5} {p.access:<3} {rng:<16} "
              f"{p.decode(p.default_raw):<10} {p.label}{note}")


def cmd_id(a):
    d = _device(a)
    m = d.request(P.msg_identity_request(), "identity_reply")
    print(P.fmt(m) if m else "no identity reply")
    d.close()


def cmd_dump(a):
    d = _device(a)
    state = d.dump()
    d.close()
    if a.json:
        out = {}
        for k, v in sorted(state.items()):
            prm = P.BY_KEY.get(k)
            out[prm.name if prm else "0x%02x.%d.%d" % k] = {"raw": v, "value": prm.decode(v) if prm else None}
        print(json.dumps(out, indent=1))
    else:
        for k, v in sorted(state.items()):
            print(P.describe_unit(*k, v))
        fs = P.sample_rate(state)
        if fs:
            print(f"(sample rate {fs} Hz)")


def cmd_get(a):
    d = _device(a)
    state = d.dump()
    d.close()
    for name in a.names:
        p = P.BY_NAME.get(name)
        if not p:
            raise ValueError(f"unknown parameter {name}; see `uac2 params`")
        v = state.get(p.key)
        print(f"{name} = {p.decode(v) if v is not None else '(not in dump)'}")


def cmd_set(a):
    if not a.pairs or len(a.pairs) % 2:
        raise ValueError("usage: uac2 set NAME VALUE [NAME VALUE ...]")
    msgs = []
    for name, val in zip(a.pairs[::2], a.pairs[1::2]):
        p = P.BY_NAME.get(name)
        if not p:
            raise ValueError(f"unknown parameter {name}; see `uac2 params`")
        if not p.writable:
            raise ValueError(f"{name} is read-only (use `uac2 raw` to experiment)")
        raw = p.encode(val)
        msgs.append((p, raw, P.msg_param(*p.key, raw)))
    d = None if a.dry_run else _device(a)
    for p, raw, m in msgs:
        print(f"{p.name} <- {p.decode(raw)}   [{m.hex(' ').upper()}]")
        if d:
            d.send(m)
            time.sleep(0.01)
    if d:
        d.close()


def cmd_raw(a):
    s, c, p, v = (int(x, 0) for x in (a.section, a.channel, a.param, a.value))
    m = P.msg_param(s, c, p, v)
    if P.is_factory_reset(m) and not a.allow_factory_reset:
        raise ValueError("refusing section 0x70: 0x70/0/0/0 is FACTORY RESET. Pass --allow-factory-reset if you mean it.")
    print(m.hex(" ").upper())
    if not a.dry_run:
        d = _device(a)
        d.send(m)
        d.close()


def cmd_monitor(a):
    d = _device(a)
    print(f"listening on {d.names[0]}  (Ctrl-C to stop)", file=sys.stderr)
    log = open(a.log, "a") if a.log else None
    try:
        for m in d.recv(float("inf")):
            if log:
                log.write(f"{time.time():.3f} " + " ".join(f"{b:02X}" for b in m["bytes"]) + "\n")
                log.flush()
            line = P.fmt(m, show_meters=a.meters) if m["kind"] != "channel" else f"MIDI   {m['mido']}"
            if line:
                print(time.strftime("%H:%M:%S"), line, flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        d.close()


def cmd_watch(a):
    d = _device(a)
    print("polling the edit buffer; change things in MixEfx or on the unit (Ctrl-C to stop)", file=sys.stderr)
    prev = d.dump()
    try:
        while True:
            time.sleep(a.interval)
            cur = d.dump()
            for k in sorted(set(prev) | set(cur)):
                if prev.get(k) != cur.get(k):
                    prm, old = P.BY_KEY.get(k), prev.get(k)
                    was = prm.decode(old) if prm and old is not None else old
                    print(time.strftime("%H:%M:%S"), P.describe_unit(*k, cur.get(k, 0)), f" (was {was})", flush=True)
            prev = cur
    except KeyboardInterrupt:
        pass
    finally:
        d.close()


def cmd_decode(a):
    blob = sys.stdin.buffer.read() if a.file == "-" else open(a.file, "rb").read()
    msgs = P.extract_sysex(blob)
    if not msgs:
        print("no SysEx found", file=sys.stderr)
    for raw in msgs:
        line = P.fmt(P.parse(raw), show_meters=a.meters)
        if line:
            print(line)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="uac2", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", help="substring of the MIDI port name to use (default: *UAC-2*Reserved*)")
    ap.add_argument("--simulate", action="store_true", help="use a simulated UAC-2")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ports").set_defaults(fn=cmd_ports)
    sub.add_parser("params").set_defaults(fn=cmd_params)
    sub.add_parser("id").set_defaults(fn=cmd_id)
    p = sub.add_parser("dump"); p.add_argument("--json", action="store_true"); p.set_defaults(fn=cmd_dump)
    p = sub.add_parser("get"); p.add_argument("names", nargs="+"); p.set_defaults(fn=cmd_get)
    # REMAINDER so negative dB values like -6 / -inf are not taken for options
    p = sub.add_parser("set", usage="uac2 set [--dry-run] NAME VALUE [NAME VALUE ...]")
    p.add_argument("pairs", nargs=argparse.REMAINDER)
    p.set_defaults(fn=cmd_set)
    p = sub.add_parser("raw")
    for n in ("section", "channel", "param", "value"):
        p.add_argument(n)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--allow-factory-reset", action="store_true")
    p.set_defaults(fn=cmd_raw)
    p = sub.add_parser("monitor"); p.add_argument("--meters", action="store_true"); p.add_argument("--log")
    p.set_defaults(fn=cmd_monitor)
    p = sub.add_parser("watch"); p.add_argument("--interval", type=float, default=0.5); p.set_defaults(fn=cmd_watch)
    p = sub.add_parser("decode"); p.add_argument("file"); p.add_argument("--meters", action="store_true")
    p.set_defaults(fn=cmd_decode)
    a = ap.parse_args(argv)
    if a.cmd == "set":
        a.dry_run = "--dry-run" in a.pairs
        a.pairs = [x for x in a.pairs if x != "--dry-run"]
    try:
        a.fn(a)
    except (ValueError, RuntimeError) as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
