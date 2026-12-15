# AutoClicker + Macros

Autoclicker, grabador de macros y editor de **macros precisas con línea de tiempo multipista**, escrito en
Python + PyQt6. Funciona en **Linux (KDE Plasma, Wayland y X11)** y en **Windows 10/11**.

> Este README es para desarrolladores. Si lo que buscas es usar el programa, ve directo a
> [Uso rápido](#uso-rápido). Si eres un agente de IA retomando el trabajo, lee antes [`AGENTS.md`](AGENTS.md).

## Contenido

- [Qué hace](#qué-hace)
- [Plataformas y requisitos](#plataformas-y-requisitos)
- [Uso rápido](#uso-rápido)
- [Atajos de teclado](#atajos-de-teclado)
- [Arquitectura](#arquitectura)
- [Datos de usuario y formatos de archivo](#datos-de-usuario-y-formatos-de-archivo)
- [Ejecutar desde el código fuente](#ejecutar-desde-el-código-fuente)
- [Pruebas](#pruebas)
- [Compilar y empaquetar](#compilar-y-empaquetar)
- [Decisiones de diseño y limitaciones](#decisiones-de-diseño-y-limitaciones)
- [Seguridad y privacidad](#seguridad-y-privacidad)
- [Contribuir](#contribuir)
- [Hoja de ruta](#hoja-de-ruta)
- [Licencia](#licencia)

## Qué hace

La aplicación tiene cuatro pestañas:

| Pestaña | Función |
|---|---|
| **AutoClicker** | Clic izquierdo, clic derecho o una tecla, repetidos con un intervalo (min / s / ms) y un número de repeticiones. Se activa y se detiene con una tecla global (por defecto **F6**). |
| **Macros** | Perfiles de macro **grabados**: teclas, clics, movimientos y rueda del ratón en una línea de tiempo. Si usas el autoclicker mientras grabas, su configuración se guarda y se reproduce en su momento. Cada perfil se ejecuta en **bucle** (hasta pulsar la tecla de nuevo) o **X veces**, con velocidad y pausa configurables. Tecla global por defecto **F7**. |
| **Macro precisa** | Perfiles **compuestos a mano** en una línea de tiempo multipista: clic en una coordenada exacta, pulsar una tecla (o mantenerla) y pegar/escribir un texto, cada uno en su segundo exacto. Incluye *gotero* para capturar coordenadas, aviso de cambio de lienzo (monitores) y pruebas parciales. |
| **Diseño** | Modo Sistema / Claro / Oscuro, color de acento y tamaño del texto. Se aplica al instante y se guarda. |

Detalles que conviene conocer:

- En Linux hay un **selector de dispositivos** independiente para el autoclicker y para las macros, con detección
  automática («pulsa una tecla» / «haz clic»).
- Los perfiles y ajustes viven en la carpeta de datos del usuario, **no** dentro del programa. Actualizar o
  reinstalar no los toca.

## Plataformas y requisitos

| | Linux | Windows |
|---|---|---|
| Archivo | `autoclicker.py` | `autoclicker_windows.py` |
| Sistema probado | Nobara / Fedora KDE Plasma (Wayland) | Windows 10 / 11 (64 bits) |
| Python | 3.12 | 3.12 (la **3.12.10** es la última con instalador de Windows) |
| Dependencias Python | `PyQt6`, `evdev` | `PyQt6` |
| Otras dependencias | `wl-clipboard` (pegar texto), `qt6-qttools` (`qdbus`), `journalctl` | — |
| Permisos | Pertenecer al grupo `input` y acceso a `/dev/uinput` | Ninguno especial (administrador solo para controlar ventanas elevadas) |

> **Limitación de la macro precisa en Linux:** el posicionamiento exacto del cursor depende de KDE
> (se lee la posición con un script de KWin). En otros escritorios la pestaña avisa de lo que falta.

## Uso rápido

### Linux (Nobara / Fedora KDE)

```bash
chmod +x instalar.sh
./instalar.sh
```

El script instala las dependencias, configura `uinput`, añade tu usuario al grupo `input`, copia la app a
`~/.local/share/autoclicker/` y crea la entrada «AutoClicker» en el menú. **Volver a ejecutarlo actualiza el programa**
(sobrescribe `autoclicker.py`) sin tocar tus datos.

La app se relanza sola con `sg input` si tu sesión aún no tiene activo el grupo `input`, así que no hace falta reiniciar.

### Windows

Instalador (recomendado): ejecuta `AutoClicker-Setup.exe`. Se instala para tu usuario, no pide administrador y **siempre
sobrescribe** una instalación anterior (no compara versiones). Para generarlo, ver [Compilar y empaquetar](#compilar-y-empaquetar).

Desde el código fuente:

```bat
py -m pip install PyQt6
py autoclicker_windows.py
```

## Atajos de teclado

| Tecla (por defecto) | Acción |
|---|---|
| **F6** | Iniciar / detener el autoclicker |
| **F7** | Iniciar / detener la reproducción del perfil de la última pestaña de macros abierta (*Macros* o *Macro precisa*). Con una grabación armada: empezar / terminar de grabar. En el gotero: capturar la posición del cursor sin hacer clic. |
| **Esc** (Windows, durante el gotero) | Cancelar el gotero |

Ambas teclas se pueden cambiar desde la interfaz y se guardan. No pueden ser la misma.

## Arquitectura

Cada plataforma es **un único archivo** autocontenido. Tienen la misma estructura y comparten, copiada, la parte de
interfaz; lo que cambia es el *backend* de entrada y salida.

```
autoclicker.py              Linux   (~3.900 líneas)
autoclicker_windows.py      Windows (~3.500 líneas)
instalar.sh                 instala / actualiza en Nobara
diagnostico.py              lista dispositivos de entrada y comprueba permisos (Linux)
compilar_windows.bat        .exe (y el instalador si hay Inno Setup) en un Windows real
construir_setup_wine.sh     .exe + instalador desde Linux con Wine
instalador.iss              script de Inno Setup 6
```

### Componentes y hilos

```
┌──────────────────────────── hilo de Qt (interfaz) ───────────────────────────┐
│  MainWindow ─ pestañas: AutoClicker · Macros · Macro precisa · Diseño        │
│       ▲                                                                      │
│       │ señales de Qt (clase Bridge) — nunca se toca la interfaz desde otro hilo
└───────┼──────────────────────────────────────────────────────────────────────┘
        │
 ┌──────┴────────────┐  ┌─────────────┐  ┌──────────────────┐  ┌───────────────┐
 │ Escucha global    │  │ ClickWorker │  │ MacroPlayer /    │  │ MacroRecorder │
 │ (teclas y ratón)  │  │ autoclicker │  │ PrecisePlayer    │  │ (eventos)     │
 └──────┬────────────┘  └──────┬──────┘  └────────┬─────────┘  └───────────────┘
        │                      └────────┬─────────┘
        ▼                               ▼
   entrada real                       Output  (salida sintética)
```

| Pieza | Linux | Windows |
|---|---|---|
| Escucha global | `HotkeyListener`: lee `/dev/input/event*` con `evdev` y `selectors` | `InputHooks`: `SetWindowsHookEx` de teclado (siempre) y de ratón (solo al grabar / gotero) |
| Salida | `Output`: tres dispositivos `uinput` virtuales (ratón, teclado y ratón absoluto bajo demanda) | `Output`: `SendInput` (ratón absoluto sobre el escritorio virtual, teclas por código de escaneo, texto Unicode) |
| Posición del cursor | `KWinProbe` (script de KWin + `journalctl`) y `PointerController` (dispositivo absoluto o lazo cerrado) | `WinProbe` / `WinPointer` (`GetCursorPos`, `SendInput` absoluto) |
| Eventos propios | Se ignoran los dispositivos cuyo nombre empieza por `AutoClicker` | Se ignoran los eventos con el indicador *injected* |
| Pegar texto | `wl-copy` + Ctrl+V | Eventos Unicode (no toca el portapapeles) |
| Gotero | El clic llega a la app; alternativa: tecla de macros | El clic se **captura y se traga**; Esc cancela |
| Selección de dispositivos | Sí (`DevicesDialog`) | No aplica (el gancho es global) |

### Clases principales (ambas plataformas, salvo indicación)

- `MainWindow` — ventana y estado global; enruta las teclas globales.
- `Bridge` — señales de Qt entre los hilos y la interfaz.
- `ClickWorker` — hilo del autoclicker.
- `Macro`, `MacroRecorder`, `MacroPlayer` — macros grabadas.
- `PreciseProfile`, `PrecisePlayer`, `PreciseEditor` — macros precisas (modelo, ejecución e interfaz).
- `TimelineStrip`, `TimelineView` — línea de tiempo multipista (pintura, selección, arrastre, zoom).
- `ThemeManager`, `build_palette`, `build_qss` — diseño claro / oscuro.
- Solo Linux: `Output`, `HotkeyListener`, `DevicesDialog`, `KWinProbe`, `PointerController`.
- Solo Windows: `Output`, `InputHooks`, `WinProbe`, `WinPointer`.

## Datos de usuario y formatos de archivo

| | Linux | Windows |
|---|---|---|
| Carpeta | `~/.config/autoclicker/` | `%APPDATA%\AutoClicker\` |
| Ajustes | `config.json` | `config.json` |
| Macros grabadas | `macros/<id>.json` | `macros\<id>.json` |
| Macros precisas | `precise/<id>.json` | `precise\<id>.json` |

Los perfiles de **Linux y Windows no son intercambiables**: Linux guarda eventos crudos de `evdev` con movimiento relativo
y Windows guarda eventos con posición absoluta y códigos de tecla virtual.

### `config.json`

```jsonc
{
  "hotkey": 64,              // tecla del autoclicker (código evdev en Linux, tecla virtual en Windows)
  "macro_hotkey": 65,
  "devices": ["…"],          // Linux: nombres de dispositivos para el autoclicker (ausente = automático)
  "macro_devices": ["…"],    // Linux: dispositivos para macros (ausente = automático)
  "last_macro": "id", "last_precise": "id",
  "theme": { "mode": "system|light|dark", "accent": "#3b82f6", "font_pt": 0 },
  "pointer": { "method": "abs|loop", "read_ms": 250, "gain_coarse": 1.0, "gain_fine": 1.0 }  // Windows: { "abs_err", "canvas" }
}
```

### Macro precisa (`precise/<id>.json`)

```jsonc
{
  "version": 1,
  "name": "Farmeo nivel 3",
  "canvas": { "w": 3840, "h": 1080, "n": 2, "vx": 0, "vy": 0 },   // lienzo con el que se crearon las coordenadas
  "opts":   { "loop": false, "repeats": 3, "pause_ms": 200 },
  "steps": [
    { "id": "a1b2c3d4", "kind": "click", "t": 0.1, "x": 812, "y": 455, "button": "left", "dur": 0.0 },
    { "id": "…",        "kind": "key",   "t": 1.0, "code": 17, "dur": 2.5 },        // mantener 2,5 s
    { "id": "…",        "kind": "text",  "t": 0.8, "text": "¡Hola, ñandú!" }
  ]
}
```

- `t` en segundos (0 – 3600), `dur` = tiempo que se mantiene pulsado (0 – 60 s; solo clics y teclas).
- Un paso con `dur > 0` se expande en *pulsar* y *soltar*, así que puede **solaparse** con otros pasos.
- Si el lienzo actual (tamaño, nº de monitores, origen) no coincide con `canvas`, la app **se niega a reproducir** y
  explica por qué.

### Macro grabada (`macros/<id>.json`)

`timeline` es una lista de `[t, tipo, datos]`:

| Tipo | Linux | Windows |
|---|---|---|
| `"i"` | fotograma de entrada: `[[type, code, value], …]` de `evdev` | — |
| `"k"` / `"m"` / `"b"` / `"w"` | — | tecla / movimiento absoluto / botón / rueda |
| `"as"` / `"ax"` | arranca / detiene el autoclicker (con su configuración) | igual |

Opciones: `loop`, `repeats`, `speed`, `pause_ms` y, según plataforma, `anchor` (Linux: lleva el cursor a la esquina
superior izquierda antes de grabar y reproducir) o `goto_start` (Windows: vuelve a la posición inicial).

## Ejecutar desde el código fuente

**Linux**

```bash
sudo dnf install python3-pyqt6 python3-evdev wl-clipboard qt6-qttools
python3 autoclicker.py
```

Necesita acceso a `/dev/uinput` y al grupo `input` (el instalador lo configura). Si tu sesión aún no tiene el grupo,
la app se relanza con `sg input`; para evitarlo al depurar, exporta `AUTOCLICKER_SG=1`.
`python3 diagnostico.py` lista los dispositivos y qué permisos tienes.

**Windows**

```bat
py -m pip install PyQt6
py autoclicker_windows.py
```

**Sin pantalla** (pruebas y capturas): `QT_QPA_PLATFORM=offscreen`.

## Pruebas

El proyecto se desarrolló con un banco de pruebas que **no necesita hardware real**:

| Suite | Comprobaciones | Qué cubre |
|---|---|---|
| `test_macros` | 30 | Grabador y reproductor de macros (Linux) |
| `test_listener` | 16 | Teclas globales, captura de tecla, detección de dispositivos |
| `test_loop` | 13 | Bucle / X veces, compatibilidad con perfiles antiguos |
| `test_theme` | 14 | Modo claro / oscuro / sistema, guardado |
| `test_precise_core` | 70 | Lector de KWin, colocación del cursor, reproductor, perfiles, duraciones |
| `test_precise_ui` | 131 | Línea de tiempo, editor, gotero, lienzo, navegación |
| `test_win` | 52 | Ganchos, grabador y reproductor de Windows |
| `test_win_precise` | 62 | Macro precisa en Windows (`SendInput`, gotero, texto Unicode) |
| **Total** | **388** | |

Técnica: un **escritorio simulado** (aceleración no lineal del puntero, monitores con origen negativo, dispositivo
absoluto que puede fallar), un **KWin falso** (`qdbus` / `journalctl`), y para Windows las DLL de la API
(`ctypes.WinDLL`) sustituidas por *mocks* que decodifican las estructuras `INPUT` y mueven un cursor simulado.
La interfaz se prueba en modo *offscreen* con `QTest` y se revisa con capturas (`widget.grab()`).

> **Estado:** estas pruebas se escribieron en un entorno de trabajo aparte y **todavía no están en el repositorio**.
> Añádelas en `tests/`. En `AGENTS.md` (sección «Pruebas») está descrito cómo recrear cada simulador.

## Compilar y empaquetar

### Windows, en un Windows real

```bat
compilar_windows.bat
```

Instala `PyQt6` y `PyInstaller`, genera `dist\AutoClicker.exe` y, si encuentra **Inno Setup 6**, también
`salida\AutoClicker-Setup.exe`.

### Windows, desde Linux con Wine

```bash
sudo dnf install wine winetricks cabextract curl
bash construir_setup_wine.sh             # .exe + instalador   → salida/AutoClicker-Setup.exe
bash construir_setup_wine.sh --solo-exe  # solo dist/AutoClicker.exe
bash construir_setup_wine.sh --limpiar   # borra el entorno de Wine del script
```

El script crea un entorno propio (`~/.wine-autoclicker`, Windows 10, VC++ 2022), instala Python 3.12.10, `PyQt6` y
`PyInstaller` dentro de Wine, compila el `.exe`, instala Inno Setup y compila `instalador.iss`. Los pasos se reutilizan en
las siguientes ejecuciones. Para actualizar la app: edita el `.py`, vuelve a ejecutar y reinstala con el nuevo Setup.

### Detalles del instalador (`instalador.iss`)

- `AppId` fijo (`{B7E0C6D2-5A41-4C0E-9C57-2F6D8A1E4B93}`): es lo que permite que una instalación nueva reemplace la
  anterior. **No lo cambies.**
- Instalación por usuario (`PrivilegesRequired=lowest`), `Flags: ignoreversion` (siempre sobrescribe) y cierre
  automático de la app abierta.
- Opciones: acceso directo en el escritorio y «ejecutar siempre como administrador» (ambas desmarcadas por defecto).
- Al desinstalar pregunta si borrar `%APPDATA%\AutoClicker`; por defecto se conserva.
- El archivo debe guardarse como **UTF-8 con BOM y saltos CRLF** (lleva tildes).

## Decisiones de diseño y limitaciones

- **Un archivo por plataforma.** Facilita instalar y empaquetar, pero hay código duplicado (~55 – 60 % de las líneas).
  El plan es extraer un núcleo común (ver [Hoja de ruta](#hoja-de-ruta)).
- **Wayland no expone la posición absoluta del ratón.** Las macros grabadas usan movimiento relativo, con el cursor
  anclado a una esquina para que sean repetibles. La macro precisa lee el cursor desde KWin y lo coloca con un
  dispositivo `uinput` absoluto o, si no es exacto en tu escritorio, con un **lazo cerrado** (mover → leer → corregir,
  con la aceleración del puntero aprendida). Un botón de calibración elige el método.
- **Precisión.** Con el dispositivo absoluto el objetivo es 0 px; con el lazo cerrado se acepta ±1 px.
- **No se usa `ydotool`:** ya hay dispositivos `uinput` propios, y `ydotool` mueve con desplazamientos relativos, que la
  aceleración del puntero desvía.
- **Windows: el texto se escribe con eventos Unicode** (admite ñ, acentos y emoji sin tocar el portapapeles). Algunas
  apps o juegos ignoran esa entrada.
- **Las teclas de macros no se «agarran»:** en Linux la tecla también llega a la app en foco, así que conviene elegir una
  que no haga nada (F6, F7, Pausa…).
- **Control de ventanas elevadas (Windows):** una app normal no puede ver ni controlar a otra ejecutada como
  administrador (UIPI). Hay una opción del instalador para ejecutar siempre como administrador.
- **Juegos:** los que capturan el ratón para mover la cámara ignoran los movimientos absolutos, y los que tienen anticheat
  pueden bloquear o sancionar las entradas simuladas.
- Las macros grabadas de Linux y Windows no son portables entre sistemas.

## Seguridad y privacidad

- Mientras grabas una macro, **lo que teclees queda guardado en texto plano** en el perfil. No grabes contraseñas.
- La versión de Windows usa un gancho global de teclado y simula entradas. Es el patrón que vigilan los antivirus, así que
  el `.exe` sin firmar puede marcarse como sospechoso (falso positivo); compílalo tú mismo desde el código.
- La app no usa red ni envía datos a ningún sitio.
- Pertenecer al grupo `input` en Linux permite leer eventos de todos los teclados; es el método estándar para escuchar
  teclas globales en Wayland.

## Contribuir

1. Cambia el código **en las dos plataformas** cuando afecte a la interfaz compartida (`TimelineStrip`, `TimelineView`,
   `PreciseEditor`, `ThemeManager`, `MainWindow`). Las partes específicas de cada sistema están marcadas arriba.
2. Todo lo que toque la interfaz desde un hilo de trabajo debe pasar por una señal de Qt (`Bridge` / `_EditorSignals`).
3. Los textos de la interfaz están en español.
4. No añadas dependencias sin necesidad: hoy solo se usan `PyQt6` y, en Linux, `evdev`.
5. Antes de abrir un PR, ejecuta las pruebas y revisa capturas de las pestañas modificadas en modo claro y oscuro.
6. Sé explícito sobre qué has probado en hardware real y qué solo con simulación.

Sugerencia de `.gitignore`:

```
__pycache__/
build/
dist/
salida/
.cache-wine/
*.spec
```

## Hoja de ruta

1. **Validar en hardware real** la macro precisa en Linux (método de cursor elegido por la calibración, latencia de
   KWin) y toda la versión de Windows (ganchos, `SendInput`, escalado de pantalla, instalador, proceso con Wine).
2. **Núcleo común**: extraer a un módulo compartido la interfaz, el modelo de perfiles y el reproductor; dejar un módulo
   por plataforma con la entrada / salida.
3. Pruebas dentro del repositorio y CI (suite en Linux; compilación del instalador en un *runner* de Windows).
4. Editor: abrir macros grabadas en el editor, deshacer / rehacer, copiar y pegar pasos, mover varios bloques a la vez,
   más tipos de paso (movimiento, rueda, espera, combinaciones de teclas, doble clic).
5. Empaquetado para Linux (RPM / Flatpak / AppImage), icono y firma de código en Windows.

## Licencia

Sin definir todavía. Añade un archivo `LICENSE` antes de publicar el repositorio.
