@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo === AutoClicker: crear AutoClicker.exe y su instalador ===
echo.

where py >nul 2>nul
if errorlevel 1 (
    echo No se encontro Python. Instala Python 3.12 (64 bits) desde https://www.python.org/downloads/
    echo y marca la casilla "Add python.exe to PATH" durante la instalacion.
    pause
    exit /b 1
)

echo [1/4] Instalando dependencias...
py -m pip install --upgrade pip
py -m pip install PyQt6 pyinstaller
if errorlevel 1 goto error

echo.
echo [2/4] Compilando AutoClicker.exe...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist
py -m PyInstaller --noconfirm --clean --onefile --windowed --name AutoClicker autoclicker_windows.py
if errorlevel 1 goto error

echo.
echo [3/4] Buscando Inno Setup para crear el instalador...
set "ISCC="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"

if not defined ISCC goto sinInno
if not exist instalador.iss goto sinIss

echo [4/4] Creando el instalador...
"%ISCC%" instalador.iss
if errorlevel 1 goto error
echo.
echo Listo.
echo   Programa:   %~dp0dist\AutoClicker.exe
echo   Instalador: %~dp0salida\AutoClicker-Setup.exe
echo.
pause
exit /b 0

:sinInno
echo.
echo Listo: %~dp0dist\AutoClicker.exe
echo.
echo Para crear tambien el instalador, instala Inno Setup 6 (gratis):
echo   https://jrsoftware.org/isdl.php
echo y vuelve a ejecutar este archivo.
echo.
pause
exit /b 0

:sinIss
echo.
echo Listo: %~dp0dist\AutoClicker.exe
echo (No encuentro instalador.iss junto a este archivo, asi que no se creo el instalador.)
echo.
pause
exit /b 0

:error
echo.
echo Algo salio mal. Revisa los mensajes de arriba.
pause
exit /b 1
