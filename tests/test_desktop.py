"""Desktop app test against the simulator (offscreen). Optional: needs PySide6.
Run:  python3 tests/test_desktop.py [screenshot.png]"""
import os, sys, time
from pathlib import Path
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'lib' / 'python')); sys.path.insert(0, str(ROOT / 'apps' / 'desktop'))
try:
    import PySide6  # noqa
except ImportError:
    print('skipped: PySide6 not installed'); sys.exit(0)
import uac2 as U
import uac2_mixer as G
from PySide6.QtCore import QStandardPaths, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox
QStandardPaths.setTestModeEnabled(True)
app = G.make_app(sys.argv)
w = G.MainWindow(simulate=True); w.resize(1060, 640); w.show()
def pump(sec):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        app.processEvents(); time.sleep(0.005)
pump(1.0)
link = w.bridge.link
assert link.connected and w.firmware == '1.10', (link.connected, w.firmware)
assert U.sample_rate(w.state) == 48000 and w.fs_leds[48000].on
# user turns knobs / buttons
P = U.BY_NAME
w.controls[P['in1.phantom'].key].click()
w.controls[P['mix.loopback'].key].click()
k = w.controls[P['mix.in1'].key]; k.dial.setValue(k.steps.index(-6.0))
w.controls[P['fx.type'].key].setCurrentIndex(3)
e = w.controls[P['mix.pan2'].key].edit; e.setText('L20'); e.returnPressed.emit()
t = w.controls[P['fx.send_pc'].key].edit; t.setText('-12'); t.returnPressed.emit()
pump(0.4)
st = link.state
assert st[(0x10,0,5)] == 1 and st[(0x20,0,3)] == 1, 'toggles'
assert U.q86_to_db(st[(0x20,0,5)]) == -6.0, U.q86_to_db(st[(0x20,0,5)])
assert st[(0x30,0,4)] == 3 and st[(0x20,0,1)] == 30 and U.q86_to_db(st[(0x30,0,2)]) == -12.0
# device-side change arrives -> UI updates
link.on_message(U.msg_param(0x40,0,2,1)); pump(0.2)
assert w.controls[P['out.mute'].key].isChecked()
# memory store / recall
w.store_btn.setChecked(True); w.memory_clicked(2)
assert w.memories['2']['mix.loopback'] == 1 and w.memory_path.exists()
w.controls[P['mix.loopback'].key].click(); pump(0.2); assert st[(0x20,0,3)] == 0
w.memory_clicked(2); pump(0.3)
assert st[(0x20,0,3)] == 1 and w.controls[P['mix.loopback'].key].isChecked() and w.mem_btns[1].isChecked()
# factory reset (auto-confirm)
QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.Reset)
n_before = len(link.sent); w.factory_reset(); pump(1.2)
assert any(U.is_factory_reset(m) for m in link.sent[n_before:])
assert not w.controls[P['in1.phantom'].key].isChecked(), 'UI refreshed after reset'
# no factory-reset bytes ever sent apart from the explicit one
assert sum(U.is_factory_reset(m) for m in link.sent) == 1
# set some state for a nice screenshot and capture
for name, val in (('in1.phantom','on'),('mix.loopback','on'),('mix.in1','-3'),('mix.in2','-8'),('mix.pan1','35'),('mix.pan2','65'),('fx.send1','-14'),('fx.send2','-20'),('fx.type','HALL1'),('out.volume','-2')):
    p = P[name]; link.on_message(U.msg_param(*p.key, p.encode(val)))
pump(1.5)
if len(sys.argv) > 1: w.grab().save(sys.argv[1])
print('desktop app test passed; messages sent:', len(link.sent))
link.close()
