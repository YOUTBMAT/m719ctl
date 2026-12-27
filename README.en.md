# m719ctl — Redragon M719 RGB PRO (Invader Pro) on Linux

[Versão em português (README.md)](README.md)

Unofficial Linux configuration tool, battery D-Bus service, and native GNOME Shell 45+ top-bar indicator for the **Redragon M719 RGB PRO (Invader Pro)** (`25A7:FA7E` 2.4 GHz dongle and `25A7:FAB0` USB-C cable).

> **Disclaimer & hardware safety:** Unofficial project not affiliated with Redragon; **use at your own risk**. Only `0x03` (`GetConnectStatus`) and `0x04` (`GetPower`) opcodes are allowed in the battery path; dangerous opcodes (`0x09` factory restore, `0x0D` receiver reset) are blocked in code and unit tests.

## Quick install (Fedora Silverblue / GNOME)

```sh
sh packaging/install-user.sh
sudo install -m 0644 packaging/99-m719-fedora.rules /etc/udev/rules.d/99-m719-fedora.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=hidraw --action=add
```

Log out and back in on Wayland so GNOME Shell loads `m719ctl-battery@youtbmat.github.io`.

## Usage

- `m719ctl gui` — GTK3 configuration window (buttons, 5 DPI stages, LED lighting, polling rate, top-bar toggle)
- `m719ctl battery [--json] [--watch SEC] [--raw] [--csv FILE]` — read battery (`08 04` `×10` scale confirmed at `0x09` = 90%, `08 03` sleep detection, `0x06` fallback)
- `m719ctl doctor` — inspect systemd service, `hidraw` nodes, D-Bus state, and GNOME extension status

## License & Credits

Licensed under **[GPL-3.0-or-later](LICENSE)**. Original implementation; protocol references from [jean-devbr/redragon-battery-monitor](https://github.com/jean-devbr/redragon-battery-monitor) (MIT), [rajchauhan28/redragon-mouse-linux](https://github.com/rajchauhan28/redragon-mouse-linux), [valentin-baron/m913ctl](https://github.com/valentin-baron/m913ctl), and [krisgfx9/Wireless-Device-Battery-Monitor](https://github.com/krisgfx9/Wireless-Device-Battery-Monitor).
