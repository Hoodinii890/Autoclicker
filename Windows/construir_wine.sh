#!/usr/bin/env bash
# Compila autoclicker_windows.py a un .exe de Windows desde Linux, usando Wine + Nuitka.
# Sin probar en tu maquina: si el instalador de Python falla bajo Wine, compila en Windows.
set -euo pipefail
cd "$(dirname "$0")"

export WINEPREFIX="$PWD/.wine-build"
export WINEARCH=win64
export WINEDEBUG=-all

PYVER=3.12.8
PYEXE="python-${PYVER}-amd64.exe"

command -v wine >/dev/null || { echo "Instala wine primero."; exit 1; }

if [ ! -f "$PYEXE" ]; then
    curl -fLO "https://www.python.org/ftp/python/${PYVER}/${PYEXE}"
fi

wineboot -u
PY="$(find "$WINEPREFIX" -iname python.exe 2>/dev/null | head -n1 || true)"
if [ -z "$PY" ]; then
    wine "$PYEXE" /quiet InstallAllUsers=0 Include_launcher=0 Include_test=0
    PY="$(find "$WINEPREFIX" -iname python.exe | head -n1)"
fi
[ -n "$PY" ] || { echo "No se pudo instalar Python en Wine."; exit 1; }

wine "$PY" -m pip install --upgrade pip
wine "$PY" -m pip install nuitka PyQt6 zstandard ordered-set pefile

wine "$PY" -m nuitka \
  --standalone \
  --enable-plugin=pyqt6 \
  --mingw64 \
  --experimental=force-dependencies-pefile \
  --assume-yes-for-downloads \
  --windows-console-mode=disable \
  --output-dir=dist \
  --output-filename=AutoClicker.exe \
  --company-name="AutoClicker" \
  --product-name="AutoClicker" \
  --file-description="AutoClicker y macros" \
  --file-version=1.0.0.0 \
  --product-version=1.0.0.0 \
  autoclicker_windows.py

echo
echo "Listo: dist/autoclicker_windows.dist/AutoClicker.exe"
