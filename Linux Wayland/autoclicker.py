#!/usr/bin/env python3
"""
AutoClicker + Macros para Nobara / Fedora KDE (Wayland y X11)

Pestaña AutoClicker
- Clic izquierdo, clic derecho o una tecla a elección
- Tecla interruptor global configurable (por defecto F6)
- Intervalo ajustable, repeticiones, selector de dispositivos

Pestaña Macros
- Perfiles de macro: grabar teclas, clics, movimientos y rueda del ratón
- Tecla interruptor de macros configurable (por defecto F7)
- Si usas el autoclicker mientras grabas, su configuración queda en la macro
- Selector de dispositivos propio (teclado y ratón)
- Usa evdev/uinput, por eso funciona en Wayland
"""
import os
import sys
import glob
import json
import math
import time
import uuid
import shlex
import shutil
import struct
import subprocess
import tempfile
import threading
import selectors
from pathlib import Path

from evdev import UInput, InputDevice, AbsInfo, ecodes as e
from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPalette, QPen, QPolygonF
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFormLayout, QFrame, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
    QListWidget, QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QRadioButton, QScrollArea, QScrollBar, QSizePolicy, QSpinBox,
    QStackedWidget, QTabWidget, QTableWidget, QTableWidgetItem,
    QTableWidgetSelectionRange, QToolButton, QVBoxLayout, QWidget,
)

DEFAULT_HOTKEY = e.KEY_F6
DEFAULT_MACRO_HOTKEY = e.KEY_F7
VIRTUAL_PREFIX = "AutoClicker"
CONFIG_DIR = Path.home() / ".config" / "autoclicker"
CONFIG_FILE = CONFIG_DIR / "config.json"
MACROS_DIR = CONFIG_DIR / "macros"

REL_WHEEL_HI_RES = getattr(e, "REL_WHEEL_HI_RES", 0x0B)
REL_HWHEEL_HI_RES = getattr(e, "REL_HWHEEL_HI_RES", 0x0C)
MOUSE_BUTTONS = [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE, e.BTN_SIDE,
                 e.BTN_EXTRA, e.BTN_FORWARD, e.BTN_BACK, e.BTN_TASK]
MOUSE_REL = [e.REL_X, e.REL_Y, e.REL_WHEEL, e.REL_HWHEEL,
             REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES]
# nunca emitimos teclas de apagado/suspensión
BLOCKED_KEYS = {116, 142, 143, 205}
MACRO_KEYS = [c for c in range(1, 0x100) if c not in BLOCKED_KEYS]
RECORDABLE = set(MACRO_KEYS) | set(MOUSE_BUTTONS)


# ---------------------------------------------------------------- utilidades
def key_name(code):
    name = e.KEY.get(code, f"KEY_{code}")
    if isinstance(name, (list, tuple)):
        name = name[0]
    return name.replace("KEY_", "")


def load_config():
    try:
        return json.loads(CONFIG_FILE.read_text())
    except Exception:
        return {}


def save_config(cfg):
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(cfg))
    except OSError:
        pass


def valid_key(value, default):
    return value if isinstance(value, int) and 1 <= value < 0x100 else default


def input_group_missing():
    """True si existe el grupo 'input' pero la sesión actual no lo tiene activo."""
    try:
        import grp
        gid = grp.getgrnam("input").gr_gid
    except (KeyError, ImportError):
        return False
    return gid not in os.getgroups() and gid != os.getgid()


def ensure_input_group():
    """Si el usuario está en 'input' pero la sesión no lo tiene activo, relanza con `sg`."""
    if os.environ.get("AUTOCLICKER_SG") or not input_group_missing():
        return
    try:
        import grp
        import pwd
        user = pwd.getpwuid(os.getuid()).pw_name
        if user not in grp.getgrnam("input").gr_mem:
            return
    except (KeyError, ImportError):
        return
    sg = shutil.which("sg")
    if not sg:
        return
    env = dict(os.environ, AUTOCLICKER_SG="1")
    cmd = shlex.join([sys.executable, os.path.abspath(__file__), *sys.argv[1:]])
    try:
        os.execve(sg, [sg, "input", "-c", cmd], env)
    except OSError:
        pass


def all_event_paths():
    """Todos los /dev/input/event*, incluso los que no podemos abrir."""
    return sorted(glob.glob("/dev/input/event*"))


