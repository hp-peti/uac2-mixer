// uac2.js - protocol for the ZOOM UAC-2 mixer (pure, no I/O). Browser <script> or CommonJS.
// Constants and the parameter table come from uac2-spec.js (generated from spec/uac2.json).
// Load order in a page: <script src="uac2-spec.js"></script><script src="uac2.js"></script>  -> globalThis.UAC2
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory(require("./uac2-spec.js"));
  else root.UAC2 = factory(root.UAC2_SPEC);
})(typeof globalThis !== "undefined" ? globalThis : this, function (S) {
  "use strict";
  if (!S) throw new Error("uac2.js: load uac2-spec.js first");
  const FN = S.functions;
  const NEG_INF = S.q86_neg_inf_raw;
  const SEC = Object.fromEntries(S.sections.map(s => [s.key.toUpperCase(), s.id]));

  /* ---------------------------------------------------------------- encodings */
  const q86ToDb = v => { v &= 0x3FFF; if (v & 0x2000) v -= 0x4000; return v / 64; };
  const dbToQ86 = db => {
    if (db === -Infinity || db <= S.q86_neg_inf_db) return NEG_INF;
    let v = Math.round(db * 64); v = Math.max(-0x2000, Math.min(0x1FFF, v)); return v & 0x3FFF;
  };
  const split14 = v => [v & 0x7F, (v >> 7) & 0x7F];
  const join14 = (lo, hi) => (lo & 0x7F) | ((hi & 0x7F) << 7);

  /* ---------------------------------------------------------------- generic message codec */
  // Interprets the declarative layouts in spec.messages (see spec/uac2.json "message_layout_types").
  const single = item => (item.length === 1 ? item[0].name : null);
  function encodeLayout(layout, fields, out, where) {
    for (const el of layout) {
      if (el.type === "const") { out.push(...el.bytes); continue; }
      if (!(el.name in fields)) throw new Error(`${where}: missing field '${el.name}'`);
      const v = fields[el.name];
      if (el.type === "u7") { if (!(Number.isInteger(v) && v >= 0 && v <= 0x7F)) throw new Error(`${where}.${el.name}: ${v} is not 0..127`); out.push(v); }
      else if (el.type === "u14") { if (!(Number.isInteger(v) && v >= 0 && v <= 0x3FFF)) throw new Error(`${where}.${el.name}: ${v} is not 0..16383`); out.push(...split14(v)); }
      else if (el.type === "ascii") { const s = String(v); if (s.length !== el.length || /[^\x00-\x7F]/.test(s)) throw new Error(`${where}.${el.name}: needs ${el.length} ASCII characters`);
        for (const ch of s) out.push(ch.charCodeAt(0)); }
      else if (el.type === "list") { const items = Array.from(v), one = single(el.item);
        if (el.count === "u14") out.push(...split14(items.length));
        for (const it of items) encodeLayout(el.item, one ? { [one]: it } : it, out, `${where}.${el.name}[]`); }
    }
  }
  /** encode message `name`; list items are objects, or plain values for one-field items */
  function build(name, fields = {}) {
    const m = S.messages[name]; if (!m) throw new Error(`unknown message ${name}`);
    const out = []; encodeLayout(m.layout, fields, out, name); return out;
  }
  function decodeLayout(layout, d, i, end) {
    const out = {};
    for (const el of layout) {
      if (el.type === "const") { for (let k = 0; k < el.bytes.length; k++) if (d[i + k] !== el.bytes[k]) return null; i += el.bytes.length; }
      else if (el.type === "u7") { if (i >= end || d[i] > 0x7F) return null; out[el.name] = d[i]; i += 1; }
      else if (el.type === "u14") { if (i + 2 > end || d[i] > 0x7F || d[i + 1] > 0x7F) return null; out[el.name] = join14(d[i], d[i + 1]); i += 2; }
      else if (el.type === "ascii") { if (i + el.length > end) return null; out[el.name] = String.fromCharCode(...d.slice(i, i + el.length)); i += el.length; }
      else if (el.type === "list") {
        const one = single(el.item), items = []; let count = null;
        if (el.count === "u14") { if (i + 2 > end) return null; count = join14(d[i], d[i + 1]); i += 2; }
        while (count !== null ? items.length < count : i < end) {
          const r = decodeLayout(el.item, d, i, end); if (!r) return null;
          i = r[1]; items.push(one ? r[0][one] : r[0]);
        }
        out[el.name] = items;
      }
    }
    return [out, i];
  }
  /** match bytes against every message layout -> {name, fields} or null */
  function decode(bytes) {
    const d = Array.from(bytes);
    if (d.length < 3 || d[0] !== 0xF0 || d[d.length - 1] !== 0xF7) return null;
    for (const [name, m] of Object.entries(S.messages)) {
      const r = decodeLayout(m.layout, d, 0, d.length - 1);
      if (r && r[1] === d.length) return { name, fields: r[0] };
    }
    return null;
  }

  /* ---------------------------------------------------------------- convenience builders */
  const msgIdentityRequest = () => build("identity_request");
  const msgDumpRequest = () => build("edit_buffer_request");
  const msgParam = (section, channel, param, value) => build("param_change", { section, channel, param, value });
  const msgBulk = units => build("edit_buffer_dump", { units: units.map(([section, channel, param, value]) => ({ section, channel, param, value })) });
  const msgFactoryReset = () => msgParam(...S.factory_reset);
  function touchedSections(bytes) {
    const r = decode(bytes); if (!r) return [];
    if ("section" in r.fields) return [r.fields.section];
    return (r.fields.units || []).map(u => u.section);
  }
  const isFactoryReset = bytes => touchedSections(bytes).some(s => S.forbidden_sections.includes(s));

  /* ---------------------------------------------------------------- parameters */
  const keyOf = (s, c, p) => `${s}.${c}.${p}`;
  const PARAMS = S.params.map(p => Object.freeze(Object.assign({}, p, {
    key: keyOf(p.section, p.channel, p.param),
    default: p.default_is_neg_inf ? -Infinity : p.default,
    enumValues: p.enum ? S.enums[p.enum] : null,
    writable: p.access === "rw",
  })));
  const BY_NAME = Object.fromEntries(PARAMS.map(p => [p.name, p]));
  const BY_KEY = Object.fromEntries(PARAMS.map(p => [p.key, p]));
  const SETTABLE = PARAMS.filter(p => p.writable);

  /** user text -> raw value; throws on bad input */
  function encodeValue(p, text) {
    const t = String(text).trim().toLowerCase();
    if (p.type === "bool") { if (["1", "on", "true", "yes"].includes(t)) return 1;
      if (["0", "off", "false", "no"].includes(t)) return 0; throw new Error(`${p.name}: expected on/off`); }
    if (p.type === "enum") { const i = p.enumValues.map(x => x.toLowerCase()).indexOf(t); if (i >= 0) return i;
      const v = parseInt(t, 10); if (isNaN(v) || v < 0 || v >= p.enumValues.length) throw new Error(`${p.name}: bad value`); return v; }
    if (p.type === "db") { const db = ["-inf", "inf", "off", "mute"].includes(t) ? -Infinity : Number(t);
      if (Number.isNaN(db) || (db !== -Infinity && (db < p.min || db > p.max))) throw new Error(`${p.name}: ${p.min}..${p.max} dB or -inf`);
      return dbToQ86(db); }
    const v = Number(t); if (!Number.isInteger(v) || v < p.min || v > p.max) throw new Error(`${p.name}: ${p.min}..${p.max}`);
    return v;
  }
  /** raw value -> display text */
  function formatValue(p, raw) {
    if (p.type === "bool") return raw ? "on" : "off";
    if (p.type === "enum") return p.enumValues[raw] || `#${raw}`;
    if (p.type === "db") { const db = q86ToDb(raw); return db <= S.q86_neg_inf_db ? "-inf" : (db >= 0 ? "+" : "") + db.toFixed(1); }
    return String(raw);
  }

  /** state: {key: raw} -> Hz or null */
  function sampleRate(state) {
    const hi = state[BY_NAME["extra.fs_hi"].key], lo = state[BY_NAME["extra.fs_lo"].key];
    return hi === undefined || lo === undefined ? null : (((hi << 14) & 0x0FFFC000) | lo);
  }
  const clipActive = (peakRaw, gainRaw) => q86ToDb(peakRaw) >= S.clip_threshold_db[gainRaw ? 0 : 1];

  /* ---------------------------------------------------------------- parser */
  /** {kind: <message name> | "invalid" | "unknown", ...fields}; param_change also gets unit = [s, c, p, v] */
  function parse(bytes) {
    const d = Array.from(bytes), r = decode(d);
    if (!r) return { kind: d.length < 3 || d[0] !== 0xF0 || d[d.length - 1] !== 0xF7 ? "invalid" : "unknown" };
    const m = Object.assign({ kind: r.name }, r.fields);
    if (r.name === "param_change") m.unit = [m.section, m.channel, m.param, m.value];
    return m;
  }

  const toHex = a => Array.from(a, b => b.toString(16).toUpperCase().padStart(2, "0")).join(" ");
  const fromHex = h => (h.match(/[0-9a-f]{2}/gi) || []).map(x => parseInt(x, 16));

  return {
    spec: S, SEC, FN, FX_TYPE: S.enums.fx_type, METERS: S.meters, SAMPLE_RATES_HZ: S.sample_rates_hz,
    PARAMS, BY_NAME, BY_KEY, SETTABLE, keyOf,
    q86ToDb, dbToQ86, split14, join14,
    build, decode, msgIdentityRequest, msgDumpRequest, msgParam, msgBulk, msgFactoryReset, isFactoryReset, touchedSections,
    encodeValue, formatValue, sampleRate, clipActive, parse, toHex, fromHex,
  };
});
