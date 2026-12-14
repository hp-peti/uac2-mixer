"""Conformance + unit tests for the Python library.  Run:  python3 tests/test_protocol.py   (or pytest)"""
import json
import math
import queue
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib" / "python"))
import uac2 as U  # noqa: E402

V = json.loads((ROOT / "spec" / "test_vectors.json").read_text())


def h(x):
    return int(x, 0) if isinstance(x, str) else x


def hx(s):
    return bytes.fromhex(s.replace(" ", ""))


def test_generated_files_up_to_date():
    r = subprocess.run([sys.executable, str(ROOT / "codegen" / "generate.py"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_q86_vectors():
    for v in V["q86"]:
        db = -math.inf if v["db"] == "-inf" else v["db"]
        assert U.db_to_q86(db) == h(v["raw"]), v
        if v["db"] != "-inf":
            assert U.q86_to_db(h(v["raw"])) == v["db"], v


def ints(x):
    """Recursively turn "0x.." strings from the vectors into ints."""
    if isinstance(x, dict):
        return {k: ints(v) for k, v in x.items()}
    if isinstance(x, list):
        return [ints(v) for v in x]
    return int(x, 16) if isinstance(x, str) and x.startswith("0x") else x


def test_build_vectors():
    for v in V["build"]:
        got = U.build(v["message"], **ints(v["fields"]))
        assert got == hx(v["bytes"]), (v, got.hex(" "))
    assert U.msg_factory_reset() == hx("F0 52 00 69 31 70 00 00 00 00 F7")
    assert U.msg_bulk([(0x10, 0, 5, 1), (0x20, 0, 7, 0x180)]) == hx("F0 52 00 69 28 02 00 10 00 05 01 00 20 00 07 00 03 F7")
    for v in V["build_errors"]:
        try:
            U.build(v["message"], **ints(v["fields"]))
            raise AssertionError(v)
        except ValueError:
            pass


def test_parse_vectors():
    for v in V["parse"]:
        r = U.decode(hx(v["bytes"]))
        if v["message"] is None:
            assert r is None, (v, r)
            continue
        assert r is not None, v
        name, fields = r
        assert name == v["message"] and fields == ints(v["fields"]), (v, r)
    m = U.parse(hx("F0 52 00 69 31 10 01 05 01 00 F7"))
    assert m["kind"] == "param_change" and m["unit"] == (0x10, 1, 5, 1)


def test_sample_rate_and_reset_vectors():
    hi, lo = U.BY_NAME["extra.fs_hi"].key, U.BY_NAME["extra.fs_lo"].key
    for v in V["sample_rate"]:
        assert U.sample_rate({hi: h(v["fs_hi"]), lo: h(v["fs_lo"])}) == v["hz"], v
    for v in V["factory_reset_detection"]:
        assert U.is_factory_reset(hx(v["bytes"])) == v["is_factory_reset"], v


def test_param_table_sanity():
    keys = [p.key for p in U.PARAMS]
    assert len(keys) == len(set(keys))
    assert all(p.section not in U.FORBIDDEN_SECTIONS for p in U.SETTABLE)
    for p in U.PARAMS:
        assert p.decode(p.default_raw)                     # defaults are decodable
        if p.writable and p.kind != "raw":
            assert p.encode(p.decode(p.default_raw).replace(" dB", "")) == p.default_raw, p.name


def test_encode_user_text():
    P = U.BY_NAME
    assert P["in1.phantom"].encode("on") == 1 and P["in2.hiz"].encode("off") == 0
    assert P["mix.in1"].encode("-inf") == 0x2040 and P["mix.in1"].encode("+6") == 0x180
    assert P["fx.type"].encode("HALL1") == 2 and P["fx.type"].decode(7) == "ECHO2"
    for bad in (("mix.in1", "7"), ("fx.type", "8"), ("mix.pan1", "101"), ("in1.locut", "maybe")):
        try:
            P[bad[0]].encode(bad[1])
            raise AssertionError(bad)
        except ValueError:
            pass


def test_extract_sysex():
    txt = b"12:00 To ZOOM UAC-2 Reserved Port  SysEx  F0 52 00 69 31 10 00 05 01 00 F7\nnoise\n F0 52 00 69 29 F7"
    assert U.extract_sysex(txt) == [hx("F0 52 00 69 31 10 00 05 01 00 F7"), hx("F0 52 00 69 29 F7")]
    b = U.msg_bulk([(0x10, 0, 5, 1)]) + U.msg_dump_request()
    assert U.extract_sysex(b) == [U.msg_bulk([(0x10, 0, 5, 1)]), U.msg_dump_request()]


def test_simlink_roundtrip():
    q = queue.Queue()
    s = U.SimLink(q.put, meter_hz=50)
    assert s.poll() and s.connected
    s.send(U.msg_identity_request())
    s.send(U.msg_param(0x20, 0, 3, 1))
    s.send(U.msg_dump_request())
    try:
        s.send(U.msg_factory_reset())
        raise AssertionError("factory reset must be refused by default")
    except ValueError:
        pass
    kinds, deadline = [], time.monotonic() + 1
    while time.monotonic() < deadline and not {"identity_reply", "edit_buffer_dump", "meters"} <= set(kinds):
        try:
            kinds.append(U.parse(q.get(timeout=0.2))["kind"])
        except queue.Empty:
            pass
    s.close()
    assert {"identity_reply", "edit_buffer_dump", "meters"} <= set(kinds), kinds
    assert s.state[(0x20, 0, 3)] == 1


def test_pick_port():
    mac = ["ZOOM UAC-2 MIDI I/O Port", "ZOOM UAC-2 Reserved Port", "IAC Driver Bus 1"]
    alsa = ["Midi Through:Midi Through Port-0 14:0", "ZOOM UAC-2:ZOOM UAC-2 MIDI 1 20:0", "ZOOM UAC-2:ZOOM UAC-2 MIDI 2 20:1"]
    assert U.pick_port(mac) == "ZOOM UAC-2 Reserved Port"
    assert U.pick_port(alsa) == "ZOOM UAC-2:ZOOM UAC-2 MIDI 2 20:1"
    assert U.pick_port(["Something else"]) is None
    assert U.pick_port(mac, "IAC") == "IAC Driver Bus 1"


def test_cli_simulated():
    def run(*args):
        r = subprocess.run([sys.executable, "-m", "uac2", "--simulate", *args], capture_output=True, text=True,
                           cwd=ROOT / "lib" / "python")
        return r.returncode, r.stdout + r.stderr
    code, out = run("id")
    assert code == 0 and "firmware='1.10'" in out, out
    code, out = run("set", "mix.loopback", "on", "mix.in1", "-6")
    assert code == 0 and "F0 52 00 69 31 20 00 05 00 7D F7" in out, out
    code, out = run("raw", "0x70", "0", "0", "0")
    assert code != 0 and "FACTORY RESET" in out


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for n, f in tests:
        f()
        print("ok  ", n)
    print(f"{len(tests)} Python tests passed")
