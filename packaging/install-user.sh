#!/bin/sh
# Instalador de usuário para Fedora Silverblue (SEM sudo).
# Instala em ~/.local e ~/.config: comando m719ctl, atalho .desktop,
# serviço systemd --user e extensão GNOME Shell.
set -e

HERE="$(cd "$(dirname "$0")" && pwd)"
DIR="$(dirname "$HERE")"
EXT_UUID="m719ctl-battery@youtbmat.github.io"

BIN="$HOME/.local/bin"
APPS="$HOME/.local/share/applications"
SYSTEMD_USER="$HOME/.config/systemd/user"
EXT_DIR="$HOME/.local/share/gnome-shell/extensions/$EXT_UUID"

mkdir -p "$BIN" "$APPS" "$SYSTEMD_USER" "$EXT_DIR"

cat > "$BIN/m719ctl" <<LAUNCHER
#!/bin/sh
PYTHONPATH="$DIR" exec python3 -m m719ctl "\$@"
LAUNCHER
chmod +x "$BIN/m719ctl"

cat > "$APPS/m719ctl.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Redragon M719 RGB PRO
Comment=Configurar botões, DPI, iluminação e bateria do mouse
Exec=$BIN/m719ctl gui
Icon=input-mouse
Terminal=false
Categories=Settings;HardwareSettings;
DESKTOP

sed "s|ExecStart=/usr/bin/python3 -m m719ctl.service|Environment=PYTHONPATH=$DIR\nExecStart=/usr/bin/python3 -m m719ctl.service|" \
    "$HERE/systemd/m719ctl-battery.service" > "$SYSTEMD_USER/m719ctl-battery.service"

cp "$HERE/gnome-extension/$EXT_UUID/metadata.json" "$EXT_DIR/"
cp "$HERE/gnome-extension/$EXT_UUID/extension.js" "$EXT_DIR/"
cp "$HERE/gnome-extension/$EXT_UUID/stylesheet.css" "$EXT_DIR/"
mkdir -p "$EXT_DIR/icons"
cp "$HERE/gnome-extension/$EXT_UUID/icons/"*.svg "$EXT_DIR/icons/"

GIT_HASH="$(git -C "$DIR" rev-parse --short HEAD 2>/dev/null || echo unknown)"
cat > "$EXT_DIR/build.json" <<BUILDJSON
{"commit": "$GIT_HASH", "installed_at": "$(date -Iseconds)"}
BUILDJSON

systemctl --user daemon-reload
systemctl --user enable --now m719ctl-battery.service

if command -v gnome-extensions >/dev/null 2>&1; then
    gnome-extensions enable "$EXT_UUID" 2>/dev/null || \
        echo "Nota (Wayland): saia e entre novamente na sessão e rode: gnome-extensions enable $EXT_UUID"
fi

echo ""
echo "Instalação de usuário concluída!"
echo "Para permissão hidraw sem sudo (regra udev TAG+=\"uaccess\" para 25a7:fa7e e 25a7:fab0), rode:"
echo ""
echo "  sudo install -m 0644 \"$HERE/99-m719-fedora.rules\" /etc/udev/rules.d/99-m719-fedora.rules"
echo "  sudo udevadm control --reload-rules"
echo "  sudo udevadm trigger --subsystem-match=hidraw --action=add"
echo ""
echo "Em Wayland, saia da sessão e entre novamente para o GNOME Shell detectar a nova extensão."