def _sys_bit(base, cap, code):
    try:
        words = (base / "capabilities" / cap).read_text().split()
        bits = struct.calcsize("L") * 8
        return bool((int(words[-1 - code // bits], 16) >> (code % bits)) & 1)
    except (OSError, ValueError, IndexError):
        return False


def sys_info(path):
    """(nombre, ¿parece teclado o ratón?) leído de /sys, sin necesitar permisos."""
    base = Path("/sys/class/input") / Path(path).name / "device"
    try:
        name = (base / "name").read_text().strip()
    except OSError:
        name = "desconocido"
    letters = _sys_bit(base, "key", e.KEY_A)
    mouse = _sys_bit(base, "key", e.BTN_LEFT) and _sys_bit(base, "rel", e.REL_X)
    return name, letters or mouse


# ---------------------------------------------------------------- teclas del autoclicker
KEYS = {}
for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    KEYS[ch] = getattr(e, f"KEY_{ch}")
for d in "0123456789":
    KEYS[d] = getattr(e, f"KEY_{d}")
KEYS.update({
    "Espacio": e.KEY_SPACE, "Enter": e.KEY_ENTER, "Tab": e.KEY_TAB,
    "Shift": e.KEY_LEFTSHIFT, "Ctrl": e.KEY_LEFTCTRL, "Alt": e.KEY_LEFTALT,
    "Flecha arriba": e.KEY_UP, "Flecha abajo": e.KEY_DOWN,
    "Flecha izquierda": e.KEY_LEFT, "Flecha derecha": e.KEY_RIGHT,
})
for n in range(1, 13):
    KEYS[f"F{n}"] = getattr(e, f"KEY_F{n}")


# ---------------------------------------------------------------- salida (uinput)
class Output:
    """Ratón y teclado virtuales. Todo lo que se emite pasa por un candado."""

    def __init__(self):
        self.lock = threading.Lock()
        self.abs = None
        self.mouse = UInput(
            {e.EV_KEY: MOUSE_BUTTONS, e.EV_REL: MOUSE_REL},
            name=f"{VIRTUAL_PREFIX} Mouse",
        )
        self.keyboard = UInput(
            {e.EV_KEY: MACRO_KEYS},
            name=f"{VIRTUAL_PREFIX} Keyboard",
        )

    def emit_frame(self, events):
        """Emite varios eventos juntos (un 'frame' con un único SYN_REPORT)."""
        with self.lock:
            touched = []
            for etype, code, value in events:
                dev = self.mouse if (etype == e.EV_REL or code >= 0x100) else self.keyboard
                dev.write(etype, code, value)
                if dev not in touched:
                    touched.append(dev)
            for dev in touched:
                dev.syn()

    def ensure_abs(self):
        """Ratón absoluto virtual (se crea al usarlo por primera vez)."""
        if self.abs is None:
            caps = {e.EV_KEY: [e.BTN_LEFT],
                    e.EV_ABS: [(e.ABS_X, AbsInfo(0, 0, ABS_MAX, 0, 0, 0)),
                               (e.ABS_Y, AbsInfo(0, 0, ABS_MAX, 0, 0, 0))]}
            try:
                self.abs = UInput(caps, name=f"{VIRTUAL_PREFIX} Abs", input_props=[e.INPUT_PROP_POINTER])
            except TypeError:
                self.abs = UInput(caps, name=f"{VIRTUAL_PREFIX} Abs")
            time.sleep(0.5)   # el escritorio tarda un poco en reconocer el dispositivo nuevo
        return self.abs

    def abs_move(self, ax, ay):
        with self.lock:
            dev = self.ensure_abs()
            dev.write(e.EV_ABS, e.ABS_X, ax)
            dev.write(e.EV_ABS, e.ABS_Y, ay)
            dev.syn()

    def click(self, button):
        self.emit_frame([(e.EV_KEY, button, 1)])
        self.emit_frame([(e.EV_KEY, button, 0)])

    def press(self, code):
        self.emit_frame([(e.EV_KEY, code, 1)])
        self.emit_frame([(e.EV_KEY, code, 0)])

    def move_to_corner(self):
        """Lleva el cursor a la esquina superior izquierda (movimiento relativo grande)."""
        for _ in range(12):
            self.emit_frame([(e.EV_REL, e.REL_X, -1500), (e.EV_REL, e.REL_Y, -1500)])
            time.sleep(0.004)
        time.sleep(0.05)

    def close(self):
        self.mouse.close()
        self.keyboard.close()
        if self.abs is not None:
            self.abs.close()


# ---------------------------------------------------------------- autoclicker (hilo)
class ClickWorker(threading.Thread):
    def __init__(self, out, action, key_code, interval, repeats, delay, on_done):
        super().__init__(daemon=True)
        self.out, self.action, self.key_code = out, action, key_code
        self.interval, self.repeats, self.delay = interval, repeats, delay
        self.on_done = on_done
        self.stop_event = threading.Event()

    def stop(self):
        self.stop_event.set()

    def _fire(self):
        if self.action == "left":
            self.out.click(e.BTN_LEFT)
        elif self.action == "right":
            self.out.click(e.BTN_RIGHT)
        else:
            self.out.press(self.key_code)

    def run(self):
        try:
            if self.delay and self.stop_event.wait(self.delay):
                return
            count = 0
            next_t = time.perf_counter()
            while not self.stop_event.is_set():
                self._fire()
                count += 1
                if self.repeats and count >= self.repeats:
                    break
                next_t += self.interval
                wait = next_t - time.perf_counter()
                if wait > 0:
                    if self.stop_event.wait(wait):
                        break
                else:  # no llegamos a tiempo: resincronizar
                    next_t = time.perf_counter()
        finally:
            self.on_done(self)


# ---------------------------------------------------------------- perfiles de macro
def describe_ac(cfg):
    action = cfg.get("action", "left")
    if action == "left":
        what = "clic izquierdo"
    elif action == "right":
        what = "clic derecho"
    else:
        what = f"tecla {key_name(cfg.get('key', 0))}"
    secs = float(cfg.get("interval", 0.1))
    every = f"{secs * 1000:.0f} ms" if secs < 1 else f"{secs:.2f} s"
    reps = int(cfg.get("repeats", 0))
    return f"{what} cada {every}" + (f" (×{reps})" if reps else "")


class Macro:
    """
    timeline: lista de [t, tipo, datos]
      "i"  -> frame de entrada: datos = [[type, code, value], ...]
      "as" -> arranca el autoclicker: datos = configuración
      "ax" -> detiene el autoclicker
    """

    def __init__(self, mid, name):
        self.id, self.name = mid, name
        self.timeline = []
        self.duration = 0.0
        self.opts = {"loop": True, "repeats": 1, "speed": 1.0, "pause_ms": 0, "anchor": True}

    @property
    def path(self):
        return MACROS_DIR / f"{self.id}.json"

    def save(self):
        try:
            MACROS_DIR.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "version": 1, "name": self.name, "opts": self.opts,
                "duration": self.duration, "timeline": self.timeline,
            }, separators=(",", ":")), encoding="utf-8")
            tmp.replace(self.path)
            return True
        except OSError:
            return False

    def delete(self):
        try:
            self.path.unlink()
        except OSError:
            pass

    def summary(self):
        if not self.timeline:
            return "Sin grabación. Pulsa «Grabar»."
        keys = clicks = moves = 0
        segments = []
        for _, kind, payload in self.timeline:
            if kind == "i":
                moved = False
                for etype, code, value in payload:
                    if etype == e.EV_KEY and value == 1:
                        if code >= 0x100:
                            clicks += 1
                        else:
                            keys += 1
                    elif etype == e.EV_REL and code in (e.REL_X, e.REL_Y):
                        moved = True
                moves += moved
            elif kind == "as":
                segments.append(payload)
        lines = [
            f"Duración: {self.duration:.2f} s · {keys} pulsaciones de tecla · "
            f"{clicks} clics · {moves} movimientos de ratón",
        ]
        if segments:
            lines.append("Autoclicker en la macro: " + "; ".join(describe_ac(c) for c in segments))
        return "\n".join(lines)


def load_macros():
    macros = []
    try:
        files = sorted(MACROS_DIR.glob("*.json"))
    except OSError:
        files = []
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            m = Macro(f.stem, str(data.get("name", f.stem)))
            m.timeline = [list(item) for item in data.get("timeline", [])]
            m.duration = float(data.get("duration", 0.0))
            saved = data.get("opts", {})
            m.opts.update(saved)
            if "loop" not in saved:  # perfiles antiguos: 0 repeticiones = bucle
                m.opts["loop"] = int(saved.get("repeats", 1)) == 0
            if int(m.opts.get("repeats", 1)) < 1:
                m.opts["repeats"] = 1
            macros.append(m)
        except Exception:
            continue
    macros.sort(key=lambda m: m.name.lower())
    return macros


class MacroRecorder:
    """Acumula frames de entrada y eventos del autoclicker durante una grabación."""

    def __init__(self, ignore_codes):
        self.ignore = set(ignore_codes)
        self.start = None
        self.items = []
        self.buffers = {}      # path -> [timestamp, [eventos]]
        self.lock = threading.Lock()
        self.closed = False
        self.ac_active = False

    def begin(self):
        # los timestamps del kernel van en CLOCK_REALTIME, igual que time.time()
        self.start = time.time()

    # ---- desde el hilo del escucha
    def feed(self, path, ev):
        if self.start is None or self.closed:
            return
        if ev.type == e.EV_SYN:
            if ev.code == e.SYN_REPORT:
                buf = self.buffers.pop(path, None)
                if buf and buf[1]:
                    self._add_frame(buf[0], buf[1])
            elif ev.code == e.SYN_DROPPED:
                self.buffers.pop(path, None)
            return
        if ev.type == e.EV_KEY:
            if ev.value == 2 or ev.code in self.ignore or ev.code not in RECORDABLE:
                return
        elif ev.type == e.EV_REL:
            if ev.code not in MOUSE_REL:
                return
        else:
            return
        buf = self.buffers.get(path)
        if buf is None:
            buf = self.buffers[path] = [ev.timestamp(), []]
        buf[1].append([ev.type, ev.code, ev.value])

    def _add_frame(self, ts, events):
        now = time.time()
        if abs(ts - now) > 5:       # reloj del dispositivo distinto: usar la hora de llegada
            ts = now
        t = ts - self.start
        if t < 0:
            return
        with self.lock:
            if not self.closed:
                self.items.append([round(t, 6), "i", events])

    # ---- desde la interfaz
    def add_ac(self, kind, cfg=None):
        if self.start is None:
            return
        with self.lock:
            if self.closed:
                return
            if kind == "as":
                self.ac_active = True
            elif kind == "ax":
                if not self.ac_active:
                    return
                self.ac_active = False
            t = max(0.0, time.time() - self.start)
            self.items.append([round(t, 6), kind, dict(cfg) if cfg else None])

    def finish(self):
        """Cierra la grabación. Devuelve (timeline, duración) sin tiempos muertos al inicio ni al final."""
        with self.lock:
            self.closed = True
            items = list(self.items)
            if self.ac_active and self.start is not None:
                items.append([round(time.time() - self.start, 6), "ax", None])
                self.ac_active = False
        if not items:
            return [], 0.0
        items.sort(key=lambda it: it[0])
        t0 = items[0][0]
        for it in items:
            it[0] = round(it[0] - t0, 6)
        duration = items[-1][0]
        down = set()
        for _, kind, payload in items:
            if kind == "i":
                for etype, code, value in payload:
                    if etype == e.EV_KEY:
                        if value:
                            down.add(code)
                        else:
                            down.discard(code)
        if down:  # soltar lo que quedó pulsado al terminar
            items.append([duration, "i", [[e.EV_KEY, c, 0] for c in sorted(down)]])
        return items, duration


class MacroPlayer(threading.Thread):
    def __init__(self, out, macro, delay, on_done):
        super().__init__(daemon=True)
        self.out = out
        self.timeline = macro.timeline
        o = macro.opts
        # 0 = bucle infinito (hasta detener con la tecla de macros)
        self.repeats = 0 if o.get("loop", False) else max(1, int(o.get("repeats", 1)))
        self.speed = max(0.05, float(o.get("speed", 1.0)))
        self.pause = max(0, int(o.get("pause_ms", 0))) / 1000.0
        self.anchor = bool(o.get("anchor", True))
        self.delay = delay
        self.on_done = on_done
        self.stop_event = threading.Event()
        self.ac = None

    def stop(self):
        self.stop_event.set()

    def _ac_start(self, cfg):
        self._ac_stop()
        self.ac = ClickWorker(
            self.out, cfg.get("action", "left"), cfg.get("key", 0),
            float(cfg.get("interval", 0.1)), int(cfg.get("repeats", 0)),
            float(cfg.get("delay", 0.0)), lambda w: None,
        )
        self.ac.start()

    def _ac_stop(self):
        if self.ac is not None:
            self.ac.stop()
            self.ac = None

    def run(self):
        held = set()
        try:
            if not self.timeline:
                return
            if self.delay and self.stop_event.wait(self.delay):
                return
            loops = 0
            while not self.stop_event.is_set():
                if self.anchor:
                    self.out.move_to_corner()
                start = time.perf_counter()
                for t, kind, payload in self.timeline:
                    wait = start + t / self.speed - time.perf_counter()
                    if wait > 0.0005 and self.stop_event.wait(wait):
                        break
                    if self.stop_event.is_set():
                        break
                    if kind == "i":
                        self.out.emit_frame(payload)
                        for etype, code, value in payload:
                            if etype == e.EV_KEY:
                                if value:
                                    held.add(code)
                                else:
                                    held.discard(code)
                    elif kind == "as":
                        self._ac_start(payload)
                    elif kind == "ax":
                        self._ac_stop()
                self._ac_stop()
                if self.stop_event.is_set():
                    break
                loops += 1
                if self.repeats and loops >= self.repeats:
                    break
                if self.pause and self.stop_event.wait(self.pause):
                    break
        finally:
            self._ac_stop()
            if held:
                self.out.emit_frame([(e.EV_KEY, c, 0) for c in sorted(held)])
            self.on_done(self)


# ---------------------------------------------------------------- escucha global
class Bridge(QObject):
    toggle = pyqtSignal()
    macro_toggle = pyqtSignal()
    picked = pyqtSignal(str, int)        # gotero: botón, contador de movimiento
    captured = pyqtSignal(str, int)      # destino ("ac"/"macro"), código
    detected = pyqtSignal(str, str)      # destino, grupo vendor:product
    finished = pyqtSignal(object)
    macro_finished = pyqtSignal(object)
    problem = pyqtSignal(str)
    info = pyqtSignal(str, str, int)     # texto autoclicker, texto macros, teclados sin permiso


class HotkeyListener(threading.Thread):
    """
    Lee los dispositivos de /dev/input. Se encarga de:
    - la tecla interruptor del autoclicker y la de las macros
    - capturar una tecla nueva para cualquiera de las dos
    - detectar a qué dispositivo pertenece una tecla o un clic
    - alimentar al grabador de macros mientras graba
    """

    def __init__(self, bridge, hotkey, macro_hotkey, selected, macro_selected):
        super().__init__(daemon=True)
        self.bridge = bridge
        self.hotkey, self.macro_hotkey = hotkey, macro_hotkey
        self.selected = selected              # None = automático
        self.macro_selected = macro_selected  # None = automático
        self.capture_target = None            # "ac" | "macro"
        self.detecting = None                 # "key" | "mouse"
        self.detect_target = None
        self.recorder = None
        self.picking = False                  # gotero: esperando un clic
        self.track_motion = False
        self.motion = 0                       # eventos de movimiento del ratón
        self.stop_event = threading.Event()
        self.sel = selectors.DefaultSelector()
        self.known = {}    # path -> InputDevice
        self.meta = {}     # path -> dict
        self.denied = {}   # path -> (nombre, relevante)
        self.ignored = set()
        self.last_report = None

    def stop(self):
        self.stop_event.set()

    # ---- estado
    def _ac_enabled(self, dev):
        if self.selected is None:
            return self.meta.get(dev.path, {}).get("letters", False)
        return dev.name in self.selected

    def _macro_enabled(self, dev):
        if self.macro_selected is None:
            m = self.meta.get(dev.path, {})
            return m.get("letters", False) or m.get("mouse", False)
        return dev.name in self.macro_selected

    def macro_keyboard_ready(self):
        """¿Hay algún teclado activo para macros? (hace falta para poder detenerlas)"""
        return any(
            self._macro_enabled(d) and self.meta.get(p, {}).get("letters", False)
            for p, d in list(self.known.items())
        )

    def snapshot(self, target):
        enabled = self._ac_enabled if target == "ac" else self._macro_enabled
        items = []
        for path, dev in list(self.known.items()):
            m = self.meta.get(path, {})
            items.append({"name": dev.name, "path": path, "readable": True,
                          "enabled": enabled(dev), "kind": m.get("kind", "other"),
                          "group": m.get("group", "")})
        for path, (name, _) in list(self.denied.items()):
            items.append({"name": name, "path": path, "readable": False,
                          "enabled": False, "kind": "other", "group": ""})
        return sorted(items, key=lambda i: (i["name"], i["path"]))

    def report(self, force=False):
        devs = list(self.known.values())
        ac = sorted({d.name for d in devs if self._ac_enabled(d)})
        mc = sorted({d.name for d in devs if self._macro_enabled(d)})
        denied = sum(1 for _, relevant in list(self.denied.values()) if relevant)
        ac_msg = ("Escuchando: " + ", ".join(ac)) if ac else "Ningún teclado activo."
        mc_msg = ("Dispositivos: " + ", ".join(mc)) if mc else "Ningún dispositivo activo."
        if denied:
            ac_msg += f" · {denied} dispositivo(s) sin permiso"
            mc_msg += f" · {denied} dispositivo(s) sin permiso"
        key = (ac_msg, mc_msg, denied)
        if force or key != self.last_report:
            self.last_report = key
            self.bridge.info.emit(ac_msg, mc_msg, denied)

    # ---- dispositivos
    def _scan(self):
        denied = {}
        for path in all_event_paths():
            if path in self.known or path in self.ignored:
                continue
            try:
                dev = InputDevice(path)
            except PermissionError:
                name, relevant = sys_info(path)
                if not name.startswith(VIRTUAL_PREFIX):
                    denied[path] = (name, relevant)
                continue
            except OSError:
                continue
            try:
                caps = dev.capabilities()
            except OSError:
                dev.close()
                continue
            keys = caps.get(e.EV_KEY, [])
            rels = caps.get(e.EV_REL, [])
            letters = e.KEY_A in keys
            mouse = e.BTN_LEFT in keys and e.REL_X in rels
            keyboard_like = any(c < 0x100 for c in keys)
            if dev.name.startswith(VIRTUAL_PREFIX) or not (keyboard_like or mouse):
                self.ignored.add(path)
                dev.close()
                continue
            self.known[path] = dev
            self.meta[path] = {
                "letters": letters, "mouse": mouse, "keyboard_like": keyboard_like,
                "kind": "mouse" if mouse else ("keyboard" if letters else "other"),
                "group": f"{dev.info.vendor:04x}:{dev.info.product:04x}",
            }
            self.sel.register(dev, selectors.EVENT_READ)
            print(f"[AutoClicker] Dispositivo: {dev.name} ({path})", file=sys.stderr)
        self.denied = {p: v for p, v in denied.items() if v[1]}
        self.report()

    def _drop(self, dev):
        try:
            self.sel.unregister(dev)
        except Exception:
            pass
        self.known.pop(dev.path, None)
        self.meta.pop(dev.path, None)
        dev.close()
        self.report()

    # ---- bucle
    def run(self):
        try:
            self._loop()
        except Exception as exc:  # no morir en silencio
            self.bridge.problem.emit(f"Error en el escucha de teclado: {exc}")

    def _loop(self):
        last_scan = 0.0
        while not self.stop_event.is_set():
            now = time.time()
            if now - last_scan > 3:
                last_scan = now
                self._scan()
            if not self.known:
                self.stop_event.wait(1)
                continue
            for key, _ in self.sel.select(timeout=0.5):
                dev = key.fileobj
                try:
                    self._handle(dev)
                except OSError:
                    self._drop(dev)

    def _handle(self, dev):
        path = dev.path
        meta = self.meta.get(path, {})
        # un ratón sin teclas solo nos interesa al grabar o al detectarlo
        if (not meta.get("keyboard_like") and self.recorder is None
                and self.detecting != "mouse" and not self.picking and not self.track_motion):
            for _ in dev.read():
                pass
            return
        ac_on = self._ac_enabled(dev)
        macro_on = self._macro_enabled(dev)
        rec = self.recorder
        for ev in dev.read():
            if rec is not None and macro_on:
                try:
                    rec.feed(path, ev)
                except Exception:
                    pass
            if (self.track_motion and macro_on and ev.type == e.EV_REL and ev.value != 0
                    and ev.code in (e.REL_X, e.REL_Y)):
                self.motion += 1
            if ev.type != e.EV_KEY or ev.value != 1:
                continue
            code = ev.code
            if self.picking and macro_on and code in (e.BTN_LEFT, e.BTN_RIGHT):
                self.picking = False
                self.bridge.picked.emit("right" if code == e.BTN_RIGHT else "left", self.motion)
                continue
            mode = self.detecting
            if mode and ((mode == "key" and code < 0x100)
                         or (mode == "mouse" and code in MOUSE_BUTTONS)):
                self.detecting = None
                self.bridge.detected.emit(self.detect_target or "", meta.get("group", ""))
                continue
            if code >= 0x100:
                continue
            if self.picking and macro_on and code == self.macro_hotkey:
                self.picking = False
                self.bridge.picked.emit("left", self.motion)
                continue
            target = self.capture_target
            if target:
                if ((target == "ac" and ac_on) or (target == "macro" and macro_on)
                        or (target == "step" and macro_on)):
                    self.capture_target = None
                    self.bridge.captured.emit(target, code)
                continue
            if code == self.hotkey and ac_on:
                self.bridge.toggle.emit()
            if code == self.macro_hotkey and macro_on:
                self.bridge.macro_toggle.emit()


# ---------------------------------------------------------------- interfaz
KIND_LABEL = {"keyboard": "teclado", "mouse": "ratón", "other": "otro"}


class DevicesDialog(QDialog):
    def __init__(self, parent, listener, bridge, target):
        super().__init__(parent)
        self.listener, self.bridge, self.target = listener, bridge, target
        self.setWindowTitle("Dispositivos para macros" if target == "macro"
                            else "Dispositivos de teclado")
        self.setMinimumWidth(500)

        lay = QVBoxLayout(self)
        if target == "macro":
            text = ("Marca los dispositivos desde los que se graba y se escucha la tecla "
                    "de macros (teclado y ratón).\nSi no sabes cuáles son, usa los botones «Detectar».")
        else:
            text = ("Marca los dispositivos que quieres usar para la tecla interruptor.\n"
                    "Si no sabes cuál es tu teclado, usa «Detectar».")
        lay.addWidget(QLabel(text))

        self.list = QListWidget()
        lay.addWidget(self.list)

        row = QHBoxLayout()
        self.btn_key = QPushButton("Detectar teclado" if target == "macro" else "Detectar mi teclado")
        self.btn_key.clicked.connect(lambda: self._start_detect("key"))
        row.addWidget(self.btn_key)
        self.btn_mouse = None
        if target == "macro":
            self.btn_mouse = QPushButton("Detectar ratón")
            self.btn_mouse.clicked.connect(lambda: self._start_detect("mouse"))
            row.addWidget(self.btn_mouse)
        lay.addLayout(row)

        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setStyleSheet("color: gray;")
        lay.addWidget(self.note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

        self.mode = None
        self.bridge.detected.connect(self._on_detected)
        self._populate()

    def _populate(self):
        self.list.clear()
        unreadable = 0
        for it in self.listener.snapshot(self.target):
            if it["readable"]:
                item = QListWidgetItem(
                    f"{it['name']}  ({it['path']})  [{KIND_LABEL.get(it['kind'], 'otro')}]")
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked if it["enabled"] else Qt.CheckState.Unchecked)
            else:
                unreadable += 1
                item = QListWidgetItem(f"{it['name']}  ({it['path']}) — sin permiso")
                item.setFlags(Qt.ItemFlag.NoItemFlags)
            item.setData(Qt.ItemDataRole.UserRole, it["name"])
            item.setData(Qt.ItemDataRole.UserRole + 1, it["group"])
            item.setData(Qt.ItemDataRole.UserRole + 2, it["kind"])
            self.list.addItem(item)
        self.note.setText(
            "Los dispositivos «sin permiso» no se pueden leer. Reinicia el equipo tras "
            "ejecutar instalar.sh para activar el grupo 'input'." if unreadable else "")

    def _checkable(self, item):
        return bool(item.flags() & Qt.ItemFlag.ItemIsUserCheckable)

    def _start_detect(self, mode):
        self.mode = mode
        self.listener.detect_target = self.target
        self.listener.detecting = mode
        if mode == "key":
            self.btn_key.setText("Pulsa una tecla en tu teclado...")
        else:
            self.btn_mouse.setText("Haz clic con tu ratón...")
        self.btn_key.setEnabled(False)
        if self.btn_mouse:
            self.btn_mouse.setEnabled(False)

    @pyqtSlot(str, str)
    def _on_detected(self, target, group):
        if target != self.target:
            return
        for i in range(self.list.count()):
            item = self.list.item(i)
            if not self._checkable(item):
                continue
            kind = item.data(Qt.ItemDataRole.UserRole + 2)
            same = item.data(Qt.ItemDataRole.UserRole + 1) == group
            if self.target == "macro":
                # solo reemplazamos la selección del mismo tipo (teclado o ratón)
                replace = (kind == "mouse") if self.mode == "mouse" else (kind != "mouse")
                if same:
                    item.setCheckState(Qt.CheckState.Checked)
                elif replace:
                    item.setCheckState(Qt.CheckState.Unchecked)
            else:
                item.setCheckState(Qt.CheckState.Checked if same else Qt.CheckState.Unchecked)
        self.btn_key.setText("Detectar teclado" if self.target == "macro" else "Detectar mi teclado")
        self.btn_key.setEnabled(True)
        if self.btn_mouse:
            self.btn_mouse.setText("Detectar ratón")
            self.btn_mouse.setEnabled(True)
        self.note.setText("Dispositivo detectado y marcado. Pulsa Aceptar para guardar.")

    def selected_names(self):
        names = set()
        for i in range(self.list.count()):
            item = self.list.item(i)
            if self._checkable(item) and item.checkState() == Qt.CheckState.Checked:
                names.add(item.data(Qt.ItemDataRole.UserRole))
        return names

    def done(self, result):
        self.listener.detecting = None
        try:
            self.bridge.detected.disconnect(self._on_detected)
        except TypeError:
            pass
        super().done(result)


# ================================================================ MACROS PRECISAS
# Pasos con tiempo exacto (clic en coordenada, tecla, pegar texto) editables en una
# línea de tiempo. Las coordenadas se leen con KWin (gotero) y el cursor se coloca
# con un dispositivo uinput absoluto (si es exacto) o con un lazo cerrado que mueve,
# lee dónde quedó el cursor y corrige. No depende de ydotool.
PRECISE_DIR = CONFIG_DIR / "precise"
ABS_MAX = 32767
MAX_TIME = 3600.0
STEP_KINDS = ("click", "key", "text")
STEP_KIND_ES = {"click": "Clic", "key": "Tecla", "text": "Pegar texto"}
STEP_COLOR = {"click": "#3b82f6", "key": "#22a06b", "text": "#f97316"}


class ProbeError(Exception):
    """No se pudo leer el cursor o el lienzo desde KWin."""


class ClipboardError(Exception):
    """No hay herramienta para poner texto en el portapapeles."""


class KWinProbe:
    """Lee la posición del cursor y el tamaño del lienzo (todos los monitores) desde KWin."""

    JS = (
        'var n = -1, vx = 0, vy = 0;\n'
        'try { n = workspace.screens.length; } catch (e) {}\n'
        'try { vx = workspace.virtualScreenGeometry.x; vy = workspace.virtualScreenGeometry.y; } catch (e) {}\n'
        'console.info("KWIN_DATA:%s:" + workspace.cursorPos.x + "," + workspace.cursorPos.y'
        ' + "|" + workspace.virtualScreenSize.width + "," + workspace.virtualScreenSize.height'
        ' + "|" + n + "|" + vx + "," + vy);\n'
    )

    def __init__(self):
        self.dbus = next((b for b in ("qdbus-qt6", "qdbus6", "qdbus") if shutil.which(b)), None)
        self.lock = threading.Lock()
        self.latency_ms = None

    def available(self):
        return self.dbus is not None and shutil.which("journalctl") is not None

    def missing_hint(self):
        return ("Faltan herramientas para leer el cursor desde KWin (qdbus y journalctl). "
                "En Nobara: sudo dnf install qt6-qttools")

    @staticmethod
    def _run(args, timeout=3):
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout)

    def _find_line(self, nonce):
        r = self._run(["journalctl", "--user", "-u", "plasma-kwin_wayland", "-u", "plasma-kwin_x11",
                       "-n", "60", "--no-pager", "-o", "cat"])
        marker = f"KWIN_DATA:{nonce}:"
        for line in reversed(r.stdout.splitlines()):
            if marker in line:
                return line.split(marker, 1)[1].strip()
        return None

    @staticmethod
    def parse(raw):
        pos, size, n, origin = raw.split("|")
        x, y = (int(float(v)) for v in pos.split(","))
        w, h = (int(float(v)) for v in size.split(","))
        vx, vy = (int(float(v)) for v in origin.split(","))
        return {"x": x, "y": y, "w": w, "h": h, "n": int(float(n)), "vx": vx, "vy": vy}

    def read(self, timeout=2.5):
        if not self.available():
            raise ProbeError(self.missing_hint())
        with self.lock:
            t0 = time.perf_counter()
            nonce = uuid.uuid4().hex[:8]
            fd, path = tempfile.mkstemp(suffix=".js")
            obj = None
            try:
                with os.fdopen(fd, "w") as f:
                    f.write(self.JS % nonce)
                r = self._run([self.dbus, "org.kde.KWin", "/Scripting",
                               "org.kde.kwin.Scripting.loadScript", path])
                sid = r.stdout.strip()
                if r.returncode != 0 or not sid.lstrip("-").isdigit():
                    raise ProbeError("KWin no aceptó el script de lectura (¿sesión de KDE Plasma?).")
                obj = f"/Scripting/Script{sid}"
                self._run([self.dbus, "org.kde.KWin", obj, "org.kde.kwin.Script.run"])
                raw = None
                deadline = time.perf_counter() + timeout
                while raw is None and time.perf_counter() < deadline:
                    raw = self._find_line(nonce)
                    if raw is None:
                        time.sleep(0.03)
                if raw is None:
                    raise ProbeError("KWin no devolvió la posición del cursor a tiempo.")
                info = self.parse(raw)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                raise ProbeError(f"Error leyendo KWin: {exc}")
            finally:
                if obj:
                    try:
                        self._run([self.dbus, "org.kde.KWin", obj, "org.kde.kwin.Script.stop"])
                    except Exception:
                        pass
                try:
                    os.remove(path)
                except OSError:
                    pass
            self.latency_ms = (time.perf_counter() - t0) * 1000
            return info


def canvas_of(info):
    return {k: info[k] for k in ("w", "h", "n", "vx", "vy")}


def canvas_text(c):
    n = c.get("n", -1)
    mons = "" if n is None or n < 0 else f" ({n} monitor{'es' if n != 1 else ''})"
    return f"{c['w']}×{c['h']}{mons}"


def canvas_matches(saved, now):
    if not saved or not now:
        return True
    if (saved["w"], saved["h"]) != (now["w"], now["h"]):
        return False
    if (saved.get("vx", 0), saved.get("vy", 0)) != (now.get("vx", 0), now.get("vy", 0)):
        return False
    sn, nn = saved.get("n", -1), now.get("n", -1)
    return sn < 0 or nn < 0 or sn == nn


