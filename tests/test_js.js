// Conformance tests for lib/js/uac2.js.   Run:  node tests/test_js.js
"use strict";
const assert = require("assert");
const path = require("path");
const U = require(path.join(__dirname, "..", "lib", "js", "uac2.js"));
const V = require(path.join(__dirname, "..", "spec", "test_vectors.json"));

const h = x => (typeof x === "string" ? parseInt(x, 16) : x);
const hx = s => s.split(/\s+/).filter(Boolean).map(b => parseInt(b, 16));
let n = 0;
function test(name, fn) { fn(); n++; console.log("ok  ", name); }

test("q86 vectors", () => {
  for (const v of V.q86) {
    const db = v.db === "-inf" ? -Infinity : v.db;
    assert.strictEqual(U.dbToQ86(db), h(v.raw), JSON.stringify(v));
    if (v.db !== "-inf") assert.strictEqual(U.q86ToDb(h(v.raw)), v.db);
  }
});

const ints = x => Array.isArray(x) ? x.map(ints)
  : (x && typeof x === "object") ? Object.fromEntries(Object.entries(x).map(([k, v]) => [k, ints(v)]))
  : (typeof x === "string" && x.startsWith("0x")) ? parseInt(x, 16) : x;

test("build vectors", () => {
  for (const v of V.build) assert.deepStrictEqual(U.build(v.message, ints(v.fields)), hx(v.bytes), JSON.stringify(v));
  for (const v of V.build_errors) assert.throws(() => U.build(v.message, ints(v.fields)), JSON.stringify(v));
  assert.deepStrictEqual(U.msgFactoryReset(), hx("F0 52 00 69 31 70 00 00 00 00 F7"));
  assert.deepStrictEqual(U.msgBulk([[0x10, 0, 5, 1], [0x20, 0, 7, 0x180]]), hx("F0 52 00 69 28 02 00 10 00 05 01 00 20 00 07 00 03 F7"));
});

test("parse vectors", () => {
  for (const v of V.parse) {
    const r = U.decode(hx(v.bytes));
    if (v.message === null) { assert.strictEqual(r, null, JSON.stringify(v)); continue; }
    assert.ok(r, JSON.stringify(v));
    assert.strictEqual(r.name, v.message); assert.deepStrictEqual(r.fields, ints(v.fields));
  }
  const m = U.parse(hx("F0 52 00 69 31 10 01 05 01 00 F7"));
  assert.strictEqual(m.kind, "param_change"); assert.deepStrictEqual(m.unit, [0x10, 1, 5, 1]);
});

test("sample rate + factory reset detection", () => {
  const hi = U.BY_NAME["extra.fs_hi"].key, lo = U.BY_NAME["extra.fs_lo"].key;
  for (const v of V.sample_rate) assert.strictEqual(U.sampleRate({ [hi]: h(v.fs_hi), [lo]: h(v.fs_lo) }), v.hz);
  for (const v of V.factory_reset_detection) assert.strictEqual(U.isFactoryReset(hx(v.bytes)), v.is_factory_reset);
});

test("encode / format", () => {
  const P = U.BY_NAME;
  assert.strictEqual(U.encodeValue(P["in1.phantom"], "on"), 1);
  assert.strictEqual(U.encodeValue(P["mix.in1"], "-inf"), 0x2040);
  assert.strictEqual(U.encodeValue(P["mix.in1"], "+6"), 0x180);
  assert.strictEqual(U.encodeValue(P["fx.type"], "HALL1"), 2);
  assert.strictEqual(U.formatValue(P["fx.type"], 7), "ECHO2");
  assert.strictEqual(U.formatValue(P["mix.in1"], 0x3E80), "-6.0");
  for (const [name, bad] of [["mix.in1", "7"], ["fx.type", "8"], ["mix.pan1", "101"], ["in1.locut", "maybe"]])
    assert.throws(() => U.encodeValue(P[name], bad));
  assert.strictEqual(P["mix.in1"].default, -Infinity);
  assert.ok(U.SETTABLE.every(p => !U.spec.forbidden_sections.includes(p.section)));
  assert.ok(!U.SETTABLE.includes(P["in1.gain"]));
});

console.log(`${n} JS tests passed`);
