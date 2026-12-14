"""Web app test: bridge mode (server.py --simulate) and Web MIDI mode (file://, mocked MIDI device).
Optional: needs `pip install playwright` and a Chrome/Chromium.   Run:  python3 tests/test_web.py [outdir]"""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else None
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("skipped: playwright not installed")
    sys.exit(0)

CHROME = os.environ.get("CHROME") or shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")

# A fake Web MIDI device that behaves like the UAC-2 (uses the page's own UAC2 library lazily).
FAKE_WEBMIDI = r"""
(() => {
  const sent = []; window.__sent = sent;
  const state = {};
  let inputHandler = null;
  const input = { name: "ZOOM UAC-2 Reserved Port", state: "connected",
    set onmidimessage(f) { inputHandler = f; }, get onmidimessage() { return inputHandler; } };
  const reply = bytes => setTimeout(() => inputHandler && inputHandler({ data: Uint8Array.from(bytes) }), 5);
  const output = { name: "ZOOM UAC-2 Reserved Port", state: "connected", send(bytes) {
    const U = window.UAC2; sent.push(Array.from(bytes)); const m = U.parse(bytes);
    if (!Object.keys(state).length) for (const p of U.PARAMS) state[p.key] = p.default_raw;
    if (m.kind === "identity_request") reply(U.build("identity_reply", { channel: 0, manufacturer: 0x52, family: 0x69, family_hi: 0, member: 0, member_hi: 0, version: "1.10" }));
    else if (m.kind === "edit_buffer_request") { state["96.0.0"] = 2; state["96.0.1"] = 0x2C44;
      reply(U.msgBulk(Object.entries(state).map(([k, v]) => [...k.split(".").map(Number), v]))); }
    else if (m.kind === "param_change") state[U.keyOf(m.section, m.channel, m.param)] = m.value;
  } };
  const mk = (x) => new Map([["id1", x]]);
  navigator.requestMIDIAccess = async (opts) => { window.__sysexRequested = !!(opts && opts.sysex);
    setInterval(() => inputHandler && inputHandler({ data: Uint8Array.from(window.UAC2.build("meters",
      { values: [0x3F00, 0x3E00, 0x3E00, 0x3D00, 0x3C80, 0x3C00, 0x3E00, 0x3E40] })) }), 50);
    return { inputs: mk(input), outputs: mk(output), onstatechange: null }; };
  window.__fakeState = state;
})();
"""


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def post(url, body, headers):
    req = urllib.request.Request(url, data=body.encode(), headers=headers, method="POST")
    try:
        return urllib.request.urlopen(req).status
    except urllib.error.HTTPError as e:
        return e.code


