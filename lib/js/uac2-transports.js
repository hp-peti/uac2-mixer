// uac2-transports.js - browser transports for the UAC-2 (needs uac2.js loaded first -> globalThis.UAC2).
//
//   WebMidiTransport : talks to the device directly with Web MIDI (Chrome, Edge, Opera; needs SysEx permission)
//   BridgeTransport  : talks to apps/web/server.py over HTTP (Server-Sent Events + POST); works in any browser
//
// Both expose:  await t.start(onMessage(bytesArray), onState(connected, portName, via));  await t.send(bytes[, allowReset])
(function (root, factory) {
  const api = factory(root.UAC2);
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.UAC2Transports = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function (U) {
  "use strict";

  class WebMidiTransport {
    constructor() { this.name = "Web MIDI"; this.connected = false; this.input = this.output = null; }
    static supported() { return typeof navigator !== "undefined" && !!navigator.requestMIDIAccess; }
    pick(ports) {
      const list = Array.from(ports.values()), re = new RegExp(U.spec.port_name_regex, "i");
      return list.find(p => re.test(p.name)) || list.filter(p => /UAC-2/i.test(p.name))[U.spec.port_fallback_index] || null;
    }
    async start(onMessage, onState) {
      this.onMessage = onMessage; this.onState = onState;
      if (!WebMidiTransport.supported()) { onState(false, "", "this browser has no Web MIDI: use Chrome/Edge, or run apps/web/server.py"); return; }
      this.access = await navigator.requestMIDIAccess({ sysex: true });   // throws if the user denies
      this.access.onstatechange = () => this.bind();
      this.bind();
    }
    bind() {
      const inp = this.pick(this.access.inputs), out = this.pick(this.access.outputs);
      const ok = !!(inp && out && inp.state === "connected" && out.state === "connected");
      if (ok && (inp !== this.input || out !== this.output || !this.connected)) {
        if (this.input) this.input.onmidimessage = null;
        this.input = inp; this.output = out;
        inp.onmidimessage = e => { if (e.data[0] === 0xF0) this.onMessage(Array.from(e.data)); };
        this.connected = true; this.onState(true, out.name, this.name);
      } else if (!ok && this.connected) {
        if (this.input) this.input.onmidimessage = null;
        this.connected = false; this.input = this.output = null; this.onState(false, "", this.name);
      } else if (!ok) this.onState(false, "", this.name);
    }
    async send(bytes, allowReset = false) {
      if (!this.connected) return false;
      if (!allowReset && U.isFactoryReset(bytes)) throw new Error("refusing factory-reset message");
      try { this.output.send(bytes); return true; } catch (e) { return false; }
    }
  }

  class BridgeTransport {
    constructor(token = null, base = "") { this.name = "Python bridge"; this.connected = false; this.token = token; this.base = base; }
    url(path, extra = {}) {
      const q = new URLSearchParams(extra); if (this.token) q.set("token", this.token);
      const s = q.toString(); return `${this.base}${path}${s ? "?" + s : ""}`;
    }
    static async detect(token = null, base = "") {
      if (typeof location === "undefined" || !location.protocol.startsWith("http")) return false;
      try { const t = new BridgeTransport(token, base), r = await fetch(t.url("api/info"));
        return r.ok && !!(await r.json()).bridge; } catch (e) { return false; }
    }
    async start(onMessage, onState) {
      this.es = new EventSource(this.url("api/events"));
      this.es.onmessage = ev => onMessage(U.fromHex(ev.data));
      this.es.addEventListener("status", ev => { const s = JSON.parse(ev.data);
        this.connected = s.connected; onState(s.connected, s.port || "", this.name); });
      this.es.onerror = () => { if (this.connected) { this.connected = false; onState(false, "", this.name + " (server unreachable, retrying)"); } };
    }
    async send(bytes, allowReset = false) {
      if (!allowReset && U.isFactoryReset(bytes)) throw new Error("refusing factory-reset message");
      try {
        const r = await fetch(this.url("api/send", allowReset ? { allow_factory_reset: "1" } : {}),
          { method: "POST", body: U.toHex(bytes), headers: { "X-UAC2-Client": "1" } });
        return r.ok;
      } catch (e) { return false; }
    }
  }

  return { WebMidiTransport, BridgeTransport };
});
