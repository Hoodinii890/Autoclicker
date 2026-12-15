#!/usr/bin/env bash
# Instalador / actualizador de AutoClicker para Nobara / Fedora KDE.
#
#   ./instalar.sh
#
# Vuelve a ejecutarlo cuando tengas un autoclicker.py nuevo: sobrescribe el programa instalado.
# Tus perfiles y ajustes NO se tocan: viven en ~/.config/autoclicker/
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/.local/share/autoclicker"

[ -f "$DIR/autoclicker.py" ] || { echo "No encuentro autoclicker.py junto a este script ($DIR)." >&2; exit 1; }

echo "==> Instalando dependencias..."
sudo dnf install -y python3-pyqt6 python3-evdev wl-clipboard qt6-qttools

echo "==> Configurando permisos de uinput..."
echo uinput | sudo tee /etc/modules-load.d/uinput.conf >/dev/null
sudo modprobe uinput
echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' \
  | sudo tee /etc/udev/rules.d/80-uinput.rules >/dev/null
sudo udevadm control --reload-rules
sudo udevadm trigger

echo "==> Añadiendo $USER al grupo input..."
sudo usermod -aG input "$USER"

echo "==> Instalando la aplicación (si ya estaba, se sobrescribe)..."
mkdir -p "$DEST" "$HOME/.local/share/applications"
cp "$DIR/autoclicker.py" "$DEST/autoclicker.py"
chmod +x "$DEST/autoclicker.py"

cat > "$HOME/.local/share/applications/autoclicker.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=AutoClicker
Comment=Autoclicker y macros
Exec=python3 $DEST/autoclicker.py
Icon=input-mouse
Terminal=false
Categories=Utility;
DESKTOP

echo
echo "Listo. Abre 'AutoClicker' desde el menú, o ejecuta: python3 $DEST/autoclicker.py"
echo
echo "  - Si AutoClicker estaba abierto, ciérralo y ábrelo de nuevo para usar la versión nueva."
echo "  - No hace falta reiniciar: la app se relanza sola con el grupo 'input' activo."
echo "    (Reiniciar solo sirve para que el grupo quede activo en toda tu sesión.)"
echo "  - Tus perfiles y ajustes siguen en ~/.config/autoclicker/ (no se han tocado)."
