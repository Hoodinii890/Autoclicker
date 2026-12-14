#!/usr/bin/env bash
# ============================================================================
#  Genera AutoClicker-Setup.exe (el instalador de Windows) desde Linux con Wine.
#
#    bash construir_setup_wine.sh             compila el .exe y el instalador
#    bash construir_setup_wine.sh --solo-exe  solo dist/AutoClicker.exe (sin instalador)
#    bash construir_setup_wine.sh --limpiar   borra el entorno de Wine de este script
#
#  Pone en una carpeta (junto a este script):  autoclicker_windows.py  e  instalador.iss
#  Resultado:  salida/AutoClicker-Setup.exe
#
#  Lo que hace, una sola vez (después reutiliza lo instalado):
#    1) crea un entorno de Wine propio, como Windows 10, con las librerías de Visual C++
#    2) instala Python 3.12 de Windows dentro de ese Wine, con PyQt6 y PyInstaller
#    3) convierte autoclicker_windows.py en dist/AutoClicker.exe
#    4) instala Inno Setup dentro de Wine y compila instalador.iss
# ============================================================================
set -euo pipefail

# 3.12.10 es la ÚLTIMA 3.12 con instalador de Windows; las siguientes solo traen código fuente. No subir.
PY_VERSION="${PY_VERSION:-3.12.10}"
INNO_URL="${INNO_URL:-https://jrsoftware.org/download.php/is.exe}"
WINE="${WINE:-wine}"

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export WINEPREFIX="${WINEPREFIX:-$HOME/.wine-autoclicker}"
export WINEARCH=win64
export WINEDEBUG=-all
export WINEDLLOVERRIDES="mscoree,mshtml="      # evita los avisos de instalar Mono/Gecko
CACHE="$DIR/.cache-wine"
PY_UNIX="$WINEPREFIX/drive_c/Python312/python.exe"
PY_WIN='C:\Python312'
ISCC_UNIX="$WINEPREFIX/drive_c/Program Files (x86)/Inno Setup 6/ISCC.exe"

paso()  { printf '\n==> %s\n' "$*"; }
aviso() { printf '   [aviso] %s\n' "$*"; }
falla() { printf '\n[ERROR] %s\n' "$*" >&2; exit 1; }
trap 'printf "\n[ERROR] El script se detuvo en la línea %s.\n" "$LINENO" >&2' ERR

descarga() {   # descarga URL DESTINO  (si ya está en la caché, no vuelve a bajarlo)
  local url="$1" dest="$2"
  [ -s "$dest" ] && return 0
  mkdir -p "$(dirname "$dest")"
  curl -fL --retry 3 -o "$dest.part" "$url" \
    || falla "No se pudo descargar $url
        Descárgalo a mano y guárdalo como: $dest"
  mv "$dest.part" "$dest"
}

pyw() { "$WINE" "$PY_UNIX" "$@"; }       # ejecuta el Python de Windows dentro de Wine

# ---------------------------------------------------------------- opciones
SOLO_EXE=0
case "${1:-}" in
  --limpiar)
    paso "Borrando $WINEPREFIX y la caché"
    rm -rf "$WINEPREFIX" "$CACHE"
    echo "Listo."; exit 0 ;;
  --solo-exe) SOLO_EXE=1 ;;
  "") ;;
  *) falla "Opción desconocida: $1  (usa --solo-exe o --limpiar)" ;;
esac

# ---------------------------------------------------------------- comprobaciones
faltan=()
for c in "$WINE" curl winetricks; do command -v "$c" >/dev/null 2>&1 || faltan+=("$c"); done
if [ "${#faltan[@]}" -gt 0 ]; then
  falla "Faltan programas: ${faltan[*]}
        En Nobara / Fedora:   sudo dnf install wine winetricks cabextract curl"
fi
[ -f "$DIR/autoclicker_windows.py" ] || falla "No encuentro autoclicker_windows.py junto a este script ($DIR)."
if [ "$SOLO_EXE" -eq 0 ]; then
  [ -f "$DIR/instalador.iss" ] || falla "No encuentro instalador.iss junto a este script ($DIR)."
