# uac2-mixer

An open replacement for **ZOOM UAC-2 MixEfx**. It runs natively on Apple Silicon (no Rosetta)
and on Linux, and covers every mixer control: +48V, Hi-Z, LO CUT, phase, LOOPBACK, mixer levels
and pans, the send effect (type + 3 sends), digital output level, mute, meters, MEMORY 1–3 and factory reset.

MixEfx turns out to drive the UAC-2 with plain **MIDI SysEx** on the device's second MIDI port
("ZOOM UAC-2 Reserved Port"). It was documented for interoperability by studying how MixEfx talks
to the device; see [docs/PROTOCOL.md](docs/PROTOCOL.md).

> **Status:** tested on a real UAC-2, and it works without ZOOM's drivers installed.
> Every app is also tested against a built-in simulator of the device. A few protocol details are still
> open; see [PROTOCOL.md §6](docs/PROTOCOL.md#6-open-questions-check-on-hardware). Reports from other UAC-2 owners are welcome.

```
spec/uac2.json           single source of truth: constants, message layouts, sections, params, meters
spec/test_vectors.json   byte-exact vectors, checked by hand; every library must pass them
codegen/generate.py      spec -> lib/python/uac2/spec.py, lib/js/uac2-spec.js, docs/PARAMS.md   (--check for CI)
lib/python/uac2/         Python library: protocol + MIDI link + simulator + `uac2` CLI
lib/js/                  JS library: uac2.js (browser or Node) + uac2-transports.js (Web MIDI / bridge)
apps/desktop/            PySide6 desktop app
apps/web/                web app (index.html) + server.py (HTTP bridge, standard library only)
docs/                    PROTOCOL.md (analysis) + PARAMS.md (generated reference)
extras/syx/              ready-made .syx files for a no-install smoke test
tests/                   conformance tests (Python + Node) and app tests
```

## Quick start (macOS)

```sh
cd uac2-mixer
python3.12 -m venv .venv && source .venv/bin/activate   # `brew install python@3.12` if needed (see note)
pip install -e "lib/python[gui]"

uac2 ports                                   # should show "ZOOM UAC-2 Reserved Port"
uac2 id                                      # firmware version
python apps/desktop/uac2_mixer.py            # the desktop app
```

Note: `python-rtmidi` ships prebuilt wheels only for Python ≤ 3.12. On 3.13+ pip compiles it,
which works when the Xcode command-line tools are installed.

You can try everything without the hardware by adding `--simulate`:
`uac2 --simulate dump`, `python apps/desktop/uac2_mixer.py --simulate`, `python apps/web/server.py --simulate`.

### Web app
* **Chrome or Edge:** open `apps/web/index.html` directly (a `file://` URL is fine). It uses Web MIDI and asks for SysEx permission.
* **Any browser, or your phone:** `python apps/web/server.py` and open http://127.0.0.1:8580.
  Add `--host 0.0.0.0` to reach it from the LAN. The server then prints a URL with an access token.

Memories are stored per app on the computer, as they were with MixEfx (the UAC-2 doesn't keep them).
The desktop app writes a JSON file in the app-data folder. The web app uses the browser's localStorage.

### No-install smoke test
In **SysEx Librarian**, set the destination to *ZOOM UAC-2 Reserved Port* and send
`extras/syx/loopback_on.syx` or `loopback_off.syx`. You should hear LOOPBACK switch.

## CLI

```
uac2 dump                                    # full decoded mixer state
uac2 set mix.loopback on in1.phantom off mix.in1 -6 fx.type HALL1
uac2 monitor --meters                        # everything the device sends
uac2 watch                                   # run next to MixEfx: prints each control you move
uac2 decode capture.txt                      # decode hex dumps / MIDI Monitor text / .syx files
uac2 params                                  # parameter table
```
`uac2 raw SEC CH PRM VAL` sends anything, but refuses section 0x70 (`70/0/0/0` is **factory reset**)
unless you pass `--allow-factory-reset`.

## Linux
Same commands. ALSA exposes the Reserved Port as rawmidi subdevice 1 (`amidi -l`).
Check which USB mode (class-compliant switch) gives you both audio and that port. It's listed as an open
question in PROTOCOL.md.

## Development

```sh
python3 codegen/generate.py          # after editing spec/uac2.json
python3 tests/test_protocol.py       # Python library: vectors, codec, CLI, simulator (also runs generate --check)
node tests/test_js.js                # JS library: the same vectors
python3 tests/test_desktop.py        # desktop app, offscreen (needs PySide6)
python3 tests/test_web.py            # web app in Chrome, bridge + Web MIDI modes (needs playwright)
```

### How the spec drives the code
Only **data** is generated: constants, the parameter table and message layouts. Each library hand-writes
three small pieces and must pass `spec/test_vectors.json`:

1. the value encodings: u14 split/join and Q8.6 dB (about 15 lines);
2. a generic **layout interpreter**, `build(name, fields)` / `decode(bytes)`, that reads the message layouts
   (about 60 lines; see `protocol.py` or `uac2.js`). The layout language has five element types: constant bytes,
   `u7`, `u14`, `ascii[n]`, and `list`, which is counted by a u14 or runs to the end;
3. a port adapter (CoreMIDI, ALSA, Web MIDI…).

To port to **C++ or Swift**: add a `gen_cpp` / `gen_swift` function to `codegen/generate.py` that emits the
normalised spec as static tables, write the three pieces above, and run the vectors. A new message, or a
sibling Zoom device, is then a spec edit, not a code change.

## Safety
* +48V and factory reset are real hardware actions. Factory reset always asks for confirmation, and the
  libraries refuse section 0x70 unless the caller explicitly opts in.
* When `server.py` is exposed on the LAN, anyone with the printed URL can change the mixer.

## License

[MIT](LICENSE).

Much of the code and documentation in this repository was written with an AI assistant (Claude, by
Anthropic) working under the maintainer's direction, and tested by the maintainer on the hardware.

## Disclaimer

This is an independent project. It is not affiliated with, endorsed by or supported by ZOOM Corporation.
"ZOOM", "UAC-2" and "MixEfx" are trademarks of their respective owners, used here only to describe
compatibility. No ZOOM software, firmware or artwork is included in this repository. The protocol was
documented for interoperability, so that the hardware keeps working on current systems.
