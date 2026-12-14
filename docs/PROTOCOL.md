# ZOOM UAC-2 mixer control protocol

This is how the UAC-2's internal mixer is controlled: the messages UAC-2 MixEfx exchanges with the
device. It was documented for interoperability, so that the hardware can be controlled from current
systems. The UAC-2 uses SysEx device ID **0x69**.

* The machine-readable form of everything here is [`spec/uac2.json`](../spec/uac2.json).
* The exact message layouts and the full parameter table are in [PARAMS.md](PARAMS.md), which is generated from the spec.
* Items marked **(verify)** have not been confirmed on hardware yet.

---

## 1. Transport

| | |
|---|---|
| Physical | The UAC-2's standard USB-MIDI interface. No vendor-specific USB requests are involved, and no ZOOM driver is needed (confirmed on hardware) |
| Port | The device's **second** MIDI port, named **"ZOOM UAC-2 Reserved Port"**. The first one ("MIDI I/O Port") is the DIN jacks |
| Messages | SysEx only |

So anything that can exchange SysEx with that port can run the mixer: CoreMIDI on Apple Silicon,
ALSA on Linux (`amidi -p hw:N,0,1`), WinMM, and Chrome or Edge via Web MIDI.

On Linux the port appeared as `UAC-2 ZOOM UAC-2 Reserved Port` (rawmidi subdevice 1) under USB ID
`1686:f028`. The class-compliant mode reports `1686:f029`. **(verify)** which mode gives you
both audio and the Reserved Port on Linux.

## 2. Messages

Every Zoom message is `F0 52 00 69 <fn> … F7`, where 0x52 is Zoom's manufacturer ID, 0x00 is fixed and 0x69 is the device ID.

| message | fn | direction | purpose |
|---|---|---|---|
| `identity_request` | — | host → device | `F0 7E 00 06 01 F7` (MIDI universal identity request) |
| `identity_reply` | — | device → host | family 0x69; firmware as ASCII `x.yz` in bytes 10–13 |
| `edit_buffer_request` | `29` | host → device | ask for the full state |
| `edit_buffer_dump` | `28` | both | full state from the device, or a bulk write (MEMORY recall) to it |
| `param_change` | `31` | both | set one parameter, or the device reporting a change |
| `meters` | `2A` | device → host | level meters |

From the device, expect only fn 0x28, 0x2A and 0x31 (plus the identity reply).
The byte-exact layouts are in [PARAMS.md](PARAMS.md#messages).

### Values
* Each 14-bit value is sent LSB first, as two 7-bit bytes: `lo = v & 0x7F`, `hi = (v >> 7) & 0x7F`.
* Levels are **Q8.6 dB in 14-bit two's complement**: `dB = sext14(v) / 64`.
  `0x0000` = 0 dB, `0x0180` = +6 dB, `0x3E80` = −6 dB, and **`0x2040` = −127 dB, shown as −∞**, the fader floor.
* Booleans are 0/1. Pans run 0..100 with 50 as centre. The effect type is 0..7
  (ROOM 1, ROOM 2, HALL 1, HALL 2, PLATE 1, PLATE 2, ECHO 1, ECHO 2).

## 3. Parameters

Parameters are addressed as (section, channel, param). The sections are `0x10` input preamp, `0x20` mixer,
`0x30` send effect, `0x40` output, `0x60` extra (sample rate, device → host), and `0x70` control.
**The full table, with ranges and defaults, is in [PARAMS.md](PARAMS.md#parameters).**

> ⚠️ `F0 52 00 69 31 70 00 00 00 00 F7` (section 0x70, all zeros) is what MixEfx sends for
> **FACTORY RESET**. The libraries refuse section 0x70 unless the caller explicitly opts in.

## 4. Meters, CLIP and sample rate

* `meters` carries 8 values: 0/1 are input peaks used only for the CLIP LEDs, 2/3 are the input 1/2 meters,
  4/5 are computer playback L/R, and 6/7 are output L/R. There is no request message for meters,
  so the device streams them on its own **(verify the rate)**.
* CLIP lights when a peak is at or above **−0.25 dB**, or **−0.45 dB** when that input's gain value is 0.
* Sample rate = `((fs_hi << 14) & 0x0FFFC000) | fs_lo` in Hz: 44100, 48000, 88200, 96000, 176400 or 192000.

## 5. Session flow

1. Open the "ZOOM UAC-2 Reserved Port", for both input and output.
2. Send `identity_request` and wait for the reply (retry a few times). It confirms the device and gives the firmware version.
3. Send `edit_buffer_request`. The `edit_buffer_dump` reply gives the complete current state.
4. Every change sends one `param_change`.
5. Incoming `param_change` messages (changes made on the device) and `meters` messages update the UI.
6. **MEMORY 1–3 live on the computer**, not in the device: MixEfx stores them itself, and recalling a slot
   pushes every setting to the device. The new apps do the same, using individual `param_change` messages.

## 6. Open questions (check on hardware)

- [ ] Can `in1.gain`/`in2.gain` be set, or are they only reported? Test with `uac2 raw 0x10 0 0 30`.
- [ ] Does the device send `param_change` when its own switches change (+48V, Hi-Z…)?
- [ ] What is the meter rate, and are meters always on?
- [ ] What does `out.volume` ("DIGITAL LEVEL") do relative to the analog OUTPUT knob?
- [ ] What do mixer P2 (`mix.balance`) and P4 do?
- [ ] On Linux, which USB mode (f028 or f029) gives both audio and the Reserved Port?

The quickest way to check the map against MixEfx: run MixEfx and `uac2 watch` side by side.
CoreMIDI lets both apps share the port. Every control you move in MixEfx is printed as it changes.