fi

# ---------------------------------------------------------------- 1) entorno de Wine
if [ ! -d "$WINEPREFIX/drive_c" ]; then
  paso "Creando el entorno de Wine en $WINEPREFIX (puede tardar un minuto)"
  "$WINE" wineboot -u >/dev/null 2>&1 || true
fi
paso "Configurando Wine como Windows 10 (los Python modernos no arrancan en Windows 7)"
winetricks -q win10 >/dev/null 2>&1 || aviso "No se pudo fijar Windows 10 con winetricks; si Python no se instala, ejecuta: winecfg"
if [ ! -f "$WINEPREFIX/.vcrun2022-ok" ]; then
  paso "Instalando las librerías de Visual C++ 2022 (las necesita PyQt6; descarga unos 25 MB)"
  winetricks -q vcrun2022 || falla "winetricks no pudo instalar vcrun2022. Revisa tu conexión y vuelve a ejecutar."
  touch "$WINEPREFIX/.vcrun2022-ok"
fi

# ---------------------------------------------------------------- 2) Python + PyQt6 + PyInstaller
if [ ! -f "$PY_UNIX" ]; then
  paso "Instalando Python $PY_VERSION de Windows dentro de Wine"
  descarga "https://www.python.org/ftp/python/$PY_VERSION/python-$PY_VERSION-amd64.exe" "$CACHE/python-$PY_VERSION-amd64.exe"
  "$WINE" "$CACHE/python-$PY_VERSION-amd64.exe" /quiet InstallAllUsers=0 "TargetDir=$PY_WIN" \
    PrependPath=0 Include_launcher=0 Include_test=0 Include_doc=0 Include_tcltk=0 Shortcuts=0 Include_pip=1 || true
  [ -f "$PY_UNIX" ] || falla "El instalador de Python no dejó $PY_UNIX.
        Prueba:  WINEPREFIX=\"$WINEPREFIX\" winecfg   (pon «Windows 10») y vuelve a ejecutar este script."
fi
paso "Instalando PyQt6 y PyInstaller en el Python de Wine"
pyw -m pip install --disable-pip-version-check --upgrade pip
pyw -m pip install --disable-pip-version-check PyQt6 pyinstaller

# ---------------------------------------------------------------- 3) el .exe
paso "Compilando dist/AutoClicker.exe"
cd "$DIR"
rm -rf build dist AutoClicker.spec
pyw -m PyInstaller --noconfirm --clean --onefile --windowed --name AutoClicker autoclicker_windows.py
[ -f "$DIR/dist/AutoClicker.exe" ] || falla "PyInstaller no generó dist/AutoClicker.exe. Mira los mensajes de arriba."

if [ "$SOLO_EXE" -eq 1 ]; then
  paso "Listo (solo el .exe)"
  ls -lh "$DIR/dist/AutoClicker.exe"
  exit 0
fi

# ---------------------------------------------------------------- 4) el instalador
if [ ! -f "$ISCC_UNIX" ]; then
  paso "Instalando Inno Setup dentro de Wine"
  descarga "$INNO_URL" "$CACHE/innosetup.exe"
  "$WINE" "$CACHE/innosetup.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- || true
  [ -f "$ISCC_UNIX" ] || falla "No se instaló Inno Setup (falta $ISCC_UNIX)."
fi
paso "Compilando el instalador"
mkdir -p "$DIR/salida"
(cd "$DIR" && "$WINE" "$ISCC_UNIX" instalador.iss)
[ -f "$DIR/salida/AutoClicker-Setup.exe" ] || falla "Inno Setup no generó salida/AutoClicker-Setup.exe."

paso "¡Listo!"
ls -lh "$DIR/dist/AutoClicker.exe" "$DIR/salida/AutoClicker-Setup.exe"
echo
echo "Copia salida/AutoClicker-Setup.exe a tu PC con Windows y ejecútalo."
echo "Para actualizar la app más adelante: vuelve a ejecutar este script y reinstala con el nuevo Setup."
