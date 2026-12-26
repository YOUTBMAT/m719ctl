#!/bin/sh
# Instala a regra udev (sudo) e cria o atalho no menu + comando `m719ctl` (sem sudo).
# Rode a partir da pasta do projeto: sh packaging/install.sh
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
DIR="$(dirname "$HERE")"

NEED_RELOGIN=0
if [ -z "$SKIP_UDEV" ]; then
    sudo install -m 0644 "$HERE/99-m719.rules" /etc/udev/rules.d/99-m719.rules
    if ! getent group plugdev >/dev/null; then
        sudo groupadd plugdev
    fi
    if ! id -nG "$USER" | grep -qw plugdev; then
        sudo usermod -aG plugdev "$USER"
        NEED_RELOGIN=1
    fi
    sudo udevadm control --reload-rules
    sudo udevadm trigger --subsystem-match=hidraw --action=add
fi

BIN="$HOME/.local/bin"
APPS="$HOME/.local/share/applications"
mkdir -p "$BIN" "$APPS"
cat > "$BIN/m719ctl" <<LAUNCHER
#!/bin/sh
PYTHONPATH="$DIR" exec python3 -m m719ctl "\$@"
LAUNCHER
chmod +x "$BIN/m719ctl"
cat > "$APPS/m719ctl.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Redragon M719 RGB PRO
Comment=Configurar botões, DPI e iluminação do mouse
Exec=$BIN/m719ctl gui
Icon=input-mouse
Terminal=false
Categories=Settings;HardwareSettings;
DESKTOP

echo "Pronto. Desconecte e reconecte o mouse (ou o dongle) para a regra udev valer."
if [ "$NEED_RELOGIN" = "1" ]; then
    echo "Você foi adicionado ao grupo plugdev agora — isso só vale a partir do PRÓXIMO login."
    echo "Saia e entre de novo (ou reinicie) antes de usar o m719ctl."
fi
echo "Abra pelo menu (Redragon M719 RGB PRO) ou rode:  $BIN/m719ctl gui"
