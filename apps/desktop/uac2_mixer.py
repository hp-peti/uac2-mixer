#!/usr/bin/env python3
"""
UAC-2 Mixer - PySide6 desktop app for the ZOOM UAC-2 (an open replacement for UAC-2 MixEfx).

    pip install -e "lib/python[gui]"          # or: pip install PySide6 mido python-rtmidi
    python3 apps/desktop/uac2_mixer.py              # auto-connects to "ZOOM UAC-2 Reserved Port"
    python3 apps/desktop/uac2_mixer.py --simulate   # no hardware needed
    python3 apps/desktop/uac2_mixer.py --port "UAC-2 MIDI 2"

Runs natively on macOS (Apple Silicon and Intel) and on Linux.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRectF, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPalette, QPen
from PySide6.QtWidgets import (QApplication, QComboBox, QDial, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QMainWindow, QMessageBox, QPushButton, QSizePolicy, QVBoxLayout,
                               QWidget)

try:
    import uac2 as U
except ImportError:                                   # running from a checkout without pip install
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib" / "python"))
    import uac2 as U

# ----------------------------------------------------------------------------- look

BG, PANEL, INSET, TEXT, DIM = "#17181b", "#222429", "#1a1c20", "#e6e6e6", "#8a8f98"
AMBER, RED, GREEN = "#f2a33a", "#e5484d", "#46c26b"

STYLE = f"""
QWidget {{ color: {TEXT}; font-size: 12px; }}
QMainWindow, #root {{ background: {BG}; }}
QFrame#panel {{ background: {PANEL}; border: 1px solid #2f3238; border-radius: 10px; }}
QLabel#panelTitle {{ font-size: 13px; font-weight: 700; letter-spacing: 1px; color: {TEXT}; }}
QLabel#small {{ color: {DIM}; font-size: 11px; }}
QLabel#caption {{ color: {DIM}; font-size: 11px; font-weight: 600; letter-spacing: 0.5px; }}
QPushButton {{ background: #2d3036; border: 1px solid #3a3e45; border-radius: 6px; padding: 5px 10px; }}
QPushButton:hover {{ border-color: #555b64; }}
QPushButton:checked {{ background: {AMBER}; color: #1a1a1a; border-color: {AMBER}; font-weight: 700; }}
QPushButton#phantom:checked {{ background: {RED}; border-color: {RED}; color: white; }}
QPushButton#danger {{ color: {RED}; }}
QPushButton:disabled {{ color: #5a5f66; }}
QLineEdit {{ background: {INSET}; border: 1px solid #33373e; border-radius: 4px; padding: 1px 3px;
             font-family: Menlo, 'DejaVu Sans Mono', monospace; font-size: 11px; }}
QComboBox {{ background: #2d3036; border: 1px solid #3a3e45; border-radius: 6px; padding: 4px 8px; }}
QComboBox QAbstractItemView {{ background: #2d3036; selection-background-color: {AMBER}; }}
QDial {{ background: transparent; }}
"""

METER_TICKS = [0, -3, -6, -9, -12, -18, -24, -36, -48, -55]   # same scale as MixEfx


def meter_pos(db: float) -> float:
    """0..1 position on MixEfx's tick scale (ticks are evenly spaced)."""
    if db >= 0:
        return 1.0
    if db <= METER_TICKS[-1]:
        return 0.0
    for i in range(len(METER_TICKS) - 1):
        a, b = METER_TICKS[i], METER_TICKS[i + 1]
        if b <= db <= a:
            f = (a - db) / (a - b)
            return 1.0 - (i + f) / (len(METER_TICKS) - 1)
    return 0.0


def db_steps(hi: float) -> list[float]:
    """Knob positions for a level control: -inf, then coarse steps at the bottom, fine near the top."""
    s = [-math.inf]
    s += [float(x) for x in range(-60, -30, 2)]
    s += [float(x) for x in range(-30, -12)]
    x = -12.0
    while x <= hi + 1e-9:
        s.append(x)
        x += 0.5
    return s


def fmt_db(db: float) -> str:
    return "-inf" if db <= -127 else f"{db:+.1f}"


def fmt_pan(v: int) -> str:
    return "C" if v == 50 else (f"L{50 - v}" if v < 50 else f"R{v - 50}")


def parse_pan(t: str) -> int:
    t = t.strip().upper()
    if t in ("C", "0", "CENTER"):
        return 50
    if t[:1] in ("L", "R") and t[1:].isdigit():
        n = int(t[1:])
        return max(0, min(100, 50 - n if t[0] == "L" else 50 + n))
    return max(0, min(100, int(t)))


# ----------------------------------------------------------------------------- widgets

class Led(QWidget):
    def __init__(self, color=AMBER, size=10, parent=None):
        super().__init__(parent)
        self.color, self.on = QColor(color), False
        self.setFixedSize(size + 2, size + 2)

    def set_on(self, on: bool):
        if on != self.on:
            self.on = on
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = self.color if self.on else QColor("#3a3d43")
        p.setBrush(c)
        p.setPen(QPen(c.darker(150), 1))
        p.drawEllipse(QRectF(1, 1, self.width() - 2, self.height() - 2))


class Meter(QWidget):
    """Vertical meter with MixEfx's tick scale, falloff and peak hold."""

    def __init__(self, channels=1, parent=None):
        super().__init__(parent)
        self.n = channels
        self.target = [-127.0] * channels
        self.shown = [-127.0] * channels
        self.peak = [(-127.0, 0.0)] * channels
        self.setMinimumSize(28 + 14 * channels, 150)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)

    def set_levels(self, dbs):
        now = time.monotonic()
        for i, db in enumerate(dbs[:self.n]):
            self.target[i] = db
            if db >= self.peak[i][0] or now - self.peak[i][1] > 1.5:
                self.peak[i] = (db, now)

    def tick(self, dt: float):
        changed = False
        for i in range(self.n):
            new = self.target[i] if self.target[i] >= self.shown[i] else max(self.target[i], self.shown[i] - 30 * dt)
            if abs(new - self.shown[i]) > 0.01:
                self.shown[i], changed = new, True
        if changed:
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        top, bot = 6, h - 6
        p.setBrush(QColor(INSET))
        p.setPen(QPen(QColor("#33373e"), 1))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 5, 5)
        # scale
        f = QFont(self.font())
        f.setPointSizeF(7.5)
        p.setFont(f)
        p.setPen(QColor(DIM))
        label_w = 20
        for t in METER_TICKS:
            y = bot - meter_pos(t) * (bot - top)
            p.drawText(QRectF(2, y - 6, label_w - 3, 12), Qt.AlignRight | Qt.AlignVCenter, str(t))
        bar_w = (w - label_w - 6 - 3 * (self.n - 1)) / self.n
        for i in range(self.n):
            x = label_w + 2 + i * (bar_w + 3)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#111215"))
            p.drawRect(QRectF(x, top, bar_w, bot - top))
            lvl = meter_pos(self.shown[i])
            # segments: green / amber / red
            for lo, hi, col in ((-127, -12, GREEN), (-12, -3, AMBER), (-3, 1, RED)):
                a, b = meter_pos(lo), min(meter_pos(hi), lvl)
                if b > a:
                    p.setBrush(QColor(col))
                    p.drawRect(QRectF(x, bot - b * (bot - top), bar_w, (b - a) * (bot - top)))
            pk, _ = self.peak[i]
            if pk > -60:
                y = bot - meter_pos(pk) * (bot - top)
                p.setBrush(QColor(TEXT))
                p.drawRect(QRectF(x, y - 1, bar_w, 2))


class Knob(QWidget):
    """Dial + editable value field bound to one protocol parameter."""
    changed = Signal(int)          # raw 14-bit value

    def __init__(self, prm: U.Param, caption: str, parent=None):
        super().__init__(parent)
        self.prm = prm
        self.is_db = prm.kind == "db"
        self.is_pan = prm.name.startswith("mix.pan")
        self.steps = db_steps(prm.hi) if self.is_db else None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.dial = QDial()
        self.dial.setFixedSize(54, 54)
        self.dial.setNotchesVisible(True)
        self.dial.setWrapping(False)
        if self.is_db:
            self.dial.setRange(0, len(self.steps) - 1)
        else:
            self.dial.setRange(int(prm.lo), int(prm.hi))
        self.dial.setPageStep(4)
        self.edit = QLineEdit()
        self.edit.setFixedWidth(54)
        self.edit.setAlignment(Qt.AlignCenter)
        cap = QLabel(caption)
        cap.setObjectName("caption")
        cap.setAlignment(Qt.AlignCenter)
        for wdg in (self.dial, self.edit, cap):
            lay.addWidget(wdg, 0, Qt.AlignHCenter)
        self.setToolTip(f"{prm.label}\n{prm.name}  (section 0x{prm.section:02X}, param {prm.param})\n"
                        "Double-click the dial to reset. Type a value and press Enter.")
        self.dial.valueChanged.connect(self._dial_moved)
        self.edit.returnPressed.connect(self._typed)
        self.dial.mouseDoubleClickEvent = lambda e: self.set_and_emit(self._default_raw())
        self.raw = None
        self.set_raw(self._default_raw())

    def _default_raw(self):
        return self.prm.default_raw

    def _raw_from_pos(self, pos: int) -> int:
        return U.db_to_q86(self.steps[pos]) if self.is_db else pos

    def _text(self, raw: int) -> str:
        if self.is_db:
            return fmt_db(U.q86_to_db(raw))
        return fmt_pan(raw) if self.is_pan else str(raw)

    def set_raw(self, raw: int):
        """Update from the device; does not emit."""
        self.raw = raw
        self.dial.blockSignals(True)
        if self.is_db:
            db = U.q86_to_db(raw)
            idx = 0 if db <= -127 else min(range(1, len(self.steps)), key=lambda i: abs(self.steps[i] - db))
            self.dial.setValue(idx)
        else:
            self.dial.setValue(raw)
        self.dial.blockSignals(False)
        if not self.edit.hasFocus():
            self.edit.setText(self._text(raw))

    def set_and_emit(self, raw: int):
        self.set_raw(raw)
        self.changed.emit(raw)

    def _dial_moved(self, pos: int):
        raw = self._raw_from_pos(pos)
        self.raw = raw
        self.edit.setText(self._text(raw))
        self.changed.emit(raw)

    def _typed(self):
        t = self.edit.text()
        try:
            raw = self.prm.encode(str(parse_pan(t))) if self.is_pan else self.prm.encode(t)
        except ValueError:
            self.edit.setText(self._text(self.raw))
            return
        self.edit.clearFocus()
        self.set_and_emit(raw)


class Toggle(QPushButton):
    changed = Signal(int)

    def __init__(self, prm: U.Param, text: str, object_name: str = "", parent=None):
        super().__init__(text, parent)
        self.prm = prm
        self.setCheckable(True)
        self.setMinimumWidth(64)
        if object_name:
            self.setObjectName(object_name)
        self.setToolTip(f"{prm.label}\n{prm.name}  (section 0x{prm.section:02X}, param {prm.param})")
        self.toggled.connect(lambda on: self.changed.emit(1 if on else 0))

    def set_raw(self, raw: int):
        self.blockSignals(True)
        self.setChecked(bool(raw))
        self.blockSignals(False)


class EffectType(QComboBox):
    changed = Signal(int)

    def __init__(self, prm: U.Param, parent=None):
        super().__init__(parent)
        self.prm = prm
        self.addItems([n[:-1] + " " + n[-1] for n in U.FX_TYPE])
        self.currentIndexChanged.connect(self.changed.emit)

    def set_raw(self, raw: int):
        self.blockSignals(True)
        self.setCurrentIndex(max(0, min(7, raw)))
        self.blockSignals(False)


def panel(title: str) -> tuple[QFrame, QVBoxLayout]:
    f = QFrame()
    f.setObjectName("panel")
    v = QVBoxLayout(f)
    v.setContentsMargins(14, 10, 14, 12)
    v.setSpacing(8)
    t = QLabel(title)
    t.setObjectName("panelTitle")
    v.addWidget(t)
    return f, v


def caption(text: str, obj="caption") -> QLabel:
    lab = QLabel(text)
    lab.setObjectName(obj)
    lab.setAlignment(Qt.AlignCenter)
    return lab


# ----------------------------------------------------------------------------- MIDI bridge

class Bridge(QObject):
    received = Signal(bytes)
    connection = Signal(bool, str)

    def __init__(self, port: str | None, simulate: bool):
        super().__init__()
        cls = U.SimLink if simulate else U.Link
        self.link = cls(self.received.emit, port, on_state=self._state)

    def _state(self, ok, names):
        self.connection.emit(ok, names[0] if names else "")


# ----------------------------------------------------------------------------- main window

class MainWindow(QMainWindow):
    def __init__(self, port: str | None = None, simulate: bool = False):
        super().__init__()
        self.setWindowTitle("UAC-2 Mixer")
        self.state: dict[tuple, int] = {}
        self.controls: dict[tuple, QWidget] = {}
        self.pending: dict[tuple, int] = {}
        self.last_user_edit: dict[tuple, float] = {}
        self.clip_until = [0.0, 0.0]
        self.store_armed = False
        self.firmware = ""
        self.memory_path = Path(QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)) / "memory.json"
        self.memories = self._load_memories()

        self.bridge = Bridge(port, simulate)
        self.bridge.received.connect(self.on_sysex)
        self.bridge.connection.connect(self.on_connection)

        self._build()

        self.send_timer = QTimer(self, interval=20, timeout=self._flush)
        self.send_timer.start()
        self.poll_timer = QTimer(self, interval=1500, timeout=self._poll)
        self.poll_timer.start()
        self.anim = QTimer(self, interval=33, timeout=self._animate)
        self.anim.start()
        self._t_last = time.monotonic()
        self.dump_deadline = None
        QTimer.singleShot(50, self._poll)

    # -------------------------------------------------------------- layout
    def _bind(self, widget, prm: U.Param):
        self.controls[prm.key] = widget
        widget.changed.connect(lambda raw, k=prm.key: self.user_changed(k, raw))
        return widget

    def _build(self):
        P = U.BY_NAME
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(12)

        # header
        head = QHBoxLayout()
        self.conn_led = Led(GREEN, 12)
        self.status = QLabel("Looking for ZOOM UAC-2…")
        self.status.setObjectName("small")
        head.addWidget(self.conn_led)
        head.addWidget(self.status, 1)
        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.setToolTip("Read the full mixer state from the device")
        self.refresh_btn.clicked.connect(self.request_dump)
        head.addWidget(self.refresh_btn)
        head.addSpacing(18)
        head.addWidget(caption("MEMORY"))
        self.mem_btns = []
        for i in range(3):
            b = QPushButton(str(i + 1))
            b.setCheckable(True)
            b.setFixedWidth(38)
            b.setToolTip("Recall memory %d (Store, then click, to save)" % (i + 1))
            b.clicked.connect(lambda _=False, n=i + 1: self.memory_clicked(n))
            self.mem_btns.append(b)
            head.addWidget(b)
        self.store_btn = QPushButton("Store")
        self.store_btn.setCheckable(True)
        self.store_btn.toggled.connect(self._arm_store)
        head.addWidget(self.store_btn)
        head.addSpacing(18)
        reset = QPushButton("Factory reset…")
        reset.setObjectName("danger")
        reset.clicked.connect(self.factory_reset)
        head.addWidget(reset)
        outer.addLayout(head)

        grid = QGridLayout()
        grid.setSpacing(12)
        outer.addLayout(grid, 1)

        # INPUT PREAMP
        f, v = panel("INPUT PREAMP")
        cols = QHBoxLayout()
        cols.setSpacing(18)
        self.clip_leds, self.gain_labels, self.in_meters = [], [], []
        for ch in (0, 1):
            n = ch + 1
            c = QVBoxLayout()
            c.setSpacing(6)
            top = QHBoxLayout()
            top.addWidget(caption(f"INPUT {n}"))
            top.addStretch(1)
            led = Led(RED, 10)
            self.clip_leds.append(led)
            top.addWidget(caption("CLIP", "small"))
            top.addWidget(led)
            c.addLayout(top)
            gl = QLabel("GAIN —")
            gl.setObjectName("small")
            gl.setToolTip("Reported by the device (the UAC-2 gain knobs are analog)")
            self.gain_labels.append(gl)
            c.addWidget(gl)
            row = QHBoxLayout()
            btns = QVBoxLayout()
            btns.setSpacing(5)
            btns.addWidget(self._bind(Toggle(P[f"in{n}.hiz"], "HI-Z"), P[f"in{n}.hiz"]))
            btns.addWidget(self._bind(Toggle(P[f"in{n}.locut"], "LO CUT"), P[f"in{n}.locut"]))
            btns.addWidget(self._bind(Toggle(P[f"in{n}.phase"], "PHASE Ø"), P[f"in{n}.phase"]))
            btns.addWidget(self._bind(Toggle(P[f"in{n}.phantom"], "+48V", "phantom"), P[f"in{n}.phantom"]))
            btns.addStretch(1)
            row.addLayout(btns)
            m = Meter(1)
            self.in_meters.append(m)
            row.addWidget(m)
            c.addLayout(row, 1)
            cols.addLayout(c)
        v.addLayout(cols, 1)
        grid.addWidget(f, 0, 0)

        # COMPUTER
        f, v = panel("COMPUTER")
        v.addWidget(caption("SAMPLE RATE (kHz)"))
        fs = QGridLayout()
        fs.setSpacing(4)
        self.fs_leds = {}
        for i, (hz, txt) in enumerate([(44100, "44.1"), (88200, "88.2"), (176400, "176.4"),
                                       (48000, "48"), (96000, "96"), (192000, "192")]):
            cell = QHBoxLayout()
            led = Led(GREEN, 9)
            self.fs_leds[hz] = led
            cell.addWidget(led)
            cell.addWidget(caption(txt, "small"))
            cell.addStretch(1)
            fs.addLayout(cell, i // 3, i % 3)
        v.addLayout(fs)
        lb = self._bind(Toggle(P["mix.loopback"], "LOOPBACK"), P["mix.loopback"])
        lb.setMinimumHeight(34)
        lb.setToolTip("Send the mix (inputs + computer playback) back to the computer")
        v.addWidget(lb)
        row = QHBoxLayout()
        row.addStretch(1)
        self.pc_meter = Meter(2)
        row.addWidget(self.pc_meter)
        row.addStretch(1)
        v.addLayout(row, 1)
        v.addWidget(caption("L  PLAYBACK  R", "small"))
        grid.addWidget(f, 0, 1)

        # EFFECT
        f, v = panel("EFFECT")
        row = QHBoxLayout()
        row.addWidget(self._bind(Toggle(P["fx.on"], "ON"), P["fx.on"]))
        row.addWidget(caption("TYPE"))
        row.addWidget(self._bind(EffectType(P["fx.type"]), P["fx.type"]), 1)
        v.addLayout(row)
        v.addWidget(caption("MIX LEVEL (send)"))
        row = QHBoxLayout()
        for name, cap in (("fx.send1", "INPUT 1"), ("fx.send2", "INPUT 2"), ("fx.send_pc", "COMPUTER")):
            row.addWidget(self._bind(Knob(P[name], cap), P[name]))
        v.addLayout(row)
        v.addStretch(1)
        grid.addWidget(f, 0, 2)

        # MIXER
        f, v = panel("MIXER  (direct monitor)")
        row = QHBoxLayout()
        row.setSpacing(10)
        for n in (1, 2):
            box = QVBoxLayout()
            box.addWidget(caption(f"INPUT {n}"))
            kn = QHBoxLayout()
            kn.addWidget(self._bind(Knob(P[f"mix.pan{n}"], "PAN"), P[f"mix.pan{n}"]))
            kn.addWidget(self._bind(Knob(P[f"mix.in{n}"], "LEVEL"), P[f"mix.in{n}"]))
            box.addLayout(kn)
            row.addLayout(box)
            row.addWidget(self._vline())
        box = QVBoxLayout()
        box.addWidget(caption("COMPUTER"))
        box.addWidget(self._bind(Knob(P["mix.computer"], "LEVEL"), P["mix.computer"]), 0, Qt.AlignHCenter)
        row.addLayout(box)
        v.addStretch(1)
        v.addLayout(row)
        v.addStretch(1)
        grid.addWidget(f, 1, 0, 1, 2)

        # OUTPUT
        f, v = panel("OUTPUT")
        row = QHBoxLayout()
        self.out_meter = Meter(2)
        row.addWidget(self.out_meter)
        col = QVBoxLayout()
        col.addWidget(self._bind(Knob(P["out.volume"], "DIGITAL LEVEL"), P["out.volume"]))
        mute = self._bind(Toggle(P["out.mute"], "MUTE"), P["out.mute"])
        mute.setObjectName("phantom")
        col.addWidget(mute)
        col.addStretch(1)
        note = QLabel("Phones / Output volume:\nhardware knobs")
        note.setObjectName("small")
        col.addWidget(note)
        row.addLayout(col)
        v.addLayout(row, 1)
        v.addWidget(caption("L  OUTPUT  R", "small"))
        grid.addWidget(f, 1, 2)

        grid.setRowStretch(0, 3)
        grid.setRowStretch(1, 2)
        self.meters = [*self.in_meters, self.pc_meter, self.out_meter]
        self._set_enabled(False)

    def _vline(self):
        ln = QFrame()
        ln.setFrameShape(QFrame.VLine)
        ln.setStyleSheet("color: #33373e;")
        return ln

    def _set_enabled(self, on: bool):
        for w in self.controls.values():
            w.setEnabled(on)
        for b in (*self.mem_btns, self.store_btn, self.refresh_btn):
            b.setEnabled(on)

    # -------------------------------------------------------------- connection
    def _poll(self):
        try:
            just = self.bridge.link.poll()
        except RuntimeError as e:
            self.status.setText(str(e))
            self.poll_timer.stop()
            return
        if just:
            self.bridge.link.send(U.msg_identity_request())
            QTimer.singleShot(150, self.request_dump)
        if self.dump_deadline and time.monotonic() > self.dump_deadline:
            self.dump_deadline = None
            self.status.setText(self.status.text() + "   ⚠ no reply to state request")

    def on_connection(self, ok: bool, name: str):
        self.conn_led.set_on(ok)
        self.status.setText(f"Connected: {name}" if ok else "Device not connected — waiting for ZOOM UAC-2…")
        self._set_enabled(ok)
        if not ok:
            for m in self.meters:
                m.set_levels([-127.0, -127.0])

    def request_dump(self):
        if self.bridge.link.send(U.msg_dump_request()):
            self.dump_deadline = time.monotonic() + 2.5

    # -------------------------------------------------------------- incoming
    def on_sysex(self, raw: bytes):
        m = U.parse(raw)
        k = m["kind"]
        if k == "meters":
            self._meters(m["values"])
        elif k == "param_change":
            self.apply(*m["unit"])
        elif k == "edit_buffer_dump":
            self.dump_deadline = None
            for u in m["unit_tuples"]:
                self.apply(*u)
            self._update_status()
        elif k == "identity_reply":
            self.firmware = m["version"]
            self._update_status()

    def _update_status(self):
        if self.bridge.link.names:
            fs = U.sample_rate(self.state)
            parts = [f"Connected: {self.bridge.link.names[0]}"]
            if self.firmware:
                parts.append(f"firmware {self.firmware}")
            if fs:
                parts.append(f"{fs / 1000:g} kHz")
            self.status.setText("   ·   ".join(parts))

    def apply(self, s, c, p, v):
        key = (s, c, p)
        self.state[key] = v
        if key in self.pending or time.monotonic() - self.last_user_edit.get(key, float("-inf")) < 0.4:
            return                      # don't fight the user while they are moving a control
        w = self.controls.get(key)
        if w:
            w.set_raw(v)
        if s == U.SEC_INPUT and p == 0:
            self.gain_labels[c].setText(f"GAIN {v}")
        if s == U.SEC_EXTRA:
            fs = U.sample_rate(self.state)
            for hz, led in self.fs_leds.items():
                led.set_on(fs == hz)

    def _meters(self, vals):
        dbs = [U.q86_to_db(v) for v in vals] + [-127.0] * (8 - len(vals))
        self.in_meters[0].set_levels([dbs[2]])
        self.in_meters[1].set_levels([dbs[3]])
        self.pc_meter.set_levels(dbs[4:6])
        self.out_meter.set_levels(dbs[6:8])
        now = time.monotonic()
        for ch in (0, 1):
            if len(vals) > ch and U.clip_active(vals[ch], self.state.get((U.SEC_INPUT, ch, 0))):
                self.clip_until[ch] = now + 1.0

    def _animate(self):
        now = time.monotonic()
        dt, self._t_last = now - self._t_last, now
        for m in self.meters:
            m.tick(dt)
        for ch in (0, 1):
            self.clip_leds[ch].set_on(now < self.clip_until[ch])

    # -------------------------------------------------------------- outgoing
    def user_changed(self, key, raw):
        self.state[key] = raw
        self.pending[key] = raw
        self.last_user_edit[key] = time.monotonic()
        for b in self.mem_btns:
            b.setChecked(False)

    def _flush(self):
        if not self.pending:
            return
        items, self.pending = self.pending, {}
        for key, raw in items.items():
            if key[0] in U.FORBIDDEN_SECTIONS:
                continue
            if not self.bridge.link.send(U.msg_param(*key, raw)):
                self.status.setText("Not connected — change not sent")
                break

    # -------------------------------------------------------------- memory & reset
    def _load_memories(self) -> dict:
        try:
            return json.loads(self.memory_path.read_text())
        except Exception:
            return {}

    def _arm_store(self, on):
        self.store_armed = on
        for b in self.mem_btns:
            b.setStyleSheet(f"border: 1px solid {AMBER};" if on else "")

    def memory_clicked(self, n: int):
        slot = str(n)
        if self.store_armed:
            self.memories[slot] = {p.name: self.state[p.key] for p in U.SETTABLE if p.key in self.state}
            try:
                self.memory_path.parent.mkdir(parents=True, exist_ok=True)
                self.memory_path.write_text(json.dumps(self.memories, indent=1))
                self.status.setText(f"Stored memory {n}")
            except OSError as e:
                QMessageBox.warning(self, "Memory", f"Could not save memory file:\n{e}")
            self.store_btn.setChecked(False)
        else:
            mem = self.memories.get(slot)
            if not mem:
                self.status.setText(f"Memory {n} is empty — press Store, then {n}, to save")
            else:
                for name, raw in mem.items():
                    p = U.BY_NAME.get(name)
                    if p and p.writable:
                        self.state[p.key] = raw
                        if p.key in self.controls:
                            self.controls[p.key].set_raw(raw)
                        self.pending[p.key] = raw
                self.status.setText(f"Recalled memory {n}")
        for i, b in enumerate(self.mem_btns):
            b.setChecked(str(i + 1) == slot and slot in self.memories)

    def factory_reset(self):
        r = QMessageBox.warning(
            self, "Factory reset",
            "Reset the UAC-2's internal mixer to factory settings?\n\n"
            "This sends the same command as MixEfx's FACTORY RESET. "
            "Mixer levels, effect, loopback and input switches return to defaults. "
            "Memories stored on this computer are kept.",
            QMessageBox.Reset | QMessageBox.Cancel, QMessageBox.Cancel)
        if r == QMessageBox.Reset:
            self.bridge.link.send(U.msg_factory_reset(), allow_factory_reset=True)
            QTimer.singleShot(800, self.request_dump)

    def closeEvent(self, e):
        self._flush()
        self.bridge.link.close()
        super().closeEvent(e)


def make_app(argv) -> QApplication:
    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName("UAC-2 Mixer")
    app.setOrganizationName("uac2-mixer")
    app.setStyle("Fusion")
    pal = app.palette()
    for role, col in ((QPalette.Window, BG), (QPalette.Base, INSET), (QPalette.Button, "#2d3036"),
                      (QPalette.Text, TEXT), (QPalette.WindowText, TEXT), (QPalette.ButtonText, TEXT),
                      (QPalette.Highlight, AMBER)):
        pal.setColor(role, QColor(col))
    app.setPalette(pal)
    app.setStyleSheet(STYLE)
    return app


def main():
    ap = argparse.ArgumentParser(description="ZOOM UAC-2 mixer (MixEfx replacement)")
    ap.add_argument("--port", help="substring of the MIDI port name (default: *UAC-2*Reserved*)")
    ap.add_argument("--simulate", action="store_true", help="run against a simulated UAC-2")
    a = ap.parse_args()
    app = make_app(sys.argv)
    w = MainWindow(a.port, a.simulate)
    w.resize(1060, 640)
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