def set_clipboard(text):
    """Pone texto en el portapapeles (Wayland: wl-copy; X11: xclip/xsel)."""
    if shutil.which("wl-copy") and os.environ.get("WAYLAND_DISPLAY"):
        cmd = ["wl-copy"]
    elif shutil.which("xclip"):
        cmd = ["xclip", "-selection", "clipboard"]
    elif shutil.which("xsel"):
        cmd = ["xsel", "--clipboard", "--input"]
    else:
        raise ClipboardError("Para pegar texto falta wl-clipboard. En Nobara: sudo dnf install wl-clipboard")
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        p.stdin.write(text.encode("utf-8"))
        p.stdin.close()
    except OSError:
        pass
    try:
        p.wait(timeout=1)       # wl-copy / xclip se quedan en segundo plano sirviendo el texto
    except subprocess.TimeoutExpired:
        pass
    time.sleep(0.05)


class PointerController:
    """Coloca el cursor en una coordenada exacta del lienzo."""

    TOL = 1
    MAX_ITERS = 8
    COARSE_MIN = 60       # más lejos que esto: trozos grandes
    CHUNK_COARSE = 40
    CHUNK_FINE = 6

    def __init__(self, out, probe, motion_counter=None, method="auto"):
        self.out, self.probe = out, probe
        self.motion_counter = motion_counter or (lambda: 0)
        self.method = method            # auto | abs | loop
        self.canvas = None
        self.last_pos = None
        self.last_counter = None
        self.durations = []
        self.gain_coarse = 3.0    # conservadoras: al principio se queda corto en vez de pasarse
        self.gain_fine = 1.0

    # ---- información
    def estimate(self):
        if self.durations:
            recent = self.durations[-5:]
            return min(1.5, sum(recent) / len(recent))
        return 0.05 if self.method == "abs" else 0.6

    def prepare(self):
        """Lee lienzo y posición actual (una vez al empezar una reproducción)."""
        info = self.probe.read()
        self.canvas = canvas_of(info)
        self.last_pos = [info["x"], info["y"]]
        self.last_counter = self.motion_counter()
        return info

    def _remember(self, pos):
        self.last_pos = [pos[0], pos[1]]
        self.last_counter = self.motion_counter()

    # ---- movimiento
    def move_to(self, x, y, stop=None):
        t0 = time.perf_counter()
        res = self._move_abs(x, y) if self.method == "abs" else self._move_loop(x, y, stop)
        dt = time.perf_counter() - t0
        self.durations.append(dt)
        res["ms"] = dt * 1000
        return res

    def abs_coords(self, x, y):
        c = self.canvas
        ax = round((x - c["vx"]) * ABS_MAX / max(1, c["w"] - 1))
        ay = round((y - c["vy"]) * ABS_MAX / max(1, c["h"] - 1))
        return max(0, min(ABS_MAX, ax)), max(0, min(ABS_MAX, ay))

    def _move_abs(self, x, y):
        if not self.canvas:
            raise ProbeError("No se conoce el lienzo para colocar el cursor.")
        ax, ay = self.abs_coords(x, y)
        self.out.abs_move(ax, ay)
        time.sleep(0.02)
        self._remember((x, y))
        return {"method": "abs", "err": None}

    def _send_units(self, ux, uy, chunk):
        """Envía el movimiento en trozos de tamaño y cadencia constantes (así la aceleración es estable)."""
        n = max(1, min(400, math.ceil(math.hypot(ux, uy) / chunk)))   # velocidad constante en cualquier dirección
        sx = sy = 0
        for i in range(1, n + 1):
            tx, ty = round(ux * i / n), round(uy * i / n)
            fx, fy = tx - sx, ty - sy
            if fx or fy:
                self.out.emit_frame([(e.EV_REL, e.REL_X, fx), (e.EV_REL, e.REL_Y, fy)])
            sx, sy = tx, ty
            time.sleep(0.004)
        if sx == 0 and sy == 0:       # nunca dejar la orden en cero
            fx = (1 if ux > 0 else -1) if abs(ux) >= abs(uy) else 0
            fy = (1 if uy > 0 else -1) if abs(uy) > abs(ux) else 0
            self.out.emit_frame([(e.EV_REL, e.REL_X, fx), (e.EV_REL, e.REL_Y, fy)])
            sx, sy = fx, fy
        return sx, sy

    def _at_edge(self, pos, axis):
        c = self.canvas
        if not c:
            return False
        lo = c["vx"] if axis == 0 else c["vy"]
        hi = lo + (c["w"] if axis == 0 else c["h"]) - 1
        return pos[axis] <= lo or pos[axis] >= hi

    def _learn(self, regime, before, after, sent):
        """Aprende cuánto avanza el cursor por cada unidad enviada (la aceleración del puntero)."""
        axis = 0 if abs(sent[0]) >= abs(sent[1]) else 1
        obs = after[axis] - before[axis]
        if abs(sent[axis]) < 6 or abs(obs) < 3 or self._at_edge(after, axis):
            return                      # muy poco dato, o el borde de la pantalla frenó el cursor
        g = obs / sent[axis]
        if g <= 0:
            return
        g = max(0.1, min(8.0, g))
        if regime == "coarse":
            self.gain_coarse = g
        else:
            self.gain_fine = 0.5 * self.gain_fine + 0.5 * g

    def _move_loop(self, x, y, stop=None):
        pos = None
        if self.last_pos is not None and self.motion_counter() == self.last_counter:
            pos = list(self.last_pos)     # nadie movió el ratón: ahorramos una lectura
        prev = None
        reads = 0
        for it in range(self.MAX_ITERS + 1):
            if stop is not None and stop.is_set():
                return {"method": "loop", "err": None, "reads": reads}
            if pos is None:
                info = self.probe.read()
                reads += 1
                self.canvas = canvas_of(info)
                pos = [info["x"], info["y"]]
            if prev is not None:
                self._learn(prev[0], prev[1], pos, prev[2])
            dx, dy = x - pos[0], y - pos[1]
            dist = max(abs(dx), abs(dy))
            if dist <= self.TOL or it == self.MAX_ITERS:
                break
            regime = "coarse" if dist > self.COARSE_MIN else "fine"
            gain = self.gain_coarse if regime == "coarse" else self.gain_fine
            chunk = self.CHUNK_COARSE if regime == "coarse" else self.CHUNK_FINE
            sent = self._send_units(dx / gain, dy / gain, chunk)
            prev = (regime, list(pos), sent)
            time.sleep(0.04)
            pos = None
        self._remember(pos)
        return {"method": "loop", "err": (pos[0] - x, pos[1] - y), "reads": reads}

    # ---- calibración
    def calibrate(self):
        """Prueba el dispositivo absoluto y el lazo cerrado; deja el más rápido que sea exacto."""
        info = self.prepare()
        c = self.canvas
        pts = [(c["vx"] + int(c["w"] * fx), c["vy"] + int(c["h"] * fy))
               for fx, fy in ((0.15, 0.2), (0.5, 0.5), (0.85, 0.8))]
        report = {"read_ms": self.probe.latency_ms, "abs": None, "loop": None,
                  "canvas": canvas_text(c)}
        try:
            errs = []
            for (x, y) in pts:
                self._move_abs(x, y)
                time.sleep(0.15)
                p = self.probe.read()
                errs.append(max(abs(p["x"] - x), abs(p["y"] - y)))
            report["abs"] = max(errs)
        except Exception as exc:
            report["abs_error"] = str(exc)
        if report["abs"] is not None and report["abs"] <= self.TOL:
            self.method = "abs"
        else:
            self.method = "loop"
            self.last_pos = None
            errs = []
            for (x, y) in pts:
                res = self._move_loop(x, y)
                errs.append(max(abs(res["err"][0]), abs(res["err"][1])) if res["err"] else 0)
            report["loop"] = max(errs)
        report["method"] = self.method
        report["gain_coarse"], report["gain_fine"] = self.gain_coarse, self.gain_fine
        return report


class PreciseProfile:
    def __init__(self, pid, name):
        self.id, self.name = pid, name
        self.steps = []
        self.canvas = None
        self.opts = {"loop": True, "repeats": 1, "pause_ms": 0}

    @property
    def path(self):
        return PRECISE_DIR / f"{self.id}.json"

    def resort(self):
        self.steps.sort(key=lambda s: s["t"])      # estable: respeta el orden de inserción en empates

    def sorted_steps(self):
        self.resort()
        return list(self.steps)

    def find(self, sid):
        return next((s for s in self.steps if s["id"] == sid), None)

    def add(self, step):
        step["id"] = uuid.uuid4().hex[:8]
        self.steps.append(step)
        self.resort()
        return step

    def total_duration(self):
        return max((s["t"] + float(s.get("dur", 0) or 0) for s in self.steps), default=0.0)

    def default_time(self):
        return round(max((s["t"] for s in self.steps), default=-0.4) + 0.5, 3)

    def save(self):
        try:
            PRECISE_DIR.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "version": 1, "name": self.name, "canvas": self.canvas,
                "opts": self.opts, "steps": self.steps,
            }, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            tmp.replace(self.path)
            return True
        except OSError:
            return False

    def delete(self):
        try:
            self.path.unlink()
        except OSError:
            pass


def _hold(v):
    try:
        return round(max(0.0, min(60.0, float(v or 0))), 3)
    except (TypeError, ValueError):
        return 0.0


def _valid_step(s):
    try:
        if s["kind"] not in STEP_KINDS:
            return False
        s["t"] = max(0.0, min(MAX_TIME, float(s["t"])))
        s["id"] = str(s.get("id") or uuid.uuid4().hex[:8])
        if s["kind"] == "click":
            s["x"], s["y"] = int(s["x"]), int(s["y"])
            s["button"] = "right" if s.get("button") == "right" else "left"
            s["dur"] = _hold(s.get("dur"))
        elif s["kind"] == "key":
            s["code"] = int(s["code"])
            if not 1 <= s["code"] < 0x100:
                return False
            s["dur"] = _hold(s.get("dur"))
        else:
            s["text"] = str(s["text"])
            s.pop("dur", None)
        return True
    except (KeyError, TypeError, ValueError):
        return False


def load_precise():
    profiles = []
    try:
        files = sorted(PRECISE_DIR.glob("*.json"))
    except OSError:
        files = []
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            p = PreciseProfile(f.stem, str(data.get("name", f.stem)))
            p.steps = [s for s in data.get("steps", []) if isinstance(s, dict) and _valid_step(s)]
            c = data.get("canvas")
            if isinstance(c, dict) and {"w", "h"} <= set(c):
                p.canvas = {"w": int(c["w"]), "h": int(c["h"]), "n": int(c.get("n", -1)),
                            "vx": int(c.get("vx", 0)), "vy": int(c.get("vy", 0))}
            p.opts.update(data.get("opts", {}))
            if int(p.opts.get("repeats", 1)) < 1:
                p.opts["repeats"] = 1
            p.resort()
            profiles.append(p)
        except Exception:
            continue
    profiles.sort(key=lambda p: p.name.lower())
    return profiles


def step_detail(s):
    hold = f" · mantener {float(s.get('dur', 0)):g} s" if float(s.get("dur", 0) or 0) > 0 else ""
    if s["kind"] == "click":
        side = "izquierdo" if s["button"] == "left" else "derecho"
        return f"clic {side} en ({s['x']}, {s['y']}){hold}"
    if s["kind"] == "key":
        return f"tecla {key_name(s['code'])}{hold}"
    text = s["text"].replace("\n", " ⏎ ")
    return text if len(text) <= 48 else text[:45] + "…"


class PrecisePlayer(threading.Thread):
    """
    Ejecuta pasos en su segundo exacto. El cursor se coloca un poco antes del clic.
    Los clics y teclas con «mantener» se expanden en pulsar y soltar, así pueden solaparse con otros pasos.
    """

    def __init__(self, out, pointer, steps, opts, delay, on_done, on_calibrated=None, clipboard=None):
        super().__init__(daemon=True)
        self.out, self.pointer = out, pointer
        self.steps = [dict(s) for s in steps]
        self.actions = self._expand(self.steps)
        self.repeats = 0 if opts.get("loop") else max(1, int(opts.get("repeats", 1)))
        self.pause = max(0, int(opts.get("pause_ms", 0))) / 1000.0
        self.delay = delay
        self.on_done, self.on_calibrated = on_done, on_calibrated
        self.clipboard = clipboard or set_clipboard
        self.stop_event = threading.Event()
        self.stats = {"steps": 0, "max_slip": 0.0, "pos_err": [], "loops": 0}
        self.error = None

    @staticmethod
    def _expand(steps):
        acts = []
        for i, s in enumerate(steps):
            dur = float(s.get("dur", 0) or 0)
            if s["kind"] in ("click", "key") and dur > 0:
                acts.append((s["t"], 2 * i, f"{s['kind']}_down", s))
                acts.append((s["t"] + dur, 2 * i + 1, f"{s['kind']}_up", s))
            else:
                acts.append((s["t"], 2 * i, s["kind"], s))
        acts.sort(key=lambda a: (a[0], a[1]))
        return acts

    def stop(self):
        self.stop_event.set()

    def _wait_until(self, t):
        d = t - time.perf_counter()
        if d > 0.0005:
            return self.stop_event.wait(d)
        return self.stop_event.is_set()

    def _paste(self, text):
        self.clipboard(text)
        seq = [(e.KEY_LEFTCTRL, 1), (e.KEY_V, 1), (e.KEY_V, 0), (e.KEY_LEFTCTRL, 0)]
        for code, val in seq:
            self.out.emit_frame([(e.EV_KEY, code, val)])
            time.sleep(0.02)
        time.sleep(0.08)

    def _exec(self, kind, s, held):
        if kind.startswith("click"):
            code = e.BTN_LEFT if s["button"] == "left" else e.BTN_RIGHT
        elif kind.startswith("key"):
            code = s["code"]
        if kind in ("click", "key"):
            (self.out.click if kind == "click" else self.out.press)(code)
        elif kind in ("click_down", "key_down"):
            self.out.emit_frame([(e.EV_KEY, code, 1)])
            held.add(code)
        elif kind in ("click_up", "key_up"):
            self.out.emit_frame([(e.EV_KEY, code, 0)])
            held.discard(code)
        else:
            self._paste(s["text"])
        if not kind.endswith("_up"):
            self.stats["steps"] += 1

    def run(self):
        held = set()
        try:
            if not self.actions:
                return
            if self.delay and self.stop_event.wait(self.delay):
                return
            if any(s["kind"] == "click" for s in self.steps):
                if self.pointer.method == "auto":
                    report = self.pointer.calibrate()
                    if self.on_calibrated:
                        self.on_calibrated(report)
                else:
                    self.pointer.prepare()
            base = self.actions[0][0]
            first_lead = self.pointer.estimate() if self.actions[0][2] in ("click", "click_down") else 0.0
            loops = 0
            while not self.stop_event.is_set():
                t0 = time.perf_counter() + first_lead
                for at, _seq, kind, s in self.actions:
                    target = t0 + (at - base)
                    needs_cursor = kind in ("click", "click_down")
                    lead = self.pointer.estimate() if needs_cursor else 0.0
                    if self._wait_until(target - lead):
                        break
                    if needs_cursor:
                        res = self.pointer.move_to(s["x"], s["y"], self.stop_event)
                        if res.get("err"):
                            self.stats["pos_err"].append(max(abs(res["err"][0]), abs(res["err"][1])))
                        if self.stop_event.is_set():
                            break
                    if self._wait_until(target):
                        break
                    self.stats["max_slip"] = max(self.stats["max_slip"], time.perf_counter() - target)
                    self._exec(kind, s, held)
                if self.stop_event.is_set():
                    break
                loops += 1
                self.stats["loops"] = loops
                if self.repeats and loops >= self.repeats:
                    break
                if self.pause and self.stop_event.wait(self.pause):
                    break
        except (ProbeError, ClipboardError) as exc:
            self.error = str(exc)
        except Exception as exc:
            self.error = f"Error inesperado: {exc}"
        finally:
            for code in sorted(held):          # nunca dejar nada pulsado
                try:
                    self.out.emit_frame([(e.EV_KEY, code, 0)])
                except Exception:
                    pass
            self.on_done({"player": self, "stats": self.stats, "error": self.error,
                          "stopped": self.stop_event.is_set()})


def block_label(s):
    if s["kind"] == "click":
        return f"Clic {'izq' if s['button'] == 'left' else 'der'}  ({s['x']}, {s['y']})"
    if s["kind"] == "key":
        return key_name(s["code"])
    return s["text"].replace("\n", " ⏎ ")


def block_short(s):
    if s["kind"] == "click":
        return f"Clic {'izq' if s['button'] == 'left' else 'der'}"
    return block_label(s)


def block_time(s):
    d = float(s.get("dur", 0) or 0)
    return f"{s['t']:g}s" + (f" +{d:g}s" if d else "")