def main():
    port = free_port()
    srv = subprocess.Popen([sys.executable, str(ROOT / "apps/web/server.py"), "--simulate", "--http-port", str(port)],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        base = f"http://127.0.0.1:{port}/"
        for _ in range(50):
            try:
                urllib.request.urlopen(base + "api/info")
                break
            except Exception:
                time.sleep(0.1)
        info = json.loads(urllib.request.urlopen(base + "api/info").read())
        assert info["bridge"] is True

        # --- bridge API guards
        lb_on = "F0520069312000030100F7"
        assert post(base + "api/send", lb_on, {}) == 403, "needs X-UAC2-Client"
        assert post(base + "api/send", lb_on, {"X-UAC2-Client": "1", "Origin": "http://evil.example"}) == 403
        assert post(base + "api/send", "F0520069317000000000F7", {"X-UAC2-Client": "1"}) == 403, "factory reset guarded"
        assert post(base + "api/send", "F0 01 02 F7", {"X-UAC2-Client": "1"}) == 400, "only spec messages"
        assert post(base.replace("127.0.0.1", "localhost") + "api/send", lb_on, {"X-UAC2-Client": "1", "Host": "attacker.example"}) == 403

        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])

            # --- bridge mode
            page = browser.new_page(viewport={"width": 1180, "height": 760})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base)
            page.wait_for_function("document.querySelector('#status').textContent.includes('kHz')", timeout=5000)
            st = page.inner_text("#status")
            assert "firmware 1.10" in st and "48 kHz" in st and "Python bridge" in st, st
            page.click("button[data-param='mix.loopback']")
            page.click("button[data-param='in1.phantom']")
            page.select_option("#fxType", "2")
            inp = page.locator(".knob input").nth(0)                 # fx.send1
            inp.fill("-12")
            inp.press("Enter")
            page.wait_for_timeout(300)
            # store memory 1, change loopback, recall memory 1
            page.click("#storeBtn")
            page.click("button.mem[data-slot='1']")
            page.click("button[data-param='mix.loopback']")
            page.wait_for_timeout(150)
            page.click("button.mem[data-slot='1']")
            page.wait_for_timeout(300)
            # reload: the state must come back from the (simulated) device
            page.reload()
            page.wait_for_function("document.querySelector('#status').textContent.includes('kHz')", timeout=5000)
            page.wait_for_timeout(400)
            assert "on" in page.get_attribute("button[data-param='mix.loopback']", "class"), "loopback persisted on device"
            assert "on" in page.get_attribute("button[data-param='in1.phantom']", "class")
            assert page.input_value("#fxType") == "2"
            assert page.locator(".knob input").nth(0).input_value() == "-12.0"
            # meters are moving
            h1 = page.eval_on_selector("#pcMeter .cover", "e => e.style.height")
            page.wait_for_timeout(300)
            h2 = page.eval_on_selector("#pcMeter .cover", "e => e.style.height")
            assert h1 != h2, "meters animate"
            # factory reset via the UI (auto-accept the confirm dialog)
            page.once("dialog", lambda d: d.accept())
            page.click("#resetBtn")
            page.wait_for_timeout(1200)
            assert "on" not in page.get_attribute("button[data-param='mix.loopback']", "class"), "factory reset restored defaults"
            for name, val in (("mix.loopback", True), ("in1.phantom", True)):
                page.click(f"button[data-param='{name}']")
            page.wait_for_timeout(600)
            if OUT:
                page.screenshot(path=str(OUT / "web_bridge.png"))
            assert not errors, errors
            page.close()

            # --- Web MIDI mode from file:// (mocked device)
            page = browser.new_page(viewport={"width": 1180, "height": 760})
            page.add_init_script(FAKE_WEBMIDI)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto((ROOT / "apps/web/index.html").as_uri() + "?mode=webmidi")
            page.wait_for_function("document.querySelector('#status').textContent.includes('kHz')", timeout=5000)
            st = page.inner_text("#status")
            assert "Web MIDI" in st and "44.1 kHz" in st, st
            assert page.evaluate("window.__sysexRequested")
            page.click("button[data-param='mix.loopback']")
            page.click("button[data-param='fx.on']")
            page.wait_for_timeout(200)
            sent = page.evaluate("window.__sent.map(a => a.map(b => b.toString(16).padStart(2,'0')).join(' '))")
            assert "f0 52 00 69 31 20 00 03 01 00 f7" in sent, sent
            assert "f0 52 00 69 31 30 00 03 00 00 f7" in sent, sent
            assert not any(s.startswith("f0 52 00 69 31 70") for s in sent), "no factory reset sent"
            if OUT:
                page.screenshot(path=str(OUT / "web_webmidi.png"))
            # narrow (phone) layout renders without errors
            page.set_viewport_size({"width": 400, "height": 900})
            page.wait_for_timeout(200)
            if OUT:
                page.screenshot(path=str(OUT / "web_phone.png"))
            assert not errors, errors
            browser.close()
        print("web app tests passed (bridge + Web MIDI)")
    finally:
        srv.terminate()
        try:
            out, _ = srv.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            srv.kill()


if __name__ == "__main__":
    main()
