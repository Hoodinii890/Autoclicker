#!/usr/bin/env python3
"""
AutoClicker + Macros para Windows

Pestaña AutoClicker
- Clic izquierdo, clic derecho o una tecla a elección
- Tecla interruptor global configurable (por defecto F6)
- Intervalo ajustable y repeticiones

Pestaña Macros
- Perfiles de macro: graba teclas, clics, movimientos (posición absoluta) y rueda
- Tecla interruptor de macros configurable (por defecto F7)
- Cada perfil: bucle hasta pulsar la tecla, o repetir un número de veces
- Si usas el autoclicker mientras grabas, su configuración queda en la macro

Usa la API nativa de Windows: SendInput para emitir y ganchos globales
(SetWindowsHookEx) para escuchar el teclado y, al grabar, el ratón.
"""
import os
import sys
import json
import time
import uuid
import ctypes
import threading
from ctypes import wintypes
from pathlib import Path

from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPalette, QPen, QPolygonF
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox,
    QFormLayout, QFrame, QGroupBox, QHBoxLayout, QInputDialog, QLabel, QListWidget, QMenu, QMessageBox,
    QPlainTextEdit, QPushButton, QRadioButton, QScrollArea, QScrollBar, QSizePolicy, QSpinBox,
    QStackedWidget, QTabWidget, QTableWidget, QTableWidgetItem, QTableWidgetSelectionRange,
    QToolButton, QVBoxLayout, QWidget,
)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
winmm = ctypes.WinDLL("winmm")

DEFAULT_HOTKEY = 0x75        # F6
DEFAULT_MACRO_HOTKEY = 0x76  # F7
CONFIG_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "AutoClicker"
CONFIG_FILE = CONFIG_DIR / "config.json"
MACROS_DIR = CONFIG_DIR / "macros"

# ---------------------------------------------------------------- WinAPI: constantes
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP = 0x0080, 0x0100
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x4000, 0x8000
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE = 0x0001, 0x0002, 0x0008
KEYEVENTF_UNICODE = 0x0004
VK_RETURN, VK_TAB, VK_ESCAPE = 0x0D, 0x09, 0x1B

WH_KEYBOARD_LL, WH_MOUSE_LL, HC_ACTION = 13, 14, 0
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_MOUSEWHEEL, WM_XBUTTONDOWN, WM_XBUTTONUP, WM_MOUSEHWHEEL = 0x020A, 0x020B, 0x020C, 0x020E
WM_QUIT, WM_APP = 0x0012, 0x8000
WM_MOUSE_ON, WM_MOUSE_OFF = WM_APP + 1, WM_APP + 2
LLKHF_EXTENDED, LLKHF_INJECTED, LLMHF_INJECTED = 0x01, 0x10, 0x01
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
SM_CMONITORS = 80

# botones de ratón en las macros: 1 izq, 2 der, 3 central, 4 y 5 laterales
BUTTON_FLAGS = {
    1: (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
    2: (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
    3: (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
    4: (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, 1),
    5: (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, 2),
}
BUTTON_MSGS = {
    WM_LBUTTONDOWN: (1, 1), WM_LBUTTONUP: (1, 0),
    WM_RBUTTONDOWN: (2, 1), WM_RBUTTONUP: (2, 0),
    WM_MBUTTONDOWN: (3, 1), WM_MBUTTONUP: (3, 0),
}

# ---------------------------------------------------------------- WinAPI: estructuras
ULONG_PTR = ctypes.c_size_t
LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


# ---------------------------------------------------------------- WinAPI: prototipos
user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
user32.GetSystemMetrics.restype = ctypes.c_int
user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
user32.GetCursorPos.restype = wintypes.BOOL
user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.CallNextHookEx.restype = LRESULT
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
user32.GetMessageW.restype = ctypes.c_int
user32.PeekMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                wintypes.UINT, wintypes.UINT, wintypes.UINT)
user32.PeekMessageW.restype = wintypes.BOOL
user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.PostThreadMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = (ctypes.POINTER(wintypes.MSG),)
user32.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
user32.DispatchMessageW.restype = LRESULT
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


def send_inputs(*inputs):
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def cursor_pos():
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return [pt.x, pt.y]


# ---------------------------------------------------------------- teclas
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E}

KEYS = {}
for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    KEYS[ch] = ord(ch)
for d in "0123456789":
    KEYS[d] = ord(d)
KEYS.update({
    "Espacio": 0x20, "Enter": 0x0D, "Tab": 0x09,
    "Shift": 0x10, "Ctrl": 0x11, "Alt": 0x12,
    "Flecha arriba": 0x26, "Flecha abajo": 0x28,
    "Flecha izquierda": 0x25, "Flecha derecha": 0x27,
})
for n in range(1, 13):
    KEYS[f"F{n}"] = 0x70 + n - 1

NAMES = {
    0x08: "Retroceso", 0x09: "Tab", 0x0D: "Enter", 0x10: "Shift", 0x11: "Ctrl",
    0x12: "Alt", 0x13: "Pausa", 0x14: "Bloq Mayús", 0x1B: "Esc", 0x20: "Espacio",
    0x21: "Re Pág", 0x22: "Av Pág", 0x23: "Fin", 0x24: "Inicio",
    0x25: "Flecha izquierda", 0x26: "Flecha arriba", 0x27: "Flecha derecha",
    0x28: "Flecha abajo", 0x2C: "Impr Pant", 0x2D: "Insert", 0x2E: "Supr",
    0x5B: "Win izq", 0x5C: "Win der", 0x6A: "Numpad *", 0x6B: "Numpad +",
    0x6D: "Numpad -", 0x6E: "Numpad .", 0x6F: "Numpad /",
    0x90: "Bloq Num", 0x91: "Bloq Despl",
    0xA0: "Shift izq", 0xA1: "Shift der", 0xA2: "Ctrl izq", 0xA3: "Ctrl der",
    0xA4: "Alt izq", 0xA5: "Alt der",
}


def key_name(vk):
    if vk in NAMES:
        return NAMES[vk]
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        return chr(vk)
    if 0x60 <= vk <= 0x69:
        return f"Numpad {vk - 0x60}"
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x70 + 1}"
    return f"Tecla 0x{vk:02X}"