class TimelineStrip(QWidget):
    """
    Línea de tiempo multipista: una pista por tipo de paso, cabecera fija con el «+» para añadir,
    bloques que miden lo que dura cada paso (mínimo visible) y, si se solapan, se apilan en filas.
    Clic = seleccionar (Ctrl = varios), arrastrar = mover en el tiempo (Shift = ajuste fino),
    Ctrl + rueda = zoom, rueda = desplazar.
    """

    selected = pyqtSignal(object)         # lista de ids seleccionados
    moved = pyqtSignal(str, float)
    add_requested = pyqtSignal(str)
    view_changed = pyqtSignal()

    HEADER_W, RULER_H, ROW_H, ROW_GAP, PAD, MIN_BLOCK, ICON = 116, 26, 30, 4, 6, 84, 28
    TRACKS = (("click", "Clics"), ("key", "Teclas"), ("text", "Textos"))

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.steps, self.sel = [], set()
        self.pps, self.scroll_x = 110.0, 0.0
        self._drag = None
        self._blocks, self._tracks, self._total_h, self._end_px = {}, [], self.RULER_H, 0.0
        self._relayout()

    # ---- datos
    def set_steps(self, steps, selected=()):
        self.steps = list(steps)
        self.sel = set(selected)
        self._relayout()
        self.update()

    def set_selection(self, ids):
        self.sel = set(ids)
        self.update()

    def _eff_t(self, s):
        return self._drag["t"] if self._drag and self._drag["id"] == s["id"] else s["t"]

    def _relayout(self):
        blocks, tracks, y, end_px = {}, [], self.RULER_H, 0.0
        for ti, (kind, _) in enumerate(self.TRACKS):
            items = sorted((s for s in self.steps if s["kind"] == kind), key=self._eff_t)
            rows_end = []
            for s in items:
                x0 = self._eff_t(s) * self.pps
                x1 = x0 + max(float(s.get("dur", 0) or 0) * self.pps, self.MIN_BLOCK)
                r = next((i for i, end in enumerate(rows_end) if end + 4 <= x0), None)
                if r is None:
                    rows_end.append(x1)
                    r = len(rows_end) - 1
                else:
                    rows_end[r] = x1
                blocks[s["id"]] = {"step": s, "x0": x0, "x1": x1, "row": r, "track": ti}
                end_px = max(end_px, x1)
            nrows = max(1, len(rows_end))
            h = nrows * self.ROW_H + (nrows - 1) * self.ROW_GAP + 2 * self.PAD
            tracks.append((y, h))
            for b in blocks.values():
                if b["track"] == ti:
                    b["y"] = y + self.PAD + b["row"] * (self.ROW_H + self.ROW_GAP)
            y += h
        self._blocks, self._tracks, self._total_h, self._end_px = blocks, tracks, y, end_px
        if self.minimumHeight() != int(y + 4):
            self.setMinimumHeight(int(y + 4))
        self._clamp_scroll()
        self.view_changed.emit()

    # ---- vista
    def _view_w(self):
        return max(1, self.width() - self.HEADER_W)

    def _content_w(self):
        return max(self._view_w(), self._end_px + 140)

    def scroll_range(self):
        return max(0.0, self._content_w() - self._view_w()), self._view_w()

    def _clamp_scroll(self):
        self.scroll_x = max(0.0, min(self.scroll_range()[0], self.scroll_x))

    def set_scroll(self, x):
        self.scroll_x = float(x)
        self._clamp_scroll()
        self.update()

    def zoom_by(self, factor, anchor_x=None):
        anchor = self.HEADER_W + self._view_w() / 2 if anchor_x is None else anchor_x
        t = (anchor - self.HEADER_W + self.scroll_x) / self.pps
        self.pps = max(2.0, min(800.0, self.pps * factor))
        self.scroll_x = t * self.pps - (anchor - self.HEADER_W)
        self._relayout()
        self.update()

    def fit(self):
        last = max((s["t"] + float(s.get("dur", 0) or 0) for s in self.steps), default=0.0)
        avail = max(60, self._view_w() - self.MIN_BLOCK - 24)     # deja sitio al ancho mínimo del último bloque
        self.pps = max(2.0, min(300.0, avail / max(1.0, last)))
        self.scroll_x = 0.0
        self._relayout()
        self.update()

    def reset_view(self):
        self.pps, self.scroll_x = 110.0, 0.0
        self._relayout()
        self.update()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._relayout()

    def block_rect(self, sid):
        b = self._blocks.get(sid)
        if b is None:
            return None
        return QRectF(self.HEADER_W + b["x0"] - self.scroll_x, b["y"], b["x1"] - b["x0"], self.ROW_H)

    def _icon_rect(self, ti):
        y, h = self._tracks[ti]
        return QRectF(14, y + (h - self.ICON) / 2, self.ICON, self.ICON)

    def badge_rect(self, ti):
        ic = self._icon_rect(ti)
        return QRectF(ic.right() - 9, ic.bottom() - 9, 18, 18)

    # ---- pintura
    def _tick_for(self):
        for tick in (0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600):
            if tick * self.pps >= 70:
                return tick
        return 600

    def _draw_icon(self, p, kind, ic, pal):
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(pal.color(QPalette.ColorRole.Mid)))
        p.drawRoundedRect(ic, 7, 7)
        glyph = pal.color(QPalette.ColorRole.Window)
        if kind == "click":
            pts = [(0.32, 0.16), (0.32, 0.80), (0.47, 0.66), (0.58, 0.88), (0.68, 0.83), (0.57, 0.62), (0.76, 0.62)]
            poly = QPolygonF([QPointF(ic.left() + x * ic.width(), ic.top() + y * ic.height()) for x, y in pts])
            p.setBrush(QBrush(glyph))
            p.drawPolygon(poly)
        else:
            f = QFont(p.font())
            f.setBold(True)
            f.setPointSize(13)
            p.setFont(f)
            p.setPen(QPen(glyph))
            p.drawText(ic, Qt.AlignmentFlag.AlignCenter, "A" if kind == "key" else "T")

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        base, alt = pal.color(QPalette.ColorRole.Base), pal.color(QPalette.ColorRole.AlternateBase)
        win, text, mid = pal.color(QPalette.ColorRole.Window), pal.color(QPalette.ColorRole.Text), pal.color(QPalette.ColorRole.Mid)
        dark = base.lightness() < 128
        W, H = self.width(), self.height()
        p.fillRect(self.rect(), base)
        for ti, (y, h) in enumerate(self._tracks):
            p.fillRect(QRectF(self.HEADER_W, y, W - self.HEADER_W, h), alt if ti % 2 == 0 else base)
            p.setPen(QPen(mid))
            p.drawLine(self.HEADER_W, int(y + h), W, int(y + h))
        # ---- contenido (recortado para no pisar la cabecera)
        p.setClipRect(QRectF(self.HEADER_W, 0, W - self.HEADER_W, H))
        tick = self._tick_for()
        t = int(self.scroll_x / (tick * self.pps)) * tick
        p.setPen(QPen(mid))
        p.drawLine(self.HEADER_W, self.RULER_H, W, self.RULER_H)
        while True:
            x = self.HEADER_W + t * self.pps - self.scroll_x
            if x > W:
                break
            p.setPen(QPen(mid))
            p.drawLine(int(x), self.RULER_H - 6, int(x), self.RULER_H)
            p.setPen(QPen(text))
            p.drawText(int(x) + 3, 14, f"{t:g}s")
            t = round(t + tick, 6)
        bold, small = QFont(p.font()), QFont(p.font())
        bold.setBold(True)
        fmb, fms = QFontMetrics(bold), QFontMetrics(small)
        for sid, b in self._blocks.items():
            s = b["step"]
            rect = QRectF(self.HEADER_W + b["x0"] - self.scroll_x, b["y"], b["x1"] - b["x0"], self.ROW_H)
            if rect.right() < self.HEADER_W or rect.left() > W:
                continue
            col = QColor(STEP_COLOR[s["kind"]])
            fill = QColor(col)
            fill.setAlpha((150 if sid in self.sel else 80) if dark else (120 if sid in self.sel else 60))
            p.setBrush(QBrush(fill))
            p.setPen(QPen(text, 2) if sid in self.sel else QPen(col, 1))
            p.drawRoundedRect(rect, 5, 5)
            fg = col.lighter(160) if dark else col.darker(160)
            inner = rect.adjusted(8, 0, -6, 0)
            long_label, short_label, tm = block_label(s), block_short(s), block_time(s)
            tw = fms.horizontalAdvance(tm) + 10
            # se usa la etiqueta larga solo si cabe; si no, la corta (p. ej. «Clic izq» sin coordenadas)
            label = long_label if fmb.horizontalAdvance(long_label) <= inner.width() else short_label
            show_time = inner.width() > fmb.horizontalAdvance(label) + tw
            avail = inner.width() - (tw if show_time else 0)
            p.setFont(bold)
            p.setPen(QPen(fg))
            p.drawText(QRectF(inner.left(), rect.top(), avail, rect.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       fmb.elidedText(label, Qt.TextElideMode.ElideRight, int(avail)))
            if show_time:
                faded = QColor(fg)
                faded.setAlpha(170)
                p.setFont(small)
                p.setPen(QPen(faded))
                p.drawText(QRectF(inner.right() - tw + 10, rect.top(), tw - 10, rect.height()),
                           Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, tm)
        p.setClipping(False)
        # ---- cabecera fija con iconos y «+»
        p.fillRect(QRectF(0, 0, self.HEADER_W, H), win)
        p.setPen(QPen(mid))
        p.drawLine(self.HEADER_W, 0, self.HEADER_W, H)
        for ti, (kind, name) in enumerate(self.TRACKS):
            ic = self._icon_rect(ti)
            self._draw_icon(p, kind, ic, pal)
            br = self.badge_rect(ti)
            p.setPen(QPen(win, 2))
            p.setBrush(QBrush(text))
            p.drawEllipse(br)
            p.setPen(QPen(win, 2))
            c = br.center()
            p.drawLine(QPointF(c.x() - 4, c.y()), QPointF(c.x() + 4, c.y()))
            p.drawLine(QPointF(c.x(), c.y() - 4), QPointF(c.x(), c.y() + 4))
            p.setPen(QPen(text))
            p.setFont(small)
            y, h = self._tracks[ti]
            p.drawText(QRectF(ic.right() + 12, y, self.HEADER_W - ic.right() - 14, h), Qt.AlignmentFlag.AlignVCenter, name)

    # ---- ratón
    def _block_at(self, pos):
        for sid, b in self._blocks.items():
            r = self.block_rect(sid)
            if r.contains(pos):
                return sid
        return None

    def mousePressEvent(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        pos = ev.position()
        ctrl = bool(ev.modifiers() & Qt.KeyboardModifier.ControlModifier)
        if pos.x() < self.HEADER_W:
            for ti, (kind, _) in enumerate(self.TRACKS):
                if self.badge_rect(ti).adjusted(-3, -3, 3, 3).contains(pos):
                    self.add_requested.emit(kind)
            return
        sid = self._block_at(pos)
        if sid is None:
            if not ctrl:
                self.sel = set()
                self.update()
                self.selected.emit([])
            return
        if ctrl:
            self.sel ^= {sid}
            self.update()
            self.selected.emit(sorted(self.sel))
            return
        if sid not in self.sel:
            self.sel = {sid}
            self.selected.emit([sid])
        t0 = self._blocks[sid]["step"]["t"]
        grab = (pos.x() - self.HEADER_W + self.scroll_x) / self.pps - t0
        self._drag = {"id": sid, "t": t0, "orig": t0, "grab": grab, "moved": False}
        self.update()

    def mouseMoveEvent(self, ev):
        pos = ev.position()
        if self._drag:
            fine = bool(ev.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            t = (pos.x() - self.HEADER_W + self.scroll_x) / self.pps - self._drag["grab"]
            step = 0.01 if fine else 0.05
            t = round(max(0.0, min(MAX_TIME, round(t / step) * step)), 3)
            if t != self._drag["t"]:
                self._drag["t"], self._drag["moved"] = t, True
                self._relayout()
                self.update()
            self.setToolTip(f"{t:.3f} s")
            return
        sid = self._block_at(pos)
        if sid:
            s = self._blocks[sid]["step"]
            self.setToolTip(f"{s['t']:.3f} s · {step_detail(s)}")
        else:
            self.setToolTip("")

    def mouseReleaseEvent(self, ev):
        if self._drag:
            d, self._drag = self._drag, None
            self._relayout()
            self.update()
            if d["moved"] and abs(d["t"] - d["orig"]) > 1e-9:
                self.moved.emit(d["id"], d["t"])

    def wheelEvent(self, ev):
        dy = ev.angleDelta().y()
        if ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom_by(1.15 ** (dy / 120.0), ev.position().x())
        else:
            self.scroll_x += -dy / 120.0 * 70
            self._clamp_scroll()
            self.update()
            self.view_changed.emit()
        ev.accept()


class TimelineView(QWidget):
    """La línea de tiempo con su barra de desplazamiento y botones de zoom."""

    def __init__(self):
        super().__init__()
        self.strip = TimelineStrip()
        self.sb = QScrollBar(Qt.Orientation.Horizontal)
        self.btn_out, self.btn_in, self.btn_fit = QPushButton("−"), QPushButton("+"), QPushButton("Ajustar")
        for b in (self.btn_out, self.btn_in):
            b.setFixedWidth(38)
            b.setStyleSheet("padding: 5px 0px; font-weight: bold;")
        self.btn_out.setToolTip("Alejar (Ctrl + rueda)")
        self.btn_in.setToolTip("Acercar (Ctrl + rueda)")
        self.btn_fit.setToolTip("Ver todos los pasos")
        self.btn_out.clicked.connect(lambda: self.strip.zoom_by(1 / 1.3))
        self.btn_in.clicked.connect(lambda: self.strip.zoom_by(1.3))
        self.btn_fit.clicked.connect(self.strip.fit)
        self.sb.valueChanged.connect(self.strip.set_scroll)
        self.strip.view_changed.connect(self._sync)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.strip)
        row = QHBoxLayout()
        for b in (self.btn_out, self.btn_in, self.btn_fit):
            row.addWidget(b)
        row.addWidget(self.sb, 1)
        lay.addLayout(row)

    def _sync(self):
        mx, page = self.strip.scroll_range()
        self.sb.blockSignals(True)
        self.sb.setRange(0, int(mx))
        self.sb.setPageStep(int(page))
        self.sb.setValue(int(self.strip.scroll_x))
        self.sb.blockSignals(False)


class _EditorSignals(QObject):
    canvas = pyqtSignal(object)
    pick = pyqtSignal(object)
    calib = pyqtSignal(object)
    finished = pyqtSignal(object)

    def emit_report(self, report):
        self.calib.emit({"ok": True, "report": report})


class PreciseEditor(QWidget):
    """
    Pestaña «Macro precisa». Dos pantallas:
    - Perfiles: gestionar perfiles y ajustes globales (calibrar el cursor).
    - Compositor: línea de tiempo multipista de UN perfil, con su barra de controles.
    """

    TEST_DELAY = 1.3      # segundos que se espera tras minimizar la ventana antes de probar

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.probe = KWinProbe()
        self.pointer = None
        self.clipboard = None      # función para poner texto en el portapapeles (por defecto wl-copy)
        self.profiles = load_precise()
        self.state = "idle"          # idle | picking | key | playing | calibrating
        self.pick_target = None      # ("new",) | ("edit", id)
        self.key_target = None
        self.player = None
        self.canvas_now = None
        self.canvas_state = "unknown"   # unknown | checking | ok | mismatch | nocanvas
        self.canvas_error = ""
        self.was_minimized = False
        self.sel_ids = []
        self._loading = False
        self.sig = _EditorSignals()
        self.sig.canvas.connect(self._canvas_done)
        self.sig.pick.connect(self._pick_done)
        self.sig.calib.connect(self._calib_done)
        self.sig.finished.connect(self._player_done)
        self.pick_timer = QTimer(self)
        self.pick_timer.setSingleShot(True)
        self.pick_timer.timeout.connect(self._pick_timeout)
        self._build()
        self.refresh_profiles(win.cfg.get("last_precise"))

    # ================================================================ construcción
    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        holder = QWidget()
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(6, 6, 6, 6)
        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_profiles_page())
        self.pages.addWidget(self._build_composer_page())
        hl.addWidget(self.pages)
        scroll.setWidget(holder)
        outer.addWidget(scroll, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status.setContentsMargins(6, 2, 6, 6)
        outer.addWidget(self.status)

    def _build_profiles_page(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        title = QLabel("Perfiles de macro precisa")
        title.setStyleSheet("font-weight: bold;")
        lay.addWidget(title)
        self.plist = QListWidget()
        self.plist.setMinimumHeight(150)
        self.plist.currentRowChanged.connect(self._profile_changed)
        self.plist.itemDoubleClicked.connect(lambda _i: self.open_composer())
        lay.addWidget(self.plist)
        row = QHBoxLayout()
        self.btn_new = QPushButton("Nuevo perfil")
        self.btn_new.clicked.connect(self._new_profile)
        self.btn_rename = QPushButton("Renombrar")
        self.btn_rename.clicked.connect(self._rename_profile)
        self.btn_delete_profile = QPushButton("Eliminar")
        self.btn_delete_profile.clicked.connect(self._delete_profile)
        for b in (self.btn_new, self.btn_rename, self.btn_delete_profile):
            row.addWidget(b)
        lay.addLayout(row)
        self.btn_open = QPushButton("Editar / componer  ▸")
        self.btn_open.setMinimumHeight(40)
        self.btn_open.clicked.connect(self.open_composer)
        lay.addWidget(self.btn_open)
        self.p_summary = QLabel()
        self.p_summary.setWordWrap(True)
        self.p_summary.setStyleSheet("color: gray;")
        lay.addWidget(self.p_summary)
        self.canvas_label = QLabel()
        self.canvas_label.setWordWrap(True)
        lay.addWidget(self.canvas_label)
        self.btn_canvas_use = QPushButton("Usar el lienzo actual para este perfil")
        self.btn_canvas_use.clicked.connect(self._use_current_canvas)
        self.btn_canvas_use.setVisible(False)
        lay.addWidget(self.btn_canvas_use)
        self.btn_play_list = QPushButton()
        self.btn_play_list.setMinimumHeight(38)
        self.btn_play_list.clicked.connect(lambda: self.toggle_play(True))
        lay.addWidget(self.btn_play_list)

        box = QGroupBox("Ajustes globales")
        bl = QVBoxLayout(box)
        crow = QHBoxLayout()
        self.btn_calibrate = QPushButton("Calibrar cursor")
        self.btn_calibrate.clicked.connect(self.calibrate)
        self.calib_label = QLabel()
        self.calib_label.setWordWrap(True)
        self.calib_label.setStyleSheet("color: gray;")
        crow.addWidget(self.btn_calibrate)
        crow.addWidget(self.calib_label, 1)
        bl.addLayout(crow)
        hint = QLabel(
            "Gotero: en el compositor, «+ Añadir» → «Clic en coordenada», ve a donde quieras y haz clic "
            "(el clic también llega a esa app) o pulsa la tecla de macros para capturar sin hacer clic. "
            "No muevas el ratón hasta que vuelva la ventana. Para pegar texto hace falta wl-clipboard."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        bl.addWidget(hint)
        lay.addWidget(box)
        lay.addStretch()
        self._show_calibration()
        return w

    def _build_composer_page(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        # ---- cabecera
        head = QHBoxLayout()
        self.btn_back = QPushButton("←  Perfiles")
        self.btn_back.clicked.connect(self.close_composer)
        self.lbl_profile = QLabel()
        self.lbl_profile.setStyleSheet("font-weight: bold; font-size: 15px;")
        self.btn_play = QPushButton()
        self.btn_play.setMinimumHeight(34)
        self.btn_play.clicked.connect(lambda: self.toggle_play(True))
        head.addWidget(self.btn_back)
        head.addWidget(self.lbl_profile, 1)
        head.addWidget(self.btn_play)
        lay.addLayout(head)
        # ---- opciones de ejecución
        ex = QHBoxLayout()
        self.opt_mode = QComboBox()
        self.opt_mode.addItem("Bucle (hasta pulsar la tecla de macros)", "loop")
        self.opt_mode.addItem("Repetir un número de veces", "count")
        self.opt_mode.currentIndexChanged.connect(self._save_opts)
        self.opt_repeats = QSpinBox()
        self.opt_repeats.setRange(1, 1_000_000)
        self.opt_repeats.setSuffix(" veces")
        self.opt_repeats.valueChanged.connect(self._save_opts)
        self.opt_pause = QSpinBox()
        self.opt_pause.setRange(0, 600_000)
        self.opt_pause.setSingleStep(100)
        self.opt_pause.setSuffix(" ms")
        self.opt_pause.valueChanged.connect(self._save_opts)
        ex.addWidget(QLabel("Ejecución:"))
        ex.addWidget(self.opt_mode, 1)
        ex.addWidget(self.opt_repeats)
        ex.addWidget(QLabel("Pausa:"))
        ex.addWidget(self.opt_pause)
        lay.addLayout(ex)
        # ---- aviso de lienzo
        self.canvas_banner = QLabel()
        self.canvas_banner.setWordWrap(True)
        self.canvas_banner.setVisible(False)
        lay.addWidget(self.canvas_banner)
        self.btn_canvas_use2 = QPushButton("Usar el lienzo actual para este perfil")
        self.btn_canvas_use2.clicked.connect(self._use_current_canvas)
        self.btn_canvas_use2.setVisible(False)
        lay.addWidget(self.btn_canvas_use2)
        # ---- barra de controles (encima de la línea de tiempo)
        top = QHBoxLayout()
        self.btn_add = QToolButton()
        self.btn_add.setText("+  Añadir")
        self.btn_add.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.btn_add)
        self.act_click = menu.addAction("Clic en coordenada (gotero)")
        self.act_key = menu.addAction("Tecla")
        self.act_text = menu.addAction("Pegar texto")
        self.act_click.triggered.connect(lambda: self._add_kind("click"))
        self.act_key.triggered.connect(lambda: self._add_kind("key"))
        self.act_text.triggered.connect(lambda: self._add_kind("text"))
        self.btn_add.setMenu(menu)
        self.btn_add.setMinimumHeight(30)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.clicked.connect(self._cancel_current)
        self.btn_cancel.setVisible(False)
        self.hint_label = QLabel("Selecciona un bloque de la línea de tiempo para editarlo.")
        self.hint_label.setStyleSheet("color: gray;")
        top.addWidget(self.btn_add)
        top.addWidget(self.btn_cancel)
        top.addWidget(self.hint_label)
        top.addStretch(1)
        lay.addLayout(top)

        self.sel_box = QWidget()
        sb = QVBoxLayout(self.sel_box)
        sb.setContentsMargins(0, 0, 0, 0)
        self.time_row = QWidget()
        tr = QHBoxLayout(self.time_row)
        tr.setContentsMargins(0, 0, 0, 0)
        self.ed_time = QDoubleSpinBox()
        self.ed_time.setRange(0.0, MAX_TIME)
        self.ed_time.setDecimals(3)
        self.ed_time.setSingleStep(0.05)
        self.ed_time.setSuffix(" s")
        self.ed_time.valueChanged.connect(self._edit_changed)
        tr.addWidget(QLabel("Segundo:"))
        tr.addWidget(self.ed_time)
        tr.addStretch()
        sb.addWidget(self.time_row)
        self.ctx = QStackedWidget()
        self.ctx.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.multi_label = QLabel()
        self.ctx.addWidget(self.multi_label)
        # clic
        pc = QWidget()
        ch = QHBoxLayout(pc)
        ch.setContentsMargins(0, 0, 0, 0)
        self.ed_button = QComboBox()
        self.ed_button.addItem("Clic izquierdo", "left")
        self.ed_button.addItem("Clic derecho", "right")
        self.ed_button.currentIndexChanged.connect(self._edit_changed)
        self.ed_x, self.ed_y = QSpinBox(), QSpinBox()
        for sp in (self.ed_x, self.ed_y):
            sp.setRange(-32768, 65535)
            sp.valueChanged.connect(self._edit_changed)
        self.ed_dur_click = self._hold_spin()
        self.ed_dur_click.valueChanged.connect(self._edit_changed)
        for lab, wdg in (("Botón:", self.ed_button), ("X:", self.ed_x), ("Y:", self.ed_y), ("Mantener:", self.ed_dur_click)):
            ch.addWidget(QLabel(lab))
            ch.addWidget(wdg)
        self.ctx.addWidget(pc)
        # tecla
        pk = QWidget()
        kh = QHBoxLayout(pk)
        kh.setContentsMargins(0, 0, 0, 0)
        self.ed_key_label = QLabel()
        self.ed_key_label.setStyleSheet("font-weight: bold;")
        self.btn_change_key = QPushButton("Cambiar tecla")
        self.btn_change_key.clicked.connect(self._change_key)
        self.ed_dur_key = self._hold_spin()
        self.ed_dur_key.valueChanged.connect(self._edit_changed)
        kh.addWidget(QLabel("Tecla:"))
        kh.addWidget(self.ed_key_label)
        kh.addWidget(self.btn_change_key)
        kh.addSpacing(10)
        kh.addWidget(QLabel("Mantener:"))
        kh.addWidget(self.ed_dur_key)
        kh.addStretch()
        self.ctx.addWidget(pk)
        # texto
        self.ed_text = QPlainTextEdit()
        self.ed_text.setPlaceholderText("Texto que se pegará")
        self.ed_text.setMaximumHeight(62)
        self.ed_text.textChanged.connect(self._edit_changed)
        self.ctx.addWidget(self.ed_text)
        sb.addWidget(self.ctx)
        brow = QHBoxLayout()
        self.btn_test_sel = QPushButton("▶ Probar")
        self.btn_test_sel.setToolTip("Prueba solo los pasos seleccionados")
        self.btn_test_sel.clicked.connect(self.test_selection)
        self.btn_test_from = QPushButton("▶ Desde aquí")
        self.btn_test_from.setToolTip("Prueba desde el paso seleccionado hasta el final")
        self.btn_test_from.clicked.connect(self.test_from)
        self.btn_dup = QPushButton("Duplicar")
        self.btn_dup.clicked.connect(self._duplicate)
        self.btn_del = QPushButton("Eliminar")
        self.btn_del.clicked.connect(self._delete_steps)
        self.btn_recapture = QPushButton("Recapturar")
        self.btn_recapture.setToolTip("Volver a capturar la coordenada con el gotero")
        self.btn_recapture.clicked.connect(self._recapture)
        for b in (self.btn_test_sel, self.btn_test_from, self.btn_dup, self.btn_del, self.btn_recapture):
            brow.addWidget(b)
        sb.addLayout(brow)
        lay.addWidget(self.sel_box)

        # ---- línea de tiempo multipista
        self.timeline = TimelineView()
        self.strip = self.timeline.strip
        self.strip.selected.connect(self._strip_selected)
        self.strip.moved.connect(self._strip_moved)
        self.strip.add_requested.connect(self._add_kind)
        lay.addWidget(self.timeline)

        # ---- lista de pasos (opcional)
        self.chk_list = QCheckBox("Mostrar lista de pasos")
        self.chk_list.toggled.connect(lambda on: self.table.setVisible(on))
        lay.addWidget(self.chk_list)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["#", "Tiempo", "Acción", "Detalle"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 34)
        self.table.setColumnWidth(1, 82)
        self.table.setColumnWidth(2, 104)
        self.table.setMinimumHeight(150)
        self.table.setVisible(False)
        self.table.itemSelectionChanged.connect(self._table_selection_changed)
        lay.addWidget(self.table)
        lay.addStretch()
        return w

    @staticmethod
    def _hold_spin():
        sp = QDoubleSpinBox()
        sp.setRange(0.0, 60.0)
        sp.setDecimals(2)
        sp.setSingleStep(0.1)
        sp.setSuffix(" s")
        sp.setSpecialValueText("No")
        sp.setToolTip("Tiempo que se mantiene pulsado (0 = pulsación normal)")
        return sp

    # ================================================================ utilidades de estado
    def current_profile(self):
        row = self.plist.currentRow()
        return self.profiles[row] if 0 <= row < len(self.profiles) else None

    def _say(self, msg, error=False):
        self.status.setText(msg)
        self.status.setStyleSheet("color: #d9534f;" if error else "")

    def _ready(self, need_probe=True):
        if self.win.out is None:
            self._say("Esta función necesita /dev/uinput (revisa el aviso de la pestaña AutoClicker).", True)
            return False
        if need_probe and not self.probe.available():
            self._say(self.probe.missing_hint(), True)
            return False
        return True

    def _pointer(self):
        if self.pointer is None:
            pc = self.win.cfg.get("pointer", {})
            method = pc.get("method") if pc.get("method") in ("abs", "loop") else "auto"
            self.pointer = PointerController(
                self.win.out, self.probe,
                lambda: getattr(getattr(self.win, "listener", None), "motion", 0), method)
            for key in ("gain_coarse", "gain_fine"):
                if isinstance(pc.get(key), (int, float)) and 0.1 <= pc[key] <= 8:
                    setattr(self.pointer, key, float(pc[key]))
        return self.pointer

    def _selected_ids(self):
        p = self.current_profile()
        return [i for i in self.sel_ids if p and p.find(i)]

    def _selected_steps(self):
        p = self.current_profile()
        return [s for s in p.steps if s["id"] in set(self._selected_ids())] if p else []

    # ================================================================ navegación
    def open_composer(self):
        p = self.current_profile()
        if p is None or self.state != "idle":
            return
        self.pages.setCurrentIndex(1)
        self.lbl_profile.setText(p.name)
        self.strip.reset_view()
        self.refresh_steps([])
        self._update_canvas_label()
        self.check_canvas()
        self._say("Usa «+ Añadir» para poner pasos en la línea de tiempo.")

    def close_composer(self):
        if self.state != "idle":
            return
        self.pages.setCurrentIndex(0)
        self.refresh_profiles(self.current_profile().id if self.current_profile() else None)
        self._say("")

    # ================================================================ perfiles
    def refresh_profiles(self, select_id=None):
        self.profiles.sort(key=lambda p: p.name.lower())
        self.plist.blockSignals(True)
        self.plist.clear()
        row = 0
        for i, p in enumerate(self.profiles):
            n = len(p.steps)
            self.plist.addItem(f"{p.name}   ·   " + ("vacío" if not n else f"{n} paso{'s' if n != 1 else ''}"))
            if p.id == select_id:
                row = i
        if self.profiles:
            self.plist.setCurrentRow(row)
        self.plist.blockSignals(False)
        self._profile_changed(self.plist.currentRow())

    def _profile_changed(self, _row=None):
        p = self.current_profile()
        self._loading = True
        if p:
            self.opt_mode.setCurrentIndex(0 if p.opts.get("loop") else 1)
            self.opt_repeats.setValue(max(1, int(p.opts.get("repeats", 1))))
            self.opt_pause.setValue(int(p.opts.get("pause_ms", 0)))
            self.lbl_profile.setText(p.name)
            if self.win.cfg.get("last_precise") != p.id:
                self.win.cfg["last_precise"] = p.id
                save_config(self.win.cfg)
        self._loading = False
        self.refresh_steps([])
        self._update_canvas_label()
        if p:
            self.check_canvas()
        self._update_ui()

    def _new_profile(self):
        name, ok = QInputDialog.getText(self, "Nuevo perfil", "Nombre del perfil:")
        name = name.strip()
        if not ok or not name:
            return
        p = PreciseProfile(uuid.uuid4().hex[:10], name)
        if not p.save():
            self._say("No se pudo guardar el perfil en ~/.config/autoclicker/precise.", True)
            return
        self.profiles.append(p)
        self.refresh_profiles(p.id)
        self.open_composer()          # al crear un perfil se pasa directo a componerlo
        self._say("Perfil creado. Usa «+ Añadir» para poner pasos en la línea de tiempo.")

    def _rename_profile(self):
        p = self.current_profile()
        if p is None:
            return
        name, ok = QInputDialog.getText(self, "Renombrar perfil", "Nuevo nombre:", text=p.name)
        name = name.strip()
        if ok and name:
            p.name = name
            p.save()
            self.refresh_profiles(p.id)

    def _delete_profile(self):
        p = self.current_profile()
        if p is None:
            return
        answer = QMessageBox.question(self, "Eliminar perfil", f"¿Eliminar el perfil «{p.name}» y todos sus pasos?")
        if answer == QMessageBox.StandardButton.Yes:
            p.delete()
            self.profiles.remove(p)
            self.refresh_profiles()

    def _save_opts(self, *_):
        p = self.current_profile()
        if p is None or self._loading:
            return
        p.opts.update({"loop": self.opt_mode.currentData() == "loop",
                       "repeats": self.opt_repeats.value(), "pause_ms": self.opt_pause.value()})
        p.save()
        self._update_summary()
        self._update_ui()

    def _update_summary(self):
        p = self.current_profile()
        if p is None:
            self.p_summary.setText("Crea un perfil con «Nuevo perfil» para empezar.")
            return
        reps = max(1, int(p.opts.get("repeats", 1)))
        mode = "en bucle" if p.opts.get("loop") else ("1 vez" if reps == 1 else f"{reps} veces")
        n = len(p.steps)
        self.p_summary.setText(
            "Sin pasos todavía." if not n
            else f"{n} paso{'s' if n != 1 else ''} · dura {p.total_duration():.2f} s · se ejecuta {mode}")

    # ================================================================ tabla, línea de tiempo y edición
    def _fill_table(self, steps):
        self.table.blockSignals(True)
        self.table.clearSelection()
        self.table.setRowCount(len(steps))
        wanted = set(self.sel_ids)
        for r, s in enumerate(steps):
            vals = [str(r + 1), f"{s['t']:.3f} s", STEP_KIND_ES[s["kind"]], step_detail(s)]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c == 2:
                    it.setForeground(QColor(STEP_COLOR[s["kind"]]))
                self.table.setItem(r, c, it)
            if s["id"] in wanted:
                self.table.setRangeSelected(QTableWidgetSelectionRange(r, 0, r, 3), True)
        self.table.blockSignals(False)

    def refresh_steps(self, select_ids=None):
        p = self.current_profile()
        steps = p.sorted_steps() if p else []
        if select_ids is not None:
            self.sel_ids = [i for i in select_ids if p and p.find(i)]
        else:
            self.sel_ids = self._selected_ids()
        self._fill_table(steps)
        self.strip.set_steps(steps, self.sel_ids)
        self._load_edit_panel()
        self._update_summary()
        self._update_ui()

    def _set_selection(self, ids, from_table=False, from_strip=False):
        p = self.current_profile()
        self.sel_ids = [i for i in ids if p and p.find(i)]
        if not from_table:
            self._fill_table(p.steps if p else [])
        if not from_strip:
            self.strip.set_selection(self.sel_ids)
        self._load_edit_panel()
        self._update_ui()

    def _table_selection_changed(self):
        p = self.current_profile()
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        ids = [p.steps[r]["id"] for r in rows if p and 0 <= r < len(p.steps)]
        self._set_selection(ids, from_table=True)

    def _strip_selected(self, ids):
        self._set_selection(list(ids), from_strip=True)

    def _strip_moved(self, sid, t):
        p = self.current_profile()
        s = p.find(sid) if p else None
        if s is None:
            return
        s["t"] = max(0.0, min(MAX_TIME, t))
        p.resort()
        p.save()
        self.refresh_steps([sid] if sid in self.sel_ids else self.sel_ids)
        self._say(f"Paso movido al segundo {s['t']:.3f}.")

    def _load_edit_panel(self):
        steps = self._selected_steps()
        self._loading = True
        if len(steps) == 1:
            s = steps[0]
            self.ed_time.setValue(s["t"])
            if s["kind"] == "click":
                self.ed_button.setCurrentIndex(0 if s["button"] == "left" else 1)
                self.ed_x.setValue(s["x"])
                self.ed_y.setValue(s["y"])
                self.ed_dur_click.setValue(float(s.get("dur", 0) or 0))
                self.ctx.setCurrentIndex(1)
            elif s["kind"] == "key":
                self.ed_key_label.setText(key_name(s["code"]))
                self.ed_dur_key.setValue(float(s.get("dur", 0) or 0))
                self.ctx.setCurrentIndex(2)
            else:
                self.ed_text.setPlainText(s["text"])
                self.ctx.setCurrentIndex(3)
        elif len(steps) > 1:
            self.multi_label.setText(f"{len(steps)} pasos seleccionados. Puedes probarlos juntos o eliminarlos.")
            self.ctx.setCurrentIndex(0)
        self._fit_stack()
        self._loading = False

    def _fit_stack(self):
        """El panel ocupa solo la altura de la página visible (no la de la más alta)."""
        cur = self.ctx.currentIndex()
        for i in range(self.ctx.count()):
            wdg = self.ctx.widget(i)
            pol = wdg.sizePolicy()
            pol.setVerticalPolicy(QSizePolicy.Policy.Preferred if i == cur else QSizePolicy.Policy.Ignored)
            wdg.setSizePolicy(pol)
        self.ctx.updateGeometry()

    def _edit_changed(self, *_):
        if self._loading:
            return
        p, steps = self.current_profile(), self._selected_steps()
        if p is None or len(steps) != 1:
            return
        s = steps[0]
        s["t"] = round(self.ed_time.value(), 3)
        if s["kind"] == "click":
            s["button"] = self.ed_button.currentData()
            s["x"], s["y"] = self.ed_x.value(), self.ed_y.value()
            s["dur"] = round(self.ed_dur_click.value(), 3)
        elif s["kind"] == "key":
            s["dur"] = round(self.ed_dur_key.value(), 3)
        else:
            s["text"] = self.ed_text.toPlainText()
        p.resort()
        p.save()
        # se actualizan tabla y línea de tiempo sin tocar el panel (para no perder el foco al escribir)
        self._fill_table(p.steps)
        self.strip.set_steps(p.steps, self.sel_ids)
        self._update_summary()

    def _delete_steps(self):
        p, ids = self.current_profile(), self._selected_ids()
        if p is None or not ids:
            return
        p.steps = [s for s in p.steps if s["id"] not in set(ids)]
        p.save()
        self.refresh_steps([])
        self._say(f"{len(ids)} paso(s) eliminado(s).")

    def _duplicate(self):
        p, steps = self.current_profile(), self._selected_steps()
        if p is None or len(steps) != 1:
            return
        new = dict(steps[0])
        new["t"] = round(min(MAX_TIME, new["t"] + 0.5), 3)
        p.add(new)
        p.save()
        self.refresh_steps([new["id"]])

    # ================================================================ añadir pasos
    def _add_kind(self, kind):
        if self.state != "idle":
            return
        if kind == "click":
            self._start_pick(("new",))
        elif kind == "key":
            self._start_key(("new",))
        else:
            self._add_text()

    def _commit_new(self, step):
        p = self.current_profile()
        if p is None:
            self._say("Crea o selecciona un perfil primero.", True)
            return None
        step["t"] = p.default_time()
        p.add(step)
        p.save()
        self.refresh_steps([step["id"]])
        return step

    def _add_text(self):
        if self.current_profile() is None:
            self._say("Crea o selecciona un perfil primero.", True)
            return
        text, ok = QInputDialog.getMultiLineText(self, "Pegar texto", "Texto que se pegará:")
        if ok and text:
            self._commit_new({"kind": "text", "text": text})
            self._say("Paso de texto añadido.")

    def _cancel_current(self):
        if self.state == "picking":
            self._cancel_pick("Gotero cancelado.")
        elif self.state == "key":
            self._end_key()
            self._say("Captura de tecla cancelada.")

    def _start_key(self, target):
        if self.state == "key":
            self._end_key()
            return
        if self.state != "idle" or self.current_profile() is None:
            if self.current_profile() is None:
                self._say("Crea o selecciona un perfil primero.", True)
            return
        lis = getattr(self.win, "listener", None)
        if lis is None:
            return
        self.state, self.key_target = "key", target
        lis.capture_target = "step"
        if target[0] == "edit":
            self.btn_change_key.setText("Pulsa una tecla...")
        self._say("Pulsa la tecla que quieres usar (el botón «Cancelar» la descarta).")
        self._update_ui()

    def _end_key(self):
        lis = getattr(self.win, "listener", None)
        if lis is not None:
            lis.capture_target = None
        self.state, self.key_target = "idle", None
        self.btn_change_key.setText("Cambiar tecla")
        self._update_ui()

    def on_key_captured(self, code):
        if self.state != "key":
            return
        target = self.key_target
        self._end_key()
        if target and target[0] == "edit":
            p = self.current_profile()
            s = p.find(target[1]) if p else None
            if s:
                s["code"] = code
                p.save()
                self.refresh_steps([s["id"]])
        else:
            self._commit_new({"kind": "key", "code": code, "dur": 0.0})
        self._say(f"Tecla {key_name(code)} añadida.")

    def _change_key(self):
        steps = self._selected_steps()
        if len(steps) == 1 and steps[0]["kind"] == "key":
            self._start_key(("edit", steps[0]["id"]))

    # ================================================================ gotero
    def _recapture(self):
        steps = self._selected_steps()
        if len(steps) == 1 and steps[0]["kind"] == "click":
            self._start_pick(("edit", steps[0]["id"]))

    def _start_pick(self, target):
        if self.state == "picking":
            self._cancel_pick("Gotero cancelado.")
            return
        if self.state != "idle":
            return
        if self.current_profile() is None:
            self._say("Crea o selecciona un perfil primero.", True)
            return
        if not self._ready():
            return
        lis = getattr(self.win, "listener", None)
        if lis is None:
            return
        self.state, self.pick_target = "picking", target
        lis.motion = 0
        lis.track_motion = True
        lis.picking = True
        self.was_minimized = True
        self.win.showMinimized()
        self.pick_timer.start(30000)
        if shutil.which("notify-send"):
            try:
                subprocess.Popen(["notify-send", "-t", "6000", "AutoClicker · Gotero activo",
                                  f"Haz clic donde quieras capturar, o pulsa {key_name(self.win.macro_hotkey)} "
                                  f"para capturar sin hacer clic."],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass
        self._update_ui()

    def _restore_window(self):
        if self.was_minimized:
            self.was_minimized = False
            self.win.showNormal()
            self.win.raise_()
            self.win.activateWindow()

    def _cancel_pick(self, msg, error=False):
        lis = getattr(self.win, "listener", None)
        if lis is not None:
            lis.picking = False
            lis.track_motion = False
        self.pick_timer.stop()
        self.state, self.pick_target = "idle", None
        self._restore_window()
        self._say(msg, error)
        self._update_ui()

    def _pick_timeout(self):
        if self.state == "picking":
            self._cancel_pick("El gotero esperó 30 s sin recibir un clic. Revisa «Dispositivos...» en la "
                              "pestaña Macros (debe estar marcado tu ratón).", True)

    def on_picked(self, button, motion):
        """Llega desde el escucha cuando el usuario hizo clic (o pulsó la tecla de macros)."""
        if self.state != "picking":
            return
        self.pick_timer.stop()
        self.win.listener.picking = False
        threading.Thread(target=self._pick_worker, args=(button, motion), daemon=True).start()

    def _pick_worker(self, button, motion):
        try:
            info = self.probe.read()
            self.sig.pick.emit({"ok": True, "info": info, "button": button, "motion": motion,
                                "motion_after": getattr(self.win.listener, "motion", 0)})
        except ProbeError as exc:
            self.sig.pick.emit({"ok": False, "error": str(exc)})

    def _pick_done(self, res):
        if self.state != "picking":
            return
        lis = self.win.listener
        lis.track_motion = False
        target = self.pick_target
        self.state, self.pick_target = "idle", None
        self._restore_window()
        if not res["ok"]:
            self._say(res["error"], True)
            self._update_ui()
            return
        if res["motion_after"] != res["motion"]:
            self._say("Moviste el ratón mientras se leía la posición. Vuelve a intentarlo sin moverlo.", True)
            self._update_ui()
            return
        info, p = res["info"], self.current_profile()
        x, y, button = info["x"], info["y"], res["button"]
        canvas = canvas_of(info)
        self.canvas_now = canvas
        if p.canvas is None:
            p.canvas = canvas
        if target and target[0] == "edit":
            s = p.find(target[1])
            if s:
                s["x"], s["y"] = x, y
                s["button"] = button
                p.save()
                self.refresh_steps([s["id"]])
        else:
            self._commit_new({"kind": "click", "x": x, "y": y, "button": button, "dur": 0.0})
        self._set_canvas_state(p)
        self._say(f"Coordenada capturada: ({x}, {y}). Puedes cambiar el botón o el segundo en la barra de controles.")

    # ================================================================ lienzo
    def check_canvas(self):
        if not self.probe.available():
            self.canvas_state, self.canvas_error = "unknown", self.probe.missing_hint()
            self._update_canvas_label()
            return
        self.canvas_state = "checking"
        self._update_canvas_label()
        threading.Thread(target=self._canvas_worker, daemon=True).start()

    def _canvas_worker(self):
        try:
            self.sig.canvas.emit({"ok": True, "info": self.probe.read()})
        except ProbeError as exc:
            self.sig.canvas.emit({"ok": False, "error": str(exc)})

    def _canvas_done(self, res):
        p = self.current_profile()
        if res["ok"]:
            self.canvas_now = canvas_of(res["info"])
            self.canvas_error = ""
            self._set_canvas_state(p)
        else:
            self.canvas_state, self.canvas_error = "unknown", res["error"]
            self._update_canvas_label()
        self._update_ui()

    def _set_canvas_state(self, p):
        if p is None or self.canvas_now is None:
            self.canvas_state = "unknown"
        elif p.canvas is None:
            self.canvas_state = "nocanvas"
        elif canvas_matches(p.canvas, self.canvas_now):
            self.canvas_state = "ok"
        else:
            self.canvas_state = "mismatch"
        self._update_canvas_label()
        self._update_ui()

    def _update_canvas_label(self):
        p, now, st = self.current_profile(), self.canvas_now, self.canvas_state
        self.btn_canvas_use.setVisible(False)
        css = "color: gray;"
        if p is None:
            text = ""
        elif st == "checking":
            text = "Leyendo el lienzo actual desde KWin..."
        elif st == "unknown":
            text = f"No se pudo leer el lienzo actual: {self.canvas_error or 'sin datos'}"
        elif st == "nocanvas":
            text = (f"Este perfil aún no guarda su lienzo; se guardará al capturar la primera "
                    f"coordenada. Lienzo actual: {canvas_text(now)}.")
        elif st == "ok":
            text = f"Lienzo del perfil: {canvas_text(p.canvas)} · coincide con el actual."
        else:
            text = (f"Este perfil se creó para un lienzo de {canvas_text(p.canvas)} y ahora tu escritorio es de "
                    f"{canvas_text(now)}. Las coordenadas guardadas apuntan a posiciones de pantalla distintas, "
                    f"por eso los clics caerían en otro lugar y el perfil no se reproduce. Vuelve a capturar las "
                    f"coordenadas con el gotero, o pulsa el botón de abajo si ya comprobaste que siguen siendo correctas.")
            css = "color: #d9534f;"
        mismatch = st == "mismatch" and p is not None
        self.btn_canvas_use.setVisible(mismatch)
        self.btn_canvas_use2.setVisible(mismatch)
        self.canvas_label.setText(text)
        self.canvas_label.setStyleSheet(css)
        # en el compositor solo se muestra el aviso cuando hay un problema
        self.canvas_banner.setVisible(mismatch or (st == "unknown" and p is not None and bool(self.canvas_error)))
        self.canvas_banner.setText(text)
        self.canvas_banner.setStyleSheet(css)

    def _use_current_canvas(self):
        p = self.current_profile()
        if p is not None and self.canvas_now is not None:
            p.canvas = dict(self.canvas_now)
            p.save()
            self._set_canvas_state(p)
            self._say("Lienzo del perfil actualizado al actual.")

    # ================================================================ calibración
    def _show_calibration(self):
        pc = self.win.cfg.get("pointer")
        if not pc:
            self.calib_label.setText("Sin calibrar: se calibrará solo la primera vez que reproduzcas un clic.")
            return
        m = "dispositivo absoluto (instantáneo)" if pc.get("method") == "abs" else "corrección con lectura de KWin"
        extra = f" · lectura del cursor ≈ {pc['read_ms']:.0f} ms" if pc.get("read_ms") else ""
        self.calib_label.setText(f"Método: {m}{extra}.")

    def calibrate(self):
        if self.state != "idle" or not self._ready():
            return
        self.state = "calibrating"
        self.btn_calibrate.setText("Calibrando...")
        self._say("Calibrando: el cursor se moverá por la pantalla unos segundos. No toques el ratón.")
        self._update_ui()
        ptr = self._pointer()
        ptr.method = "auto"
        threading.Thread(target=self._calib_worker, args=(ptr,), daemon=True).start()

    def _calib_worker(self, ptr):
        try:
            self.sig.calib.emit({"ok": True, "report": ptr.calibrate()})
        except Exception as exc:
            self.sig.calib.emit({"ok": False, "error": str(exc)})

    def _calib_done(self, res):
        if self.state == "calibrating":
            self.state = "idle"
            self.btn_calibrate.setText("Calibrar cursor")
        if res["ok"]:
            self._save_calibration(res["report"])
            r = res["report"]
            parts = []
            if r.get("abs") is not None:
                parts.append(f"dispositivo absoluto: error máx. {r['abs']} px")
            elif r.get("abs_error"):
                parts.append(f"dispositivo absoluto no disponible ({r['abs_error']})")
            if r.get("loop") is not None:
                parts.append(f"corrección con KWin: error máx. {r['loop']} px")
            if self.state != "playing":
                self._say("Calibración lista · " + " · ".join(parts) + f" · usando: {r['method']}.")
        else:
            self._say(f"No se pudo calibrar: {res['error']}", True)
        self._show_calibration()
        self._update_ui()

    def _save_calibration(self, report):
        self.win.cfg["pointer"] = {"method": report["method"], "read_ms": report.get("read_ms"),
                                   "gain_coarse": report.get("gain_coarse"), "gain_fine": report.get("gain_fine")}
        save_config(self.win.cfg)

    # ================================================================ reproducir / probar
    def toggle_play(self, from_button=False):
        if self.state == "playing":
            self.stop_play()
            return
        if self.state != "idle":
            return
        p = self.current_profile()
        if p is None or not p.steps:
            self._say("Añade pasos al perfil para reproducirlo.", True)
            return
        self._start_player(p.sorted_steps(), p.opts, test=False, from_button=from_button)

    def test_selection(self):
        steps = sorted(self._selected_steps(), key=lambda s: s["t"])
        if not steps:
            self._say("Selecciona uno o varios pasos para probarlos.", True)
            return
        self._start_player(steps, {"loop": False, "repeats": 1, "pause_ms": 0}, test=True)

    def test_from(self):
        p, sel = self.current_profile(), sorted(self._selected_steps(), key=lambda s: s["t"])
        if p is None or not sel:
            self._say("Selecciona el paso desde el que quieres probar.", True)
            return
        steps = [s for s in p.sorted_steps() if s["t"] >= sel[0]["t"]]
        self._start_player(steps, {"loop": False, "repeats": 1, "pause_ms": 0}, test=True)

    def _start_player(self, steps, opts, test, from_button=False):
        if self.state != "idle":
            return
        needs_cursor = any(s["kind"] == "click" for s in steps)
        if not self._ready(need_probe=needs_cursor):
            return
        if self.canvas_state == "mismatch":
            self._say("Este perfil se creó para otro lienzo (ver aviso), así que los clics caerían en "
                      "otro lugar. Vuelve a capturar las coordenadas o usa el lienzo actual.", True)
            return
        delay = 0.0
        if test or from_button:
            self.was_minimized = True
            self.win.showMinimized()
            delay = self.TEST_DELAY
        self.player = PrecisePlayer(self.win.out, self._pointer(), steps, opts, delay,
                                    self.sig.finished.emit, on_calibrated=self.sig.emit_report,
                                    clipboard=self.clipboard)
        self.state = "playing"
        self.player.start()
        name = key_name(self.win.macro_hotkey)
        self._say(("Probando" if test else "Reproduciendo") + f"... pulsa {name} para detener.")
        self._update_ui()

    def stop_play(self):
        if self.player is not None:
            self.player.stop()
        self.player = None
        self.state = "idle"
        self._restore_window()
        self._say("Detenido.")
        self._update_ui()

    def _player_done(self, res):
        if res["player"] is not self.player:
            return
        self.player = None
        self.state = "idle"
        self._restore_window()
        st = res["stats"]
        if res["error"]:
            self._say(res["error"], True)
        elif res["stopped"]:
            self._say("Detenido.")
        else:
            msg = f"Terminado · {st['steps']} paso(s) ejecutados · retraso máx. {st['max_slip'] * 1000:.0f} ms"
            if st["pos_err"]:
                msg += f" · error de posición máx. {max(st['pos_err']):.0f} px"
            self._say(msg + ".")
        self._update_ui()

    # ================================================================ interfaz
    def _update_ui(self):
        p, st = self.current_profile(), self.state
        idle = st == "idle"
        has = p is not None
        sel = self._selected_steps()
        n = len(sel)
        # pantalla de perfiles
        self.btn_new.setEnabled(idle)
        for b in (self.btn_rename, self.btn_delete_profile, self.btn_open):
            b.setEnabled(idle and has)
        self.plist.setEnabled(idle)
        self.btn_calibrate.setEnabled(idle)
        # compositor
        self.btn_back.setEnabled(idle)
        self.btn_add.setEnabled(has and idle)
        self.btn_cancel.setVisible(st in ("picking", "key"))
        self.hint_label.setVisible(n == 0 and st not in ("picking", "key"))
        self.sel_box.setVisible(n > 0)
        self.sel_box.setEnabled(idle or st == "key")
        self.time_row.setVisible(n == 1)
        self.btn_recapture.setVisible(n == 1 and sel[0]["kind"] == "click")
        self.btn_recapture.setEnabled(idle)
        self.btn_dup.setEnabled(idle and n == 1)
        self.btn_del.setEnabled(idle and n > 0)
        self.btn_test_sel.setEnabled(idle and n > 0)
        self.btn_test_from.setEnabled(idle and n > 0)
        self.opt_mode.setEnabled(idle and has)
        self.opt_pause.setEnabled(idle and has)
        self.opt_repeats.setEnabled(idle and has and self.opt_mode.currentData() == "count")
        name = key_name(self.win.macro_hotkey)
        label = f"Detener ({name})" if st == "playing" else f"Reproducir ({name})"
        can = has and bool(p.steps) and st in ("idle", "playing")
        for b in (self.btn_play, self.btn_play_list):
            b.setText(label)
            b.setEnabled(can)

    def shutdown(self):
        if self.player:
            self.player.stop()
        lis = getattr(self.win, "listener", None)
        if lis is not None:
            lis.picking = False
            lis.track_motion = False


# ---------------------------------------------------------------- tema (modo, acento, texto)
DEFAULT_ACCENT = "#3b82f6"
ACCENTS = [("Azul", "#3b82f6"), ("Turquesa", "#14b8a6"), ("Verde", "#22a06b"),
           ("Naranja", "#f97316"), ("Rojo", "#ef4444"), ("Rosa", "#ec4899"),
           ("Morado", "#8b5cf6")]


def normalize_theme(raw):
    """Valida la configuración del tema guardada en disco."""
    t = {"mode": "system", "accent": None, "font_pt": 0}
    if isinstance(raw, dict):
        if raw.get("mode") in ("system", "light", "dark"):
            t["mode"] = raw["mode"]
        acc = raw.get("accent")
        if isinstance(acc, str) and QColor(acc).isValid():
            t["accent"] = QColor(acc).name()
        fp = raw.get("font_pt")
        if isinstance(fp, int) and 0 <= fp <= 24:
            t["font_pt"] = fp
    return t


def _tokens(dark):
    if dark:
        return dict(window="#1e2025", base="#292c34", alt="#2e3139", text="#e8eaed",
                    button="#32363e", border="#4a4f5a", disabled="#7b808a",
                    tip="#32363e", tiptext="#e8eaed")
    return dict(window="#f4f5f7", base="#ffffff", alt="#eef0f3", text="#1d2024",
                button="#e6e8ec", border="#c9cdd4", disabled="#9aa0a9",
                tip="#ffffdc", tiptext="#1d2024")


def _on_accent(accent):
    """Texto legible sobre el color de acento."""
    lum = 0.299 * accent.red() + 0.587 * accent.green() + 0.114 * accent.blue()
    return QColor("#ffffff") if lum < 165 else QColor("#111111")


def build_palette(dark, accent):
    t = _tokens(dark)
    R, G = QPalette.ColorRole, QPalette.ColorGroup
    p = QPalette()
    for role, col in [
        (R.Window, t["window"]), (R.WindowText, t["text"]), (R.Base, t["base"]),
        (R.AlternateBase, t["alt"]), (R.Text, t["text"]), (R.Button, t["button"]),
        (R.ButtonText, t["text"]), (R.ToolTipBase, t["tip"]),
        (R.ToolTipText, t["tiptext"]), (R.PlaceholderText, t["disabled"]),
        (R.BrightText, "#ffffff"),
    ]:
        p.setColor(role, QColor(col))
    p.setColor(R.Highlight, accent)
    p.setColor(R.HighlightedText, _on_accent(accent))
    p.setColor(R.Link, accent)
    p.setColor(R.LinkVisited, accent.darker(130))
    for role in (R.WindowText, R.Text, R.ButtonText):
        p.setColor(G.Disabled, role, QColor(t["disabled"]))
    p.setColor(G.Disabled, R.Highlight, QColor(t["border"]))
    return p


def build_qss(dark, accent):
    t = _tokens(dark)
    a = accent.name()
    on = _on_accent(accent).name()
    pressed = QColor(t["button"]).darker(115).name()
    return f"""
QPushButton {{ background: {t['button']}; border: 1px solid {t['border']};
               border-radius: 6px; padding: 6px 14px; }}
QPushButton:hover {{ border-color: {a}; }}
QPushButton:pressed {{ background: {pressed}; }}
QToolButton {{ background: {t['button']}; border: 1px solid {t['border']}; border-radius: 6px;
               padding: 5px 26px 5px 14px; }}
QToolButton:hover {{ border-color: {a}; }}
QToolButton:disabled {{ color: {t['disabled']}; background: {t['window']}; }}
QPushButton:disabled {{ color: {t['disabled']}; background: {t['window']}; }}
QTabWidget::pane {{ border: 1px solid {t['border']}; border-radius: 8px; top: -1px; }}
QTabBar::tab {{ background: {t['button']}; border: 1px solid {t['border']}; border-bottom: none;
                border-top-left-radius: 6px; border-top-right-radius: 6px;
                padding: 7px 18px; margin-right: 2px; }}
QTabBar::tab:selected {{ background: {t['window']}; border-bottom: 2px solid {a}; }}
QTabBar::tab:hover:!selected {{ border-color: {a}; }}
QListWidget {{ border: 1px solid {t['border']}; border-radius: 6px; padding: 2px; }}
QListWidget::item {{ padding: 4px 6px; border-radius: 4px; }}
QListWidget::item:selected {{ background: {a}; color: {on}; }}
QToolTip {{ background: {t['tip']}; color: {t['tiptext']}; border: 1px solid {t['border']}; }}
"""


class ThemeManager:
    """Aplica modo claro/oscuro/sistema, color de acento y tamaño de texto a toda la app."""

    def __init__(self, app):
        self.app = app
        self.base_style = app.style().objectName()
        self.base_palette = QPalette(app.palette())
        self.base_font = QFont(app.font())

    def _set_style(self, name):
        if self.app.style().objectName().lower() != name.lower():
            self.app.setStyle(name)

    def apply(self, mode="system", accent=None, font_pt=0):
        app = self.app
        font = QFont(self.base_font)
        if font_pt:
            font.setPointSize(max(7, font_pt))
        app.setFont(font)
        if mode == "system":
            self._set_style(self.base_style)
            pal = QPalette(self.base_palette)
            if accent:
                col = QColor(accent)
                pal.setColor(QPalette.ColorRole.Highlight, col)
                pal.setColor(QPalette.ColorRole.HighlightedText, _on_accent(col))
            app.setPalette(pal)
            app.setStyleSheet("")
        else:
            self._set_style("Fusion")
            col = QColor(accent or DEFAULT_ACCENT)
            dark = mode == "dark"
            app.setPalette(build_palette(dark, col))
            app.setStyleSheet(build_qss(dark, col))


class MainWindow(QWidget):
    def __init__(self, theme=None):
        super().__init__()
        self.setWindowTitle("AutoClicker")
        self.setMinimumWidth(500)

        # --- estado autoclicker
        self.worker = None
        self.capturing = None        # None | "ac" | "macro"
        self.cfg = load_config()
        self.theme = theme or ThemeManager(QApplication.instance())
        self.theme_cfg = normalize_theme(self.cfg.get("theme"))
        self._loading_theme = False
        self.hotkey = valid_key(self.cfg.get("hotkey"), DEFAULT_HOTKEY)
        self.macro_hotkey = valid_key(self.cfg.get("macro_hotkey"), DEFAULT_MACRO_HOTKEY)
        if self.macro_hotkey == self.hotkey:
            self.macro_hotkey = DEFAULT_MACRO_HOTKEY if self.hotkey != DEFAULT_MACRO_HOTKEY else e.KEY_F8

        def as_set(value):
            return set(value) if isinstance(value, list) else None

        # --- estado macros
        self.macros = load_macros()
        self.macro_state = "idle"    # idle | armed | recording | playing
        self.recorder = None
        self.rec_macro = None
        self.player = None
        self._loading_opts = False
        self.macro_mode = "recorded"   # qué perfil reproduce la tecla de macros: recorded | precise

        self.bridge = Bridge()
        self.bridge.toggle.connect(self._hotkey_pressed)
        self.bridge.macro_toggle.connect(self._macro_hotkey_pressed)
        self.bridge.picked.connect(self._on_picked)
        self.bridge.captured.connect(self._hotkey_captured)
        self.bridge.finished.connect(self._worker_finished)
        self.bridge.macro_finished.connect(self._player_finished)
        self.bridge.problem.connect(self._show_problem)
        self.bridge.info.connect(self._show_info)

        try:
            self.out = Output()
            init_error = None
        except Exception as exc:  # incluye UInputError de evdev (no es un OSError)
            self.out = None
            init_error = (
                f"No se pudo abrir /dev/uinput ({exc}). "
                "Ejecuta instalar.sh y reinicia el equipo."
            )

        self._build_ui()
        if init_error:
            self._show_problem(init_error)
            self.button.setEnabled(False)
            self._macro_say(init_error, error=True)

        self.listener = HotkeyListener(
            self.bridge, self.hotkey, self.macro_hotkey,
            as_set(self.cfg.get("devices")), as_set(self.cfg.get("macro_devices")),
        )
        self.listener.start()

        self._refresh_macro_list(self.cfg.get("last_macro"))

    # ================================================================ construcción UI
    def _build_ui(self):
        self.tabs = QTabWidget()
        self.macro_tab = self._build_macro_tab()
        self.precise = PreciseEditor(self)
        self.tabs.addTab(self._build_ac_tab(), "AutoClicker")
        self.tabs.addTab(self.macro_tab, "Macros")
        self.tabs.addTab(self.precise, "Macro precisa")
        self.tabs.addTab(self._build_theme_tab(), "Diseño")
        self.tabs.currentChanged.connect(self._tab_changed)

        self.warn = QLabel()
        self.warn.setWordWrap(True)
        self.warn.setStyleSheet("color: #d9534f;")
        self.warn.setVisible(False)

        lay = QVBoxLayout(self)
        lay.addWidget(self.tabs)
        lay.addWidget(self.warn)

        self._refresh_texts()

    def _build_ac_tab(self):
        w = QWidget()
        form = QFormLayout()

        self.action = QComboBox()
        self.action.addItem("Clic izquierdo", "left")
        self.action.addItem("Clic derecho", "right")
        self.action.addItem("Tecla", "key")
        self.action.currentIndexChanged.connect(self._action_changed)
        form.addRow("Acción:", self.action)

        self.key = QComboBox()
        self.key.addItems(list(KEYS.keys()))
        self.key.setEnabled(False)
        form.addRow("Tecla a pulsar:", self.key)

        self.minutes = QSpinBox(); self.minutes.setRange(0, 999)
        self.minutes.setSuffix(" min")
        self.seconds = QSpinBox(); self.seconds.setRange(0, 59)
        self.seconds.setSuffix(" s")
        self.millis = QSpinBox(); self.millis.setRange(0, 999)
        self.millis.setSuffix(" ms"); self.millis.setValue(100)
        row = QHBoxLayout()
        for sp in (self.minutes, self.seconds, self.millis):
            row.addWidget(sp)
        form.addRow("Intervalo:", row)

        self.repeats = QSpinBox()
        self.repeats.setRange(0, 10_000_000)
        self.repeats.setSpecialValueText("Infinito")
        form.addRow("Repeticiones:", self.repeats)

        self.hotkey_label = QLabel()
        self.hotkey_label.setStyleSheet("font-weight: bold;")
        self.hotkey_button = QPushButton("Cambiar")
        self.hotkey_button.clicked.connect(lambda: self._toggle_capture("ac"))
        hk_row = QHBoxLayout()
        hk_row.addWidget(self.hotkey_label)
        hk_row.addStretch()
        hk_row.addWidget(self.hotkey_button)
        form.addRow("Tecla interruptor:", hk_row)

        self.button = QPushButton()
        self.button.setMinimumHeight(48)
        self.button.clicked.connect(lambda: self.toggle(True))

        self.status = QLabel()
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status.setWordWrap(True)

        self.devices = QLabel("Buscando teclados...")
        self.devices.setWordWrap(True)
        self.devices.setStyleSheet("color: gray;")
        self.devices_button = QPushButton("Dispositivos...")
        self.devices_button.clicked.connect(lambda: self._open_devices("ac"))
        dev_row = QHBoxLayout()
        dev_row.addWidget(self.devices, 1)
        dev_row.addWidget(self.devices_button)

        hint = QLabel(
            "Los cambios se aplican al iniciar. Si inicias con el botón, hay 2 s de "
            "margen para mover el ratón. La tecla interruptor también llega a la app "
            "en foco, elige una que no haga nada."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")

        lay = QVBoxLayout(w)
        lay.addLayout(form)
        lay.addWidget(self.button)
        lay.addWidget(self.status)
        lay.addLayout(dev_row)
        lay.addWidget(hint)
        return w

    def _build_macro_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)

        lay.addWidget(QLabel("Perfiles de macro:"))
        self.macro_list = QListWidget()
        self.macro_list.setMinimumHeight(100)
        self.macro_list.currentRowChanged.connect(self._macro_selection_changed)
        lay.addWidget(self.macro_list)

        row = QHBoxLayout()
        self.btn_new = QPushButton("Nuevo perfil")
        self.btn_new.clicked.connect(self._new_macro)
        self.btn_rename = QPushButton("Renombrar")
        self.btn_rename.clicked.connect(self._rename_macro)
        self.btn_delete = QPushButton("Eliminar")
        self.btn_delete.clicked.connect(self._delete_macro)
        for b in (self.btn_new, self.btn_rename, self.btn_delete):
            row.addWidget(b)
        lay.addLayout(row)

        self.macro_summary = QLabel()
        self.macro_summary.setWordWrap(True)
        self.macro_summary.setStyleSheet("color: gray;")
        lay.addWidget(self.macro_summary)

        form = QFormLayout()
        self.opt_mode = QComboBox()
        self.opt_mode.addItem("Bucle (hasta pulsar la tecla de macros)", "loop")
        self.opt_mode.addItem("Repetir un número de veces", "count")
        form.addRow("Ejecución:", self.opt_mode)

        self.opt_repeats = QSpinBox()
        self.opt_repeats.setRange(1, 1_000_000)
        self.opt_repeats.setSuffix(" veces")
        self.opt_repeats.setValue(1)
        form.addRow("Repetir:", self.opt_repeats)

        self.opt_speed = QDoubleSpinBox()
        self.opt_speed.setRange(0.1, 10.0)
        self.opt_speed.setSingleStep(0.1)
        self.opt_speed.setDecimals(1)
        self.opt_speed.setSuffix(" ×")
        self.opt_speed.setValue(1.0)
        form.addRow("Velocidad:", self.opt_speed)

        self.opt_pause = QSpinBox()
        self.opt_pause.setRange(0, 600_000)
        self.opt_pause.setSingleStep(100)
        self.opt_pause.setSuffix(" ms")
        form.addRow("Pausa entre repeticiones:", self.opt_pause)
        lay.addLayout(form)

        self.opt_anchor = QCheckBox("Anclar el cursor a la esquina superior izquierda")
        self.opt_anchor.setToolTip(
            "Al empezar a grabar y al reproducir, el cursor salta a la esquina superior "
            "izquierda. Así los movimientos relativos se repiten con exactitud.\n"
            "Si lo cambias en un perfil ya grabado, vuelve a grabarlo."
        )
        lay.addWidget(self.opt_anchor)

        for sp in (self.opt_repeats, self.opt_speed, self.opt_pause):
            sp.valueChanged.connect(self._save_opts)
        self.opt_mode.currentIndexChanged.connect(self._save_opts)
        self.opt_anchor.toggled.connect(self._save_opts)

        act = QHBoxLayout()
        self.rec_button = QPushButton("Grabar")
        self.rec_button.setMinimumHeight(40)
        self.rec_button.clicked.connect(self._record_button)
        self.play_button = QPushButton()
        self.play_button.setMinimumHeight(40)
        self.play_button.clicked.connect(lambda: self._macro_toggle_from(True))
        act.addWidget(self.rec_button)
        act.addWidget(self.play_button)
        lay.addLayout(act)

        self.macro_status = QLabel()
        self.macro_status.setWordWrap(True)
        self.macro_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.macro_status)

        hk = QFormLayout()
        self.macro_hotkey_label = QLabel()
        self.macro_hotkey_label.setStyleSheet("font-weight: bold;")
        self.macro_hotkey_button = QPushButton("Cambiar")
        self.macro_hotkey_button.clicked.connect(lambda: self._toggle_capture("macro"))
        hk_row = QHBoxLayout()
        hk_row.addWidget(self.macro_hotkey_label)
        hk_row.addStretch()
        hk_row.addWidget(self.macro_hotkey_button)
        hk.addRow("Tecla interruptor de macros:", hk_row)
        lay.addLayout(hk)

        self.macro_devices = QLabel("Buscando dispositivos...")
        self.macro_devices.setWordWrap(True)
        self.macro_devices.setStyleSheet("color: gray;")
        self.macro_devices_button = QPushButton("Dispositivos...")
        self.macro_devices_button.clicked.connect(lambda: self._open_devices("macro"))
        dev_row = QHBoxLayout()
        dev_row.addWidget(self.macro_devices, 1)
        dev_row.addWidget(self.macro_devices_button)
        lay.addLayout(dev_row)

        hint = QLabel(
            "Grabar: pulsa «Grabar», ve a donde quieras grabar y pulsa la tecla de macros "
            "para empezar; púlsala de nuevo para terminar. Si activas el autoclicker "
            "mientras grabas, su configuración queda guardada en la macro. El ratón se "
            "graba en movimientos relativos."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        lay.addWidget(hint)
        return w

    # ================================================================ textos AutoClicker
    def _refresh_texts(self):
        name = key_name(self.hotkey)
        self.hotkey_label.setText(name)
        if self.is_running():
            self.button.setText(f"Detener ({name})")
            self.status.setText(f"En marcha. Pulsa {name} para detener.")
        else:
            self.button.setText(f"Iniciar ({name})")
            self.status.setText(f"Detenido. Pulsa {name} para iniciar.")
        self.status.setStyleSheet("")
        self.macro_hotkey_label.setText(key_name(self.macro_hotkey))

    @pyqtSlot(str, str, int)
    def _show_info(self, ac_msg, macro_msg, denied_keyboards):
        self.devices.setText(ac_msg)
        self.macro_devices.setText(macro_msg)
        if denied_keyboards > 0:
            if input_group_missing():
                self.warn.setText(
                    "Tu sesión no tiene el grupo 'input' activo, por eso no se pueden "
                    "leer todos los dispositivos. Reinicia el equipo o abre la app con: "
                    "sg input -c \"python3 autoclicker.py\""
                )
            else:
                self.warn.setText(
                    "Hay dispositivos sin permiso de lectura aunque tu sesión tiene el "
                    "grupo 'input'. Revisa: ls -l /dev/input/event*"
                )
            self.warn.setVisible(True)
        else:
            self.warn.setVisible(False)

    @pyqtSlot(str)
    def _show_problem(self, msg):
        self.status.setText(msg)
        self.status.setStyleSheet("color: #d9534f;")

    # ================================================================ dispositivos
    def _open_devices(self, target):
        dlg = DevicesDialog(self, self.listener, self.bridge, target)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            names = dlg.selected_names()
            if target == "ac":
                self.listener.selected = names
                self.cfg["devices"] = sorted(names)
            else:
                self.listener.macro_selected = names
                self.cfg["macro_devices"] = sorted(names)
            save_config(self.cfg)
            self.listener.report(force=True)

    # ================================================================ diseño (tema)
    def _build_theme_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        form = QFormLayout()

        # modo
        self.mode_buttons = {}
        group = QButtonGroup(self)
        row = QHBoxLayout()
        for key, label in (("system", "Sistema"), ("light", "Claro"), ("dark", "Oscuro")):
            rb = QRadioButton(label)
            group.addButton(rb)
            rb.toggled.connect(lambda on, k=key: on and self._theme_set(mode=k))
            self.mode_buttons[key] = rb
            row.addWidget(rb)
        row.addStretch()
        form.addRow("Modo:", row)

        # color de acento
        self.swatches = []
        sw = QHBoxLayout()
        for name, hexcol in ACCENTS:
            b = QPushButton()
            b.setFixedSize(28, 28)
            b.setToolTip(name)
            b.clicked.connect(lambda _=False, h=hexcol: self._theme_set(accent=h))
            self.swatches.append((hexcol, b))
            sw.addWidget(b)
        self.btn_accent_custom = QPushButton("Otro color...")
        self.btn_accent_custom.clicked.connect(self._pick_accent)
        self.btn_accent_default = QPushButton("Por defecto")
        self.btn_accent_default.clicked.connect(lambda: self._theme_set(accent=None))
        sw.addStretch()
        sw_box = QVBoxLayout()
        sw_box.addLayout(sw)
        btn_row = QHBoxLayout()
        btn_row.addWidget(self.btn_accent_custom)
        btn_row.addWidget(self.btn_accent_default)
        btn_row.addStretch()
        sw_box.addLayout(btn_row)
        form.addRow("Color de acento:", sw_box)

        # tamaño del texto
        self.font_spin = QSpinBox()
        self.font_spin.setRange(0, 24)
        self.font_spin.setSpecialValueText("Automático")
        self.font_spin.setSuffix(" pt")
        self.font_spin.valueChanged.connect(lambda v: self._theme_set(font_pt=v))
        form.addRow("Tamaño del texto:", self.font_spin)
        lay.addLayout(form)

        reset = QPushButton("Restablecer diseño")
        reset.clicked.connect(self._theme_reset)
        row2 = QHBoxLayout()
        row2.addWidget(reset)
        row2.addStretch()
        lay.addLayout(row2)

        hint = QLabel(
            "Los cambios se aplican al instante y se guardan. «Sistema» usa el tema "
            "de tu escritorio; «Claro» y «Oscuro» lo fuerzan sin importar el sistema. "
            "En modo «Sistema» el color de acento solo cambia las selecciones."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        lay.addWidget(hint)
        lay.addStretch()
        self._refresh_theme_controls()
        return w

    def _refresh_theme_controls(self):
        self._loading_theme = True
        self.mode_buttons[self.theme_cfg["mode"]].setChecked(True)
        self.font_spin.setValue(self.theme_cfg["font_pt"])
        cur = (self.theme_cfg["accent"] or "").lower()
        for hexcol, b in self.swatches:
            border = "3px solid palette(text)" if hexcol.lower() == cur else "2px solid transparent"
            b.setStyleSheet(f"QPushButton {{ background: {hexcol}; border: {border}; "
                            f"border-radius: 14px; padding: 0; }}")
        self._loading_theme = False

    def _theme_set(self, **changes):
        if self._loading_theme:
            return
        self.theme_cfg.update(changes)
        self.theme.apply(**self.theme_cfg)
        self.cfg["theme"] = dict(self.theme_cfg)
        save_config(self.cfg)
        self._refresh_theme_controls()

    def _pick_accent(self):
        start = QColor(self.theme_cfg["accent"] or DEFAULT_ACCENT)
        col = QColorDialog.getColor(start, self, "Color de acento")
        if col.isValid():
            self._theme_set(accent=col.name())

    def _theme_reset(self):
        self._theme_set(mode="system", accent=None, font_pt=0)

    # ================================================================ capturar tecla interruptor
    def _toggle_capture(self, target):
        if self.capturing:
            self._end_capture()
            return
        self.capturing = target
        self.listener.capture_target = target
        if target == "ac":
            self.hotkey_button.setText("Cancelar")
            self.hotkey_label.setText("Pulsa una tecla...")
            self.macro_hotkey_button.setEnabled(False)
            self.status.setText("Pulsa la tecla que quieres usar como interruptor.")
            self.status.setStyleSheet("")
        else:
            self.macro_hotkey_button.setText("Cancelar")
            self.macro_hotkey_label.setText("Pulsa una tecla...")
            self.hotkey_button.setEnabled(False)
            self._macro_say("Pulsa la tecla que quieres usar como interruptor de macros.")

    def _end_capture(self):
        self.capturing = None
        self.listener.capture_target = None
        self.hotkey_button.setText("Cambiar")
        self.hotkey_button.setEnabled(True)
        self.macro_hotkey_button.setText("Cambiar")
        self._refresh_texts()
        self._update_macro_ui()
        self._macro_say_default()

    @pyqtSlot(str, int)
    def _on_picked(self, button, motion):
        self.precise.on_picked(button, motion)

    def _tab_changed(self, idx):
        """La tecla de macros reproduce el perfil de la última pestaña de macros que abriste."""
        if self.macro_state != "idle":
            return
        w = self.tabs.widget(idx)
        if w is self.precise:
            self.macro_mode = "precise"
            self.precise.check_canvas()
        elif w is self.macro_tab:
            self.macro_mode = "recorded"

    @pyqtSlot(str, int)
    def _hotkey_captured(self, target, code):
        if target == "step":
            self.precise.on_key_captured(code)
            return
        other = self.macro_hotkey if target == "ac" else self.hotkey
        if code == other:
            self._end_capture()
            msg = (f"{key_name(code)} ya es el interruptor de "
                   f"{'las macros' if target == 'ac' else 'el autoclicker'}. Elige otra tecla.")
            if target == "ac":
                self._show_problem(msg)
            else:
                self._macro_say(msg, error=True)
            return
        if target == "ac":
            self.hotkey = code
            self.listener.hotkey = code
            self.cfg["hotkey"] = code
        else:
            self.macro_hotkey = code
            self.listener.macro_hotkey = code
            self.cfg["macro_hotkey"] = code
        save_config(self.cfg)
        self._end_capture()

    # ================================================================ AutoClicker: lógica
    @pyqtSlot()
    def _hotkey_pressed(self):
        self.toggle(False)

    def _action_changed(self):
        self.key.setEnabled(self.action.currentData() == "key")

    def _interval(self):
        ms = (self.minutes.value() * 60 + self.seconds.value()) * 1000 + self.millis.value()
        return max(ms, 1) / 1000.0

    def is_running(self):
        return self.worker is not None and self.worker.is_alive()

    def toggle(self, from_button=False):
        if self.out is None:
            return
        if self.is_running():
            self.stop()
        else:
            self.start(delay=2.0 if from_button else 0.0)

    def start(self, delay=0.0):
        action = self.action.currentData()
        key_code = KEYS[self.key.currentText()]
        interval = self._interval()
        repeats = self.repeats.value()
        self.worker = ClickWorker(
            out=self.out, action=action, key_code=key_code, interval=interval,
            repeats=repeats, delay=delay, on_done=self.bridge.finished.emit,
        )
        self.worker.start()
        self._set_running(True)
        # si se está grabando una macro, el autoclicker queda en la línea de tiempo
        if self.macro_state == "recording" and self.recorder is not None:
            self.recorder.add_ac("as", {
                "action": action, "key": key_code, "interval": interval,
                "repeats": repeats, "delay": delay,
            })

    def stop(self):
        if self.worker:
            self.worker.stop()
        self._set_running(False)
        self._record_ac_stop()

    def _record_ac_stop(self):
        if self.macro_state == "recording" and self.recorder is not None:
            self.recorder.add_ac("ax")

    def _worker_finished(self, worker):
        if worker is self.worker:  # ignorar hilos antiguos
            self._set_running(False)
            self._record_ac_stop()

    def _set_running(self, running):
        if self.capturing == "ac":
            return
        name = key_name(self.hotkey)
        if running:
            self.button.setText(f"Detener ({name})")
            self.status.setText(f"En marcha. Pulsa {name} para detener.")
        else:
            self.button.setText(f"Iniciar ({name})")
            self.status.setText(f"Detenido. Pulsa {name} para iniciar.")
        self.status.setStyleSheet("")

    # ================================================================ Macros: perfiles
    def current_macro(self):
        row = self.macro_list.currentRow()
        return self.macros[row] if 0 <= row < len(self.macros) else None

    def _refresh_macro_list(self, select_id=None):
        self.macros.sort(key=lambda m: m.name.lower())
        self.macro_list.blockSignals(True)
        self.macro_list.clear()
        row = 0
        for i, m in enumerate(self.macros):
            self.macro_list.addItem(m.name + ("" if m.timeline else "   (vacío)"))
            if m.id == select_id:
                row = i
        if self.macros:
            self.macro_list.setCurrentRow(row)
        self.macro_list.blockSignals(False)
        self._macro_selection_changed(self.macro_list.currentRow())

    def _macro_selection_changed(self, _row):
        m = self.current_macro()
        self._loading_opts = True
        if m:
            o = m.opts
            self.opt_mode.setCurrentIndex(0 if o.get("loop", False) else 1)
            self.opt_repeats.setValue(max(1, int(o.get("repeats", 1))))
            self.opt_speed.setValue(float(o.get("speed", 1.0)))
            self.opt_pause.setValue(int(o.get("pause_ms", 0)))
            self.opt_anchor.setChecked(bool(o.get("anchor", True)))
            if self.cfg.get("last_macro") != m.id:
                self.cfg["last_macro"] = m.id
                save_config(self.cfg)
        self._loading_opts = False
        self.macro_summary.setText(
            m.summary() if m else "Crea un perfil con «Nuevo perfil» para empezar.")
        self._update_macro_ui()
        self._macro_say_default()

    def _save_opts(self, *_):
        m = self.current_macro()
        if m is None or self._loading_opts:
            return
        old_anchor = m.opts.get("anchor", True)
        m.opts.update({
            "loop": self.opt_mode.currentData() == "loop",
            "repeats": self.opt_repeats.value(),
            "speed": round(self.opt_speed.value(), 1),
            "pause_ms": self.opt_pause.value(),
            "anchor": self.opt_anchor.isChecked(),
        })
        m.save()
        self._update_macro_ui()
        self._macro_say_default()
        if m.timeline and old_anchor != m.opts["anchor"]:
            self._macro_say("Cambiaste el anclaje: vuelve a grabar este perfil para que coincida.",
                            error=True)

    def _new_macro(self):
        name, ok = QInputDialog.getText(self, "Nuevo perfil", "Nombre del perfil:")
        name = name.strip()
        if not ok or not name:
            return
        m = Macro(uuid.uuid4().hex[:10], name)
        if not m.save():
            self._macro_say("No se pudo guardar el perfil en ~/.config/autoclicker/macros.",
                            error=True)
            return
        self.macros.append(m)
        self._refresh_macro_list(m.id)
        self._macro_say("Perfil creado. Pulsa «Grabar» para grabarlo.")

    def _rename_macro(self):
        m = self.current_macro()
        if m is None:
            return
        name, ok = QInputDialog.getText(self, "Renombrar perfil", "Nuevo nombre:", text=m.name)
        name = name.strip()
        if not ok or not name:
            return
        m.name = name
        m.save()
        self._refresh_macro_list(m.id)

    def _delete_macro(self):
        m = self.current_macro()
        if m is None:
            return
        answer = QMessageBox.question(
            self, "Eliminar perfil", f"¿Eliminar el perfil «{m.name}» y su grabación?")
        if answer != QMessageBox.StandardButton.Yes:
            return
        m.delete()
        self.macros.remove(m)
        self._refresh_macro_list()

    # ================================================================ Macros: estado e interfaz
    def _macro_say(self, msg, error=False):
        self.macro_status.setText(msg)
        self.macro_status.setStyleSheet("color: #d9534f;" if error else "")

    def _mode_text(self, m):
        if m is None:
            return ""
        if m.opts.get("loop", False):
            return "en bucle"
        n = max(1, int(m.opts.get("repeats", 1)))
        return "1 vez" if n == 1 else f"{n} veces"

    def _macro_say_default(self):
        name = key_name(self.macro_hotkey)
        m = self.current_macro()
        st = self.macro_state
        if st == "armed":
            msg = (f"Preparado. Ve a donde quieras grabar y pulsa {name} para empezar; "
                   f"púlsala de nuevo para terminar.")
        elif st == "recording":
            msg = f"Grabando... pulsa {name} para terminar."
        elif st == "playing":
            msg = (f"Reproduciendo «{m.name if m else ''}» ({self._mode_text(m)}). "
                   f"Pulsa {name} para detener.")
        elif m is None:
            msg = "Crea o selecciona un perfil."
        elif not m.timeline:
            msg = "Perfil vacío. Pulsa «Grabar»."
        else:
            msg = f"Listo. Pulsa {name} para reproducir «{m.name}» ({self._mode_text(m)})."
        if self.capturing != "macro":
            self._macro_say(msg)

    def _update_macro_ui(self):
        st = self.macro_state
        m = self.current_macro()
        busy = st != "idle"
        has_out = self.out is not None
        for b in (self.btn_rename, self.btn_delete):
            b.setEnabled(not busy and m is not None)
        self.btn_new.setEnabled(not busy)
        self.macro_list.setEnabled(not busy)
        for wdg in (self.opt_mode, self.opt_speed, self.opt_pause, self.opt_anchor):
            wdg.setEnabled(not busy and m is not None)
        # el número de veces solo se usa en el modo "Repetir un número de veces"
        self.opt_repeats.setEnabled(
            not busy and m is not None and self.opt_mode.currentData() == "count")
        self.macro_devices_button.setEnabled(not busy)
        self.macro_hotkey_button.setEnabled(not busy and self.capturing in (None, "macro"))

        self.rec_button.setEnabled(has_out and m is not None and st in ("idle", "armed", "recording"))
        if st in ("armed", "recording"):
            self.rec_button.setText("Cancelar grabación")
        else:
            self.rec_button.setText("Volver a grabar" if (m and m.timeline) else "Grabar")

        name = key_name(self.macro_hotkey)
        self.play_button.setEnabled(has_out and m is not None and bool(m.timeline)
                                    and st in ("idle", "playing"))
        self.play_button.setText(f"Detener ({name})" if st == "playing" else f"Reproducir ({name})")

    # ================================================================ Macros: grabar / reproducir
    def _record_button(self):
        st = self.macro_state
        if st == "armed":
            self.macro_state = "idle"
            self.rec_macro = None
            self._update_macro_ui()
            self._macro_say_default()
            return
        if st == "recording":
            self._cancel_recording()
            return
        m = self.current_macro()
        if m is None or self.out is None:
            return
        if m.timeline:
            answer = QMessageBox.question(
                self, "Volver a grabar",
                f"«{m.name}» ya tiene una grabación. ¿Reemplazarla por una nueva?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        if not self.listener.macro_keyboard_ready():
            self._macro_say("No hay ningún teclado activo para macros. Revisa «Dispositivos...».",
                            error=True)
            return
        self.rec_macro = m
        self.macro_state = "armed"
        self._update_macro_ui()
        self._macro_say_default()

    @pyqtSlot()
    def _macro_hotkey_pressed(self):
        self._macro_toggle_from(False)

    def _macro_toggle_from(self, from_button):
        if self.macro_mode == "precise":
            self.precise.toggle_play(from_button)
            return
        st = self.macro_state
        if st == "armed":
            self._start_recording()
        elif st == "recording":
            self._stop_recording()
        elif st == "playing":
            self._stop_playback()
        else:
            self._start_playback(from_button)

    def _start_recording(self):
        m = self.rec_macro
        if m is None:
            return
        self.macro_state = "recording"
        rec = MacroRecorder({self.hotkey, self.macro_hotkey})
        self.recorder = rec
        anchor = bool(m.opts.get("anchor", True))
        threading.Thread(target=self._begin_recording, args=(rec, anchor), daemon=True).start()
        self._update_macro_ui()
        self._macro_say_default()

    def _begin_recording(self, rec, anchor):
        if anchor:
            self.out.move_to_corner()
        rec.begin()
        if self.recorder is rec and not rec.closed:
            self.listener.recorder = rec

    def _detach_recorder(self):
        rec = self.recorder
        self.listener.recorder = None
        self.recorder = None
        return rec

    def _stop_recording(self):
        rec = self._detach_recorder()
        m = self.rec_macro
        self.rec_macro = None
        self.macro_state = "idle"
        if rec is None or m is None:
            self._update_macro_ui()
            return
        items, duration = rec.finish()
        if not items:
            self._macro_say("No se grabó nada. El perfil se queda como estaba.", error=True)
        else:
            m.timeline, m.duration = items, duration
            ok = m.save()
            self._refresh_macro_list(m.id)
            if ok:
                self._macro_say(f"Grabación guardada en «{m.name}».")
            else:
                self._macro_say("Se grabó, pero no se pudo guardar en disco.", error=True)
            return
        self._update_macro_ui()

    def _cancel_recording(self):
        rec = self._detach_recorder()
        if rec is not None:
            rec.finish()
        self.rec_macro = None
        self.macro_state = "idle"
        self._update_macro_ui()
        self._macro_say("Grabación cancelada. El perfil se queda como estaba.")

    def _start_playback(self, from_button=False):
        if self.out is None:
            return
        m = self.current_macro()
        if m is None or not m.timeline:
            self._macro_say("Selecciona un perfil con grabación.", error=True)
            return
        if not self.listener.macro_keyboard_ready():
            self._macro_say("No hay ningún teclado activo para macros, no podrías detenerla. "
                            "Revisa «Dispositivos...».", error=True)
            return
        self.player = MacroPlayer(self.out, m, 2.0 if from_button else 0.0,
                                  self.bridge.macro_finished.emit)
        self.macro_state = "playing"
        self.player.start()
        self._update_macro_ui()
        self._macro_say_default()

    def _stop_playback(self):
        if self.player is not None:
            self.player.stop()
        self.player = None
        self.macro_state = "idle"
        self._update_macro_ui()
        self._macro_say_default()

    @pyqtSlot(object)
    def _player_finished(self, player):
        if player is self.player:
            self.player = None
            self.macro_state = "idle"
            self._update_macro_ui()
            self._macro_say("Macro terminada.")

    # ================================================================ cierre
    def closeEvent(self, event):
        if self.worker:
            self.worker.stop()
        if self.player:
            self.player.stop()
        self.precise.shutdown()
        self.listener.recorder = None
        self.listener.stop()
        if self.out:
            self.out.close()
        event.accept()


def main():
    ensure_input_group()
    app = QApplication(sys.argv)
    theme = ThemeManager(app)
    theme.apply(**normalize_theme(load_config().get("theme")))
    win = MainWindow(theme)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
