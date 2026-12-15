@echo off
rem Compila autoclicker_windows.py a una carpeta con AutoClicker.exe usando Nuitka.
rem Ejecutar en Windows con Python 3.12 o 3.13 instalado (python.org, marcar "Add to PATH").
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 (
    echo No se encontro Python. Instala Python 3.12 desde https://www.python.org/downloads/
    pause
    exit /b 1
)

py -3.12 -m venv .venv-build 2>nul || py -3 -m venv .venv-build
call .venv-build\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install nuitka PyQt6 zstandard ordered-set
if errorlevel 1 goto fail

python -m nuitka ^
  --standalone ^
  --enable-plugin=pyqt6 ^
  --mingw64 ^
  --assume-yes-for-downloads ^
  --windows-console-mode=disable ^
  --output-dir=dist ^
  --output-filename=AutoClicker.exe ^
  --company-name="AutoClicker" ^
  --product-name="AutoClicker" ^
  --file-description="AutoClicker y macros" ^
  --file-version=1.0.0.0 ^
  --product-version=1.0.0.0 ^
  autoclicker_windows.py
if errorlevel 1 goto fail

echo.
echo Listo. El programa esta en: dist\autoclicker_windows.dist\AutoClicker.exe
echo Distribuye TODA la carpeta autoclicker_windows.dist (por ejemplo en un .zip).
pause
exit /b 0

:fail
echo.
echo Algo fallo. Revisa los mensajes de arriba.
pause
exit /b 1