def valid_key(value, default):
    return value if isinstance(value, int) and 0x08 <= value < 0xFF else default


# ---------------------------------------------------------------- config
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


# ---------------------------------------------------------------- salida (SendInput)
class Output:
    def __init__(self):
        self.vx = self.vy = 0
        self.vw, self.vh = 1920, 1080
        self.update_screen()

    def update_screen(self):
        """Escritorio virtual (todos los monitores). Se consulta cuando Qt ya fijó el DPI."""
        self.vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        self.vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        self.vw = max(1, user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        self.vh = max(1, user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))

    def _norm(self, x, y):
        # píxel -> coordenada 0..65535 del escritorio virtual, apuntando al centro del píxel
        nx = ((x - self.vx) * 65536 + 32768) // self.vw
        ny = ((y - self.vy) * 65536 + 32768) // self.vh
        return max(0, min(65535, nx)), max(0, min(65535, ny))

    @staticmethod
    def _mouse(flags, dx=0, dy=0, data=0):
        return INPUT(type=INPUT_MOUSE,
                     u=_INPUTUNION(mi=MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)))

    @staticmethod
    def _key(vk, scan, ext, down):
        flags = 0
        if scan:
            flags |= KEYEVENTF_SCANCODE
        if ext:
            flags |= KEYEVENTF_EXTENDEDKEY
        if not down:
            flags |= KEYEVENTF_KEYUP
        return INPUT(type=INPUT_KEYBOARD,
                     u=_INPUTUNION(ki=KEYBDINPUT(0 if scan else vk, scan, flags, 0, 0)))

    # ---- autoclicker
    def click(self, which):
        if which == "left":
            down, up = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
        else:
            down, up = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
        send_inputs(self._mouse(down), self._mouse(up))

    def press(self, vk):
        scan = user32.MapVirtualKeyW(vk, 0)
        ext = 1 if vk in EXTENDED else 0
        send_inputs(self._key(vk, scan, ext, True), self._key(vk, scan, ext, False))

    # ---- macros
    def key(self, vk, scan, ext, down):
        send_inputs(self._key(vk, scan, ext, down))

    def type_text(self, text):
        """Escribe el texto de golpe con eventos Unicode: sirve ñ, acentos y emoji, sin importar la distribución."""
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        inputs = []
        for ch in text:
            if ch == "\n":
                scan = user32.MapVirtualKeyW(VK_RETURN, 0)
                inputs += [self._key(VK_RETURN, scan, 0, True), self._key(VK_RETURN, scan, 0, False)]
            elif ch == "\t":
                scan = user32.MapVirtualKeyW(VK_TAB, 0)
                inputs += [self._key(VK_TAB, scan, 0, True), self._key(VK_TAB, scan, 0, False)]
            else:
                raw = ch.encode("utf-16-le")
                for i in range(0, len(raw), 2):          # los emoji son dos unidades (par sustituto)
                    unit = int.from_bytes(raw[i:i + 2], "little")
                    inputs.append(INPUT(type=INPUT_KEYBOARD,
                                        u=_INPUTUNION(ki=KEYBDINPUT(0, unit, KEYEVENTF_UNICODE, 0, 0))))
                    inputs.append(INPUT(type=INPUT_KEYBOARD,
                                        u=_INPUTUNION(ki=KEYBDINPUT(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0))))
        for i in range(0, len(inputs), 100):
            send_inputs(*inputs[i:i + 100])
            time.sleep(0.002)

    def move_abs(self, x, y):
        nx, ny = self._norm(x, y)
        send_inputs(self._mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny))

    def button(self, btn, down, x=None, y=None):
        down_flag, up_flag, data = BUTTON_FLAGS[btn]
        flags = down_flag if down else up_flag
        nx = ny = 0
        if x is not None:
            nx, ny = self._norm(x, y)
            flags |= MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
        send_inputs(self._mouse(flags, nx, ny, data))

    def wheel(self, delta, horizontal, x=None, y=None):
        items = []
        if x is not None:
            nx, ny = self._norm(x, y)
            items.append(self._mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny))
        items.append(self._mouse(MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL, 0, 0, delta))
        send_inputs(*items)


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
        if self.action in ("left", "right"):
            self.out.click(self.action)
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
      "k"  [vk, scan, extendida, 1=pulsar/0=soltar]
      "m"  [x, y]                    mover el cursor (posición absoluta)
      "b"  [botón, 1/0, x, y]        botón del ratón (1 izq, 2 der, 3 central, 4/5 laterales)
      "w"  [delta, horizontal, x, y] rueda
      "as" configuración del autoclicker (lo arranca)
      "ax" detiene el autoclicker
    """

    def __init__(self, mid, name):
        self.id, self.name = mid, name
        self.timeline = []
        self.duration = 0.0
        self.start_pos = None
        self.opts = {"loop": True, "repeats": 1, "speed": 1.0, "pause_ms": 0, "goto_start": True}

    @property
    def path(self):
        return MACROS_DIR / f"{self.id}.json"

    def save(self):
        try:
            MACROS_DIR.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "version": 1, "name": self.name, "opts": self.opts,
                "duration": self.duration, "start_pos": self.start_pos,
                "timeline": self.timeline,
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
        keys = clicks = moves = wheels = 0
        segments = []
        for _, kind, p in self.timeline:
            if kind == "k" and p[3]:
                keys += 1
            elif kind == "b" and p[1]:
                clicks += 1
            elif kind == "m":
                moves += 1
            elif kind == "w":
                wheels += 1
            elif kind == "as":
                segments.append(p)
        lines = [f"Duración: {self.duration:.2f} s · {keys} pulsaciones de tecla · "
                 f"{clicks} clics · {moves} movimientos · {wheels} giros de rueda"]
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
            sp = data.get("start_pos")
            m.start_pos = [int(sp[0]), int(sp[1])] if sp else None
            m.opts.update(data.get("opts", {}))
            if int(m.opts.get("repeats", 1)) < 1:
                m.opts["repeats"] = 1
            macros.append(m)
        except Exception:
            continue
    macros.sort(key=lambda m: m.name.lower())
    return macros


class MacroRecorder:
    MOVE_MIN_GAP = 0.004   # como mucho un movimiento cada 4 ms (250 Hz)

    def __init__(self, ignore_vks):
        self.ignore = set(ignore_vks)
        self.start = None
        self.start_pos = None
        self.items = []
        self.lock = threading.Lock()
        self.closed = False
        self.ac_active = False
        self.last_move_t = -1.0
        self.pending = None

    def begin(self):
        self.start_pos = cursor_pos()
        self.start = time.perf_counter()

    def _t(self):
        return time.perf_counter() - self.start

    def _add(self, kind, payload):
        if self.start is None:
            return
        with self.lock:
            if not self.closed:
                self.items.append([round(self._t(), 6), kind, payload])

    # ---- desde los ganchos
    def key(self, vk, scan, ext, down):
        if vk in self.ignore:
            return
        self._add("k", [vk, scan, int(bool(ext)), int(bool(down))])

    def move(self, x, y):
        if self.start is None:
            return
        with self.lock:
            if self.closed:
                return
            t = self._t()
            item = [round(t, 6), "m", [x, y]]
            if t - self.last_move_t >= self.MOVE_MIN_GAP:
                self.items.append(item)
                self.last_move_t = t
                self.pending = None
            else:
                self.pending = item

    def button(self, btn, down, x, y):
        self._add("b", [btn, int(bool(down)), x, y])

    def wheel(self, delta, horizontal, x, y):
        self._add("w", [delta, int(bool(horizontal)), x, y])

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
            self.items.append([round(self._t(), 6), kind, dict(cfg) if cfg else None])

    def finish(self):
        """Devuelve (timeline, duración, posición inicial del cursor)."""
        with self.lock:
            self.closed = True
            items = list(self.items)
            if self.pending:
                items.append(self.pending)
            if self.ac_active and self.start is not None:
                items.append([round(self._t(), 6), "ax", None])
                self.ac_active = False
        if not items:
            return [], 0.0, self.start_pos
        items.sort(key=lambda it: it[0])
        t0 = items[0][0]
        for it in items:
            it[0] = round(it[0] - t0, 6)
        duration = items[-1][0]
        keys, btns = {}, {}
        pos = list(self.start_pos or [0, 0])
        for _, kind, p in items:
            if kind == "k":
                if p[3]:
                    keys[p[0]] = (p[1], p[2])
                else:
                    keys.pop(p[0], None)
            elif kind == "m":
                pos = list(p)
            elif kind == "b":
                pos = [p[2], p[3]]
                if p[1]:
                    btns[p[0]] = True
                else:
                    btns.pop(p[0], None)
            elif kind == "w":
                pos = [p[2], p[3]]
        for vk, (scan, ext) in sorted(keys.items()):   # soltar lo que quedó pulsado
            items.append([duration, "k", [vk, scan, ext, 0]])
        for btn in sorted(btns):
            items.append([duration, "b", [btn, 0, pos[0], pos[1]]])
        return items, duration, self.start_pos


class MacroPlayer(threading.Thread):
    def __init__(self, out, macro, delay, on_done):
        super().__init__(daemon=True)
        self.out = out
        self.timeline = macro.timeline
        self.start_pos = macro.start_pos
        o = macro.opts
        # 0 = bucle infinito (hasta detener con la tecla de macros)
        self.repeats = 0 if o.get("loop", False) else max(1, int(o.get("repeats", 1)))
        self.speed = max(0.05, float(o.get("speed", 1.0)))
        self.pause = max(0, int(o.get("pause_ms", 0))) / 1000.0
        self.goto_start = bool(o.get("goto_start", True))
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
        held_keys, held_btns = {}, set()
        try:
            if not self.timeline:
                return
            if self.delay and self.stop_event.wait(self.delay):
                return
            self.out.update_screen()
            loops = 0
            while not self.stop_event.is_set():
                if self.goto_start and self.start_pos:
                    self.out.move_abs(*self.start_pos)
                    if self.stop_event.wait(0.03):
                        break
                start = time.perf_counter()
                for t, kind, p in self.timeline:
                    wait = start + t / self.speed - time.perf_counter()
                    if wait > 0.0005 and self.stop_event.wait(wait):
                        break
                    if self.stop_event.is_set():
                        break
                    if kind == "k":
                        self.out.key(p[0], p[1], p[2], p[3])
                        if p[3]:
                            held_keys[p[0]] = (p[1], p[2])
                        else:
                            held_keys.pop(p[0], None)
                    elif kind == "m":
                        self.out.move_abs(p[0], p[1])
                    elif kind == "b":
                        self.out.button(p[0], p[1], p[2], p[3])
                        if p[1]:
                            held_btns.add(p[0])
                        else:
                            held_btns.discard(p[0])
                    elif kind == "w":
                        self.out.wheel(p[0], p[1], p[2], p[3])
                    elif kind == "as":
                        self._ac_start(p)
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
            for vk, (scan, ext) in sorted(held_keys.items()):
                self.out.key(vk, scan, ext, 0)
            for btn in sorted(held_btns):
                self.out.button(btn, 0)
            self.on_done(self)


# ---------------------------------------------------------------- ganchos globales
class Bridge(QObject):
    toggle = pyqtSignal()
    macro_toggle = pyqtSignal()
    captured = pyqtSignal(str, int)      # destino ("ac"/"macro"/"step"), código de tecla virtual
    picked = pyqtSignal(str, int, int)   # gotero: botón, x, y
    pick_cancelled = pyqtSignal()
    finished = pyqtSignal(object)
    macro_finished = pyqtSignal(object)
    problem = pyqtSignal(str)


class InputHooks(threading.Thread):
    """
    Hilo con bucle de mensajes que mantiene:
    - un gancho de teclado siempre activo (teclas interruptor y captura de tecla nueva)
    - un gancho de ratón solo mientras se graba una macro
    Ignora las entradas inyectadas (las nuestras y las de otros programas).
    """

    def __init__(self, bridge, hotkey, macro_hotkey):
        super().__init__(daemon=True)
        self.bridge = bridge
        self.hotkey, self.macro_hotkey = hotkey, macro_hotkey
        self.capture_target = None
        self.recorder = None
        self._picking = False         # gotero: el siguiente clic se captura y NO llega a la app
        self._swallow_up = set()      # botones cuyo «soltar» también hay que tragar
        self.motion, self.track_motion = 0, False     # (solo por compatibilidad con la interfaz común)
        self.down = set()
        self.thread_id = None
        self.ready = threading.Event()
        self.kb_hook = None
        self.ms_hook = None
        self._kb_cb = HOOKPROC(self._kb_proc)   # referencias vivas: si se recogen, Windows se cae
        self._ms_cb = HOOKPROC(self._ms_proc)

    def ok(self):
        return bool(self.kb_hook)

    def _post(self, msg):
        if self.thread_id:
            user32.PostThreadMessageW(self.thread_id, msg, 0, 0)

    def _sync_mouse(self):
        """El gancho del ratón solo está instalado mientras se graba, se hace de gotero o falta tragar un «soltar»."""
        need = self.recorder is not None or self._picking or bool(self._swallow_up)
        self._post(WM_MOUSE_ON if need else WM_MOUSE_OFF)

    @property
    def picking(self):
        return self._picking

    @picking.setter
    def picking(self, value):
        self._picking = bool(value)
        self._sync_mouse()

    def set_recording(self, rec):
        self.recorder = rec
        self._sync_mouse()

    def stop(self):
        self._post(WM_QUIT)

    # ---- hilo
    def run(self):
        try:
            self.thread_id = kernel32.GetCurrentThreadId()
            msg = wintypes.MSG()
            user32.PeekMessageW(ctypes.byref(msg), None, WM_APP, WM_APP, 0)  # crea la cola de mensajes
            hmod = kernel32.GetModuleHandleW(None)
            self.kb_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_cb, hmod, 0)
            if not self.kb_hook:
                err = ctypes.get_last_error()
                self.bridge.problem.emit(f"No se pudo instalar el escucha global de teclado (error {err}).")
                return
            self.ready.set()
            while True:
                r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r <= 0:
                    break
                if msg.message == WM_MOUSE_ON:
                    self._install_mouse()
                elif msg.message == WM_MOUSE_OFF:
                    self._remove_mouse()
                else:
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            self.bridge.problem.emit(f"Error en el escucha global: {exc}")
        finally:
            self._remove_mouse()
            if self.kb_hook:
                user32.UnhookWindowsHookEx(self.kb_hook)
                self.kb_hook = None
            self.ready.set()

    def _install_mouse(self):
        if self.ms_hook:
            return
        hmod = kernel32.GetModuleHandleW(None)
        self.ms_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._ms_cb, hmod, 0)

    def _remove_mouse(self):
        if self.ms_hook:
            user32.UnhookWindowsHookEx(self.ms_hook)
            self.ms_hook = None

    # ---- teclado
    def _kb_proc(self, nCode, wParam, lParam):
        if nCode == HC_ACTION:
            try:
                k = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if not (k.flags & LLKHF_INJECTED):
                    down = wParam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                    self._on_key(k.vkCode, k.scanCode, bool(k.flags & LLKHF_EXTENDED), down)
            except Exception:
                pass
        return user32.CallNextHookEx(self.kb_hook, nCode, wParam, lParam)

    def _on_key(self, vk, scan, ext, down):
        first = False
        if down:
            first = vk not in self.down
            self.down.add(vk)
        else:
            self.down.discard(vk)
        rec = self.recorder
        if rec is not None and (first or not down):   # sin repeticiones automáticas
            rec.key(vk, scan, ext, down)
        if down and first:
            if self._picking and vk == VK_ESCAPE:
                self._picking = False
                self.bridge.pick_cancelled.emit()
                self._sync_mouse()
                return
            if self._picking and vk == self.macro_hotkey:
                self._picking = False
                x, y = cursor_pos()
                self.bridge.picked.emit("left", x, y)
                self._sync_mouse()
                return
            target = self.capture_target
            if target:
                self.capture_target = None
                self.bridge.captured.emit(target, vk)
            elif vk == self.hotkey:
                self.bridge.toggle.emit()
            elif vk == self.macro_hotkey:
                self.bridge.macro_toggle.emit()

    # ---- ratón (solo al grabar)
    def _ms_proc(self, nCode, wParam, lParam):
        swallow = False
        if nCode == HC_ACTION:
            try:
                m = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if not (m.flags & LLMHF_INJECTED):
                    x, y = m.pt.x, m.pt.y
                    if wParam in (WM_LBUTTONUP, WM_RBUTTONUP):
                        btn = 1 if wParam == WM_LBUTTONUP else 2
                        if btn in self._swallow_up:            # el «soltar» del clic capturado tampoco llega
                            self._swallow_up.discard(btn)
                            swallow = True
                            self._sync_mouse()
                    if not swallow and self._picking and wParam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
                        btn = 1 if wParam == WM_LBUTTONDOWN else 2
                        self._picking = False
                        self._swallow_up.add(btn)
                        swallow = True
                        self.bridge.picked.emit("left" if btn == 1 else "right", x, y)
                    rec = self.recorder
                    if rec is not None and not swallow:
                        self._on_mouse(wParam, x, y, m.mouseData, rec)
            except Exception:
                pass
        if swallow:
            return 1
        return user32.CallNextHookEx(self.ms_hook, nCode, wParam, lParam)

    @staticmethod
    def _on_mouse(msg, x, y, data, rec):
        hi = (data >> 16) & 0xFFFF
        if msg == WM_MOUSEMOVE:
            rec.move(x, y)
        elif msg in BUTTON_MSGS:
            btn, down = BUTTON_MSGS[msg]
            rec.button(btn, down, x, y)
        elif msg in (WM_XBUTTONDOWN, WM_XBUTTONUP):
            rec.button(4 if hi == 1 else 5, msg == WM_XBUTTONDOWN, x, y)
        elif msg in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
            delta = ctypes.c_short(hi).value
            rec.wheel(delta, msg == WM_MOUSEHWHEEL, x, y)


# ---------------------------------------------------------------- interfaz
# ================================================================ MACROS PRECISAS
# Pasos con tiempo exacto (clic en coordenada, tecla, texto) editables en una línea de tiempo
# multipista. En Windows las coordenadas son absolutas y nativas: no hace falta calibrar.
PRECISE_DIR = CONFIG_DIR / "precise"
MAX_TIME = 3600.0
STEP_KINDS = ("click", "key", "text")
STEP_KIND_ES = {"click": "Clic", "key": "Tecla", "text": "Pegar texto"}
STEP_COLOR = {"click": "#3b82f6", "key": "#22a06b", "text": "#f97316"}


class ProbeError(Exception):
    """No se pudo leer el cursor o el lienzo."""


class WinProbe:
    """Posición del cursor y lienzo (todos los monitores) con la API de Windows: es instantáneo."""

    latency_ms = 1.0

    def available(self):
        return True

    def missing_hint(self):
        return ""

    def read(self, timeout=None):
        x, y = cursor_pos()
        gm = user32.GetSystemMetrics
        return {"x": x, "y": y, "w": max(1, gm(SM_CXVIRTUALSCREEN)), "h": max(1, gm(SM_CYVIRTUALSCREEN)),
                "n": gm(SM_CMONITORS), "vx": gm(SM_XVIRTUALSCREEN), "vy": gm(SM_YVIRTUALSCREEN)}


class WinPointer:
    """Coloca el cursor con coordenadas absolutas (SendInput): instantáneo y exacto."""

    method = "abs"

    def __init__(self, out, probe):
        self.out, self.probe = out, probe
        self.canvas = None

    def estimate(self):
        return 0.01

    def prepare(self):
        self.out.update_screen()
        info = self.probe.read()
        self.canvas = canvas_of(info)
        return info

    def move_to(self, x, y, stop=None):
        t0 = time.perf_counter()
        self.out.move_abs(x, y)
        time.sleep(0.004)
        pos = cursor_pos()
        return {"method": "abs", "err": (pos[0] - x, pos[1] - y), "ms": (time.perf_counter() - t0) * 1000}

    def calibrate(self):
        """Comprueba en 3 puntos de la pantalla dónde queda realmente el cursor."""
        self.prepare()
        c = self.canvas
        pts = [(c["vx"] + int(c["w"] * fx), c["vy"] + int(c["h"] * fy))
               for fx, fy in ((0.15, 0.2), (0.5, 0.5), (0.85, 0.8))]
        errs = []
        for (x, y) in pts:
            res = self.move_to(x, y)
            errs.append(max(abs(res["err"][0]), abs(res["err"][1])))
            time.sleep(0.05)
        return {"read_ms": 1.0, "abs": max(errs), "loop": None, "canvas": canvas_text(c),
                "method": "abs", "gain_coarse": 1.0, "gain_fine": 1.0}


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
            if not 0x08 <= s["code"] < 0xFF:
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
    Ejecuta pasos en su segundo exacto. Los clics y teclas con «mantener» se expanden en pulsar y soltar,
    así pueden solaparse con otros pasos. El texto se escribe con eventos Unicode.
    """

    def __init__(self, out, pointer, steps, opts, delay, on_done, on_calibrated=None, clipboard=None):
        super().__init__(daemon=True)
        self.out, self.pointer = out, pointer
        self.steps = [dict(s) for s in steps]
        self.actions = self._expand(self.steps)
        self.repeats = 0 if opts.get("loop") else max(1, int(opts.get("repeats", 1)))
        self.pause = max(0, int(opts.get("pause_ms", 0))) / 1000.0
        self.delay = delay
        self.on_done = on_done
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

    def _exec(self, kind, s, held):
        if kind.startswith("click"):
            btn = 1 if s["button"] == "left" else 2
            if kind == "click":
                self.out.click(s["button"])
            elif kind == "click_down":
                self.out.button(btn, 1)
                held.add(("b", btn))
            else:
                self.out.button(btn, 0)
                held.discard(("b", btn))
        elif kind.startswith("key"):
            vk = s["code"]
            scan, ext = user32.MapVirtualKeyW(vk, 0), (1 if vk in EXTENDED else 0)
            if kind == "key":
                self.out.press(vk)
            elif kind == "key_down":
                self.out.key(vk, scan, ext, 1)
                held.add(("k", vk))
            else:
                self.out.key(vk, scan, ext, 0)
                held.discard(("k", vk))
        else:
            self.out.type_text(s["text"])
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
                self.pointer.prepare()
            base = self.actions[0][0]
            loops = 0
            while not self.stop_event.is_set():
                t0 = time.perf_counter()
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
        except ProbeError as exc:
            self.error = str(exc)
        except Exception as exc:
            self.error = f"Error inesperado: {exc}"
        finally:
            for what, code in sorted(held):          # nunca dejar nada pulsado
                try:
                    if what == "b":
                        self.out.button(code, 0)
                    else:
                        self.out.key(code, user32.MapVirtualKeyW(code, 0), 1 if code in EXTENDED else 0, 0)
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
        self.probe = WinProbe()
        self.pointer = None
        self.clipboard = None      # sin uso en Windows: el texto se escribe con eventos Unicode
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
        self.btn_calibrate = QPushButton("Probar precisión")
        self.btn_calibrate.clicked.connect(self.calibrate)
        self.calib_label = QLabel()
        self.calib_label.setWordWrap(True)
        self.calib_label.setStyleSheet("color: gray;")
        crow.addWidget(self.btn_calibrate)
        crow.addWidget(self.calib_label, 1)
        bl.addLayout(crow)
        hint = QLabel(
            "Gotero: en el compositor, «+ Añadir» → «Clic en coordenada», ve a donde quieras y haz clic: "
            "ese clic solo se captura y no llega a la app. También puedes pulsar la tecla de macros para "
            "capturar la posición del cursor, o Esc para cancelar. El texto se escribe de golpe en la "
            "ventana activa y admite cualquier carácter (ñ, acentos, emoji)."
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
        return True

    def _pointer(self):
        if self.pointer is None:
            self.pointer = WinPointer(self.win.out, self.probe)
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
            self._cancel_pick("El gotero esperó 30 s sin recibir un clic. Vuelve a intentarlo "
                              "(Esc lo cancela).", True)

    def on_picked(self, button, x, y):
        """Llega desde el gancho del ratón cuando el usuario hizo clic (o pulsó la tecla de macros).
        Ese clic se traga: no llega a la app que hay debajo."""
        if self.state != "picking":
            return
        self.pick_timer.stop()
        self.win.listener.picking = False
        info = self.probe.read()
        info["x"], info["y"] = x, y
        self._pick_done({"ok": True, "info": info, "button": button, "motion": 0, "motion_after": 0})

    def on_pick_cancelled(self):
        if self.state == "picking":
            self._cancel_pick("Gotero cancelado (Esc).")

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
            text = "Leyendo el lienzo actual..."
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
        if not pc or pc.get("abs_err") is None:
            self.calib_label.setText("En Windows el cursor se coloca con coordenadas absolutas, así que no hace "
                                     "falta calibrar. Puedes comprobar la precisión aquí.")
            return
        self.calib_label.setText(f"Última prueba: error máx. {pc['abs_err']} px ({pc.get('canvas', '')}).")

    def calibrate(self):
        if self.state != "idle" or not self._ready():
            return
        self.state = "calibrating"
        self.btn_calibrate.setText("Probando...")
        self._say("Probando la precisión: el cursor se moverá un momento por la pantalla. No toques el ratón.")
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
            self.btn_calibrate.setText("Probar precisión")
        if res["ok"]:
            self._save_calibration(res["report"])
            r = res["report"]
            if self.state != "playing":
                err = r.get("abs", 0)
                self._say(f"Precisión del cursor: error máx. {err} px en 3 puntos de prueba ({r.get('canvas', '')}).",
                          error=err > 1)
        else:
            self._say(f"No se pudo probar: {res['error']}", True)
        self._show_calibration()
        self._update_ui()

    def _save_calibration(self, report):
        self.win.cfg["pointer"] = {"abs_err": report.get("abs"), "canvas": report.get("canvas")}
        save_config(self.win.cfg)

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
        self.out = Output()

        # --- autoclicker
        self.worker = None
        self.capturing = None        # None | "ac" | "macro"
        self.cfg = load_config()
        self.theme = theme or ThemeManager(QApplication.instance())
        self.theme_cfg = normalize_theme(self.cfg.get("theme"))
        self._loading_theme = False
        self.hotkey = valid_key(self.cfg.get("hotkey"), DEFAULT_HOTKEY)
        self.macro_hotkey = valid_key(self.cfg.get("macro_hotkey"), DEFAULT_MACRO_HOTKEY)
        if self.macro_hotkey == self.hotkey:
            self.macro_hotkey = DEFAULT_MACRO_HOTKEY if self.hotkey != DEFAULT_MACRO_HOTKEY else 0x77

        # --- macros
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
        self.bridge.captured.connect(self._hotkey_captured)
        self.bridge.picked.connect(self._on_picked)
        self.bridge.pick_cancelled.connect(self._on_pick_cancelled)
        self.bridge.finished.connect(self._worker_finished)
        self.bridge.macro_finished.connect(self._player_finished)
        self.bridge.problem.connect(self._show_problem)

        self._build_ui()

        self.hooks = InputHooks(self.bridge, self.hotkey, self.macro_hotkey)
        self.hooks.start()
        self.hooks.ready.wait(3)
        if not self.hooks.ok():
            self._show_problem("No se pudo instalar el escucha global de teclado.")
            self._macro_say("No se pudo instalar el escucha global de teclado.", error=True)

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
        lay = QVBoxLayout(self)
        lay.addWidget(self.tabs)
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

        hint = QLabel(
            "Los cambios se aplican al iniciar. Si inicias con el botón, hay 2 s de "
            "margen para mover el ratón. La tecla interruptor también llega a la app "
            "en foco, elige una que no haga nada. Para usarlo sobre programas abiertos "
            "como administrador, ejecuta AutoClicker también como administrador."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")

        lay = QVBoxLayout(w)
        lay.addLayout(form)
        lay.addWidget(self.button)
        lay.addWidget(self.status)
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

        self.opt_goto = QCheckBox("Volver a la posición inicial del cursor en cada repetición")
        self.opt_goto.setToolTip(
            "Al empezar cada repetición, el cursor se mueve al punto donde estaba "
            "cuando empezaste a grabar."
        )
        lay.addWidget(self.opt_goto)

        for sp in (self.opt_repeats, self.opt_speed, self.opt_pause):
            sp.valueChanged.connect(self._save_opts)
        self.opt_mode.currentIndexChanged.connect(self._save_opts)
        self.opt_goto.toggled.connect(self._save_opts)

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

        hint = QLabel(
            "Grabar: pulsa «Grabar», ve a donde quieras grabar y pulsa la tecla de macros "
            "para empezar; púlsala de nuevo para terminar. Si activas el autoclicker "
            "mientras grabas, su configuración queda guardada en la macro. El cursor se "
            "graba con su posición exacta en pantalla. Ojo: lo que teclees mientras "
            "grabas queda guardado en el perfil; no grabes contraseñas."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        lay.addWidget(hint)
        return w

    # ================================================================ textos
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

    @pyqtSlot(str)
    def _show_problem(self, msg):
        self.status.setText(msg)
        self.status.setStyleSheet("color: #d9534f;")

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
        self.hooks.capture_target = target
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
        self.hooks.capture_target = None
        self.hotkey_button.setText("Cambiar")
        self.hotkey_button.setEnabled(True)
        self.macro_hotkey_button.setText("Cambiar")
        self._refresh_texts()
        self._update_macro_ui()
        self._macro_say_default()

    @property
    def listener(self):
        """Nombre común con la versión de Linux: aquí el escucha es el gancho global."""
        return self.hooks

    @pyqtSlot(str, int, int)
    def _on_picked(self, button, x, y):
        self.precise.on_picked(button, x, y)

    @pyqtSlot()
    def _on_pick_cancelled(self):
        self.precise.on_pick_cancelled()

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
    def _hotkey_captured(self, target, vk):
        if target == "step":
            self.precise.on_key_captured(vk)
            return
        other = self.macro_hotkey if target == "ac" else self.hotkey
        if vk == other:
            self._end_capture()
            msg = (f"{key_name(vk)} ya es el interruptor de "
                   f"{'las macros' if target == 'ac' else 'el autoclicker'}. Elige otra tecla.")
            if target == "ac":
                self._show_problem(msg)
            else:
                self._macro_say(msg, error=True)
            return
        if target == "ac":
            self.hotkey = vk
            self.hooks.hotkey = vk
            self.cfg["hotkey"] = vk
        else:
            self.macro_hotkey = vk
            self.hooks.macro_hotkey = vk
            self.cfg["macro_hotkey"] = vk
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
            self.opt_goto.setChecked(bool(o.get("goto_start", True)))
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
        m.opts.update({
            "loop": self.opt_mode.currentData() == "loop",
            "repeats": self.opt_repeats.value(),
            "speed": round(self.opt_speed.value(), 1),
            "pause_ms": self.opt_pause.value(),
            "goto_start": self.opt_goto.isChecked(),
        })
        m.save()
        self._update_macro_ui()
        self._macro_say_default()

    def _new_macro(self):
        name, ok = QInputDialog.getText(self, "Nuevo perfil", "Nombre del perfil:")
        name = name.strip()
        if not ok or not name:
            return
        m = Macro(uuid.uuid4().hex[:10], name)
        if not m.save():
            self._macro_say("No se pudo guardar el perfil en %APPDATA%\\AutoClicker\\macros.",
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
        hooks_ok = self.hooks.ok() if hasattr(self, "hooks") else True
        for b in (self.btn_rename, self.btn_delete):
            b.setEnabled(not busy and m is not None)
        self.btn_new.setEnabled(not busy)
        self.macro_list.setEnabled(not busy)
        for wdg in (self.opt_mode, self.opt_speed, self.opt_pause, self.opt_goto):
            wdg.setEnabled(not busy and m is not None)
        self.opt_repeats.setEnabled(
            not busy and m is not None and self.opt_mode.currentData() == "count")
        self.macro_hotkey_button.setEnabled(not busy and self.capturing in (None, "macro"))

        self.rec_button.setEnabled(hooks_ok and m is not None and st in ("idle", "armed", "recording"))
        if st in ("armed", "recording"):
            self.rec_button.setText("Cancelar grabación")
        else:
            self.rec_button.setText("Volver a grabar" if (m and m.timeline) else "Grabar")

        name = key_name(self.macro_hotkey)
        self.play_button.setEnabled(hooks_ok and m is not None and bool(m.timeline)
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
        if m is None:
            return
        if m.timeline:
            answer = QMessageBox.question(
                self, "Volver a grabar",
                f"«{m.name}» ya tiene una grabación. ¿Reemplazarla por una nueva?")
            if answer != QMessageBox.StandardButton.Yes:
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
        if self.rec_macro is None:
            return
        self.macro_state = "recording"
        rec = MacroRecorder({self.hotkey, self.macro_hotkey})
        rec.begin()
        self.recorder = rec
        self.hooks.set_recording(rec)
        self._update_macro_ui()
        self._macro_say_default()

    def _detach_recorder(self):
        rec = self.recorder
        self.hooks.set_recording(None)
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
        items, duration, start_pos = rec.finish()
        if not items:
            self._macro_say("No se grabó nada. El perfil se queda como estaba.", error=True)
            self._update_macro_ui()
            return
        m.timeline, m.duration, m.start_pos = items, duration, start_pos
        ok = m.save()
        self._refresh_macro_list(m.id)
        if ok:
            self._macro_say(f"Grabación guardada en «{m.name}».")
        else:
            self._macro_say("Se grabó, pero no se pudo guardar en disco.", error=True)

    def _cancel_recording(self):
        rec = self._detach_recorder()
        if rec is not None:
            rec.finish()
        self.rec_macro = None
        self.macro_state = "idle"
        self._update_macro_ui()
        self._macro_say("Grabación cancelada. El perfil se queda como estaba.")

    def _start_playback(self, from_button=False):
        m = self.current_macro()
        if m is None or not m.timeline:
            self._macro_say("Selecciona un perfil con grabación.", error=True)
            return
        if not self.hooks.ok():
            self._macro_say("El escucha de teclado no está activo: no podrías detener la macro.",
                            error=True)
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
        self.hooks.set_recording(None)
        self.hooks.stop()
        event.accept()


def main():
    winmm.timeBeginPeriod(1)  # temporizador de 1 ms para intervalos cortos precisos
    code = 1
    try:
        app = QApplication(sys.argv)
        theme = ThemeManager(app)
        theme.apply(**normalize_theme(load_config().get("theme")))
        win = MainWindow(theme)
        win.show()
        code = app.exec()
    finally:
        winmm.timeEndPeriod(1)
    sys.exit(code)


if __name__ == "__main__":
    main()
