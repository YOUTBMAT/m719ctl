# m719ctl — Redragon M719 RGB PRO (Invader Pro) no Linux

[English version (README.en.md)](README.en.md)

Utilitário não oficial para configurar o mouse **Redragon M719 RGB PRO (Invader Pro)** no Linux (interface gráfica GTK3, CLI, serviço D-Bus de bateria e indicador nativo na barra superior do GNOME Shell).

> **Aviso legal e segurança de hardware:** projeto independente e não oficial, sem vínculo com a Redragon; **use por sua conta e risco**.
> - No caminho de bateria, apenas os opcodes `0x03` (`GetConnectStatus`) e `0x04` (`GetPower`) são permitidos.
> - Opcodes perigosos documentados na família `25A7` (`0x09` *factory restore* e `0x0D` *reset do receptor / troca de banco*) são explicitamente **proibidos no código** e verificados por testes automatizados.
> - Toda gravação de configuração cria backup automático em `~/.local/share/m719ctl/backups/` e lê de volta para conferência antes de aplicar.

## Hardware suportado

- **Dongle 2.4 GHz:** `25A7:FA7E`
- **Cabo USB-C:** `25A7:FAB0`
- Outros modelos/revisões (ex.: `3554:F5D5` / `3554:F55E`) **não** são suportados nem testados.

## Funcionalidades

- **Botões:** remapeamento dos 8 botões físicos (incluindo *Disparo rápido* com velocidade/cliques), preservando os demais registros e exigindo ao menos um clique esquerdo.
- **DPI:** 5 estágios (200–5000 passo 100; 5200–10000 passo 200) e cor de LED por estágio.
- **Iluminação:** Cor fixa, Respiração, Streaming (arco-íris), Desligado, velocidade, brilho e indicador de DPI.
- **Avançado:** polling rate USB (`125`/`250`/`500`/`1000` Hz), backup manual e opção para exibir a bateria na barra superior do GNOME.
- **Bateria real + GNOME Shell:** leitura via dongle e via cabo USB-C, detecção de mouse dormindo, cache persistente, notificações de bateria baixa (`≤ 20%`, rearme `+10%`), hotplug via `GUdev` (com seletor *Cabo USB-C / Dongle 2.4G* quando ambos estão plugados) e acompanhamento automático do tema claro/escuro do sistema.

<!-- TODO: adicionar screenshots (barra superior com ícone de mouse + %, menu do indicador e aba Avançado da GUI) -->

## Requisitos

- Linux com suporte a `hidraw`
- Python 3.8+
- **GUI e serviço D-Bus:** PyGObject (`gi`), GTK 3 (`Gtk-3.0`), `GLib`/`Gio`, e opcionalmente `GUdev-1.0` para hotplug instantâneo (já incluídos no Fedora Silverblue / Workstation com GNOME)
- **Indicador no topo:** GNOME Shell 45+ (testado no GNOME Shell 51.2, Wayland)

## Instalação

### Fedora Silverblue / Workstation (GNOME, sem `rpm-ostree`)

Tudo é instalado em `~/.local` e `~/.config`, sem modificar o sistema base:

```sh
sh packaging/install-user.sh
```

Para liberar acesso ao `/dev/hidraw*` sem `sudo` (regra `udev` com `TAG+="uaccess"` restrita a `25a7:fa7e` e `25a7:fab0`), execute os 3 comandos abaixo:

```sh
sudo install -m 0644 packaging/99-m719-fedora.rules /etc/udev/rules.d/99-m719-fedora.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=hidraw --action=add
```

> **Nota (Wayland / GNOME Shell):** em Wayland, o GNOME Shell só descobre ou recarrega uma extensão depois de **sair da sessão e entrar novamente**. Após relogar, habilite se necessário com `gnome-extensions enable m719ctl-battery@youtbmat.github.io`.

### Linux Mint / Ubuntu

```sh
sh packaging/install.sh      # regra udev (pede sudo) + atalho no menu + comando m719ctl
# desconecte e reconecte o mouse/dongle (a permissão só vale depois disso)
m719ctl list
m719ctl gui
```

## Uso

- **Interface gráfica:** `m719ctl gui` (ou `m719ctl gui --debug` para logs de descoberta e tema)
- **Diagnóstico completo:** `m719ctl doctor` (mostra serviço systemd, nós `hidraw` com `vid:pid`/tipo/`errno`, D-Bus, extensão ativa, config e cache)
- **Serviço de usuário:** `systemctl --user status m719ctl-battery.service`
- **Linha de comando:**

| Comando | O que faz |
|---|---|
| `battery [--json] [--watch SEG] [--raw] [--csv ARQ] [--probe] [--probe-connect]` | leitura de bateria, log CSV e sondagem (`08 04` / `08 03`) |
| `doctor` | diagnostica serviço, nós `hidraw`, D-Bus e extensão |
| `gui [--debug]` | abre a interface gráfica GTK3 |
| `list` | lista nós `hidraw` compatíveis (`usb-c` / `dongle`) |
| `dump [--save arq]` | lê e decodifica a configuração (somente leitura) |
| `buttons` / `button IDX AÇÃO` | ver / mudar ação de um botão (`left right middle back forward dpi-up dpi-down dpi-loop none fire[:VEL[:CLIQUES]]`) |
| `led steady\|breathing\|streaming\|off [--color RRGGBB] [--speed 1-10] [--brightness 1-10]` | LED principal |
| `dpi D1 D2 D3 D4 D5` / `dpi-colors C1..C5` | estágios de DPI / cores |
| `polling 125\|250\|500\|1000` | polling rate USB |
| `dpi-effect off\|on\|1\|2` | indicador de DPI |
| `backup` / `restore arq --yes` | salvar / restaurar backup |

Opções globais: `--device /dev/hidrawN`, `--dry-run`, `--no-backup`.

## Como funciona a bateria

1. **Leitura (`08 04` → `09 04`):** `GetPower` retorna 17 bytes (checksum `0x55`) com `byte[6]` em escala `×10` (`0..10` → `0..100%` em passos de 10%) e `byte[7]` indicando carregamento (`1` ou `2` no cabo USB-C). Escala **confirmada em hardware real** (`0x0a` = `100%` e `0x09` em `09 04 00 00 00 02 09 00 00 00 00 00 00 00 00 00 3d` = `90%`, batendo com o app oficial no Windows).
2. **Detecção de repouso (`08 03` → `09 03`):** no dongle 2.4 GHz, `GetConnectStatus` retorna `byte[6]=1` quando acordado e `0` quando dormindo/desligado (confirmado empiricamente; no cabo USB-C o mouse é tratado como acordado). Quando dormindo, a UI exibe o último valor salvo em `~/.cache/m719ctl/battery.json` com opacidade reduzida e indicação `"Dormindo · há X min"`.
3. **Fallback:** Feature Report `0x06` (`HIDIOCGFEATURE`), caso `09 04` falhe.
4. **Concorrência:** quando `m719ctl-battery.service` está ativo, GUI e CLI consultam a bateria via D-Bus (`org.m719ctl.Battery`); operações diretas no `hidraw` são serializadas com `flock`.

Detalhes completos de bytes, capturas e tabela de opcodes em [docs/battery-protocol.md](docs/battery-protocol.md).

## Resolução de problemas

- **Ver diagnóstico geral:** `m719ctl doctor`
- **Mouse dormindo / valor congelado:** mexa no mouse ou clique em *"Atualizar agora"* no menu da barra superior; no dongle, `08 04` devolve cache enquanto o mouse está em standby.
- **Serviço parado ou sem leitura:**
  ```sh
  systemctl --user restart m719ctl-battery.service
  journalctl --user -u m719ctl-battery -b
  ```
- **Logs da extensão GNOME Shell:**
  ```sh
  journalctl -f -o cat /usr/bin/gnome-shell
  ```
- **`Permission denied` no `/dev/hidraw*`:** aplique a regra `udev` em `/etc/udev/rules.d/99-m719-fedora.rules` (ou `99-m719.rules`) e reconecte o dongle/cabo.

## Testes

```sh
python3 -m pytest -q
xvfb-run -a -s "-screen 0 760x640x24" python3 tests/gui_smoke.py
```

## Changelog

- **v0.3.0:** leitura real de bateria (`08 04`/`08 03` + fallback `0x06`, escala `×10` confirmada em 90%), serviço D-Bus `m719ctl-battery.service`, extensão nativa GNOME Shell 45–51 com ícone simbólico de mouse, hotplug `GUdev`, seletor USB-C/dongle, tema claro/escuro automático e `m719ctl doctor`.
- **v0.2.0:** validação do mapa de memória no hardware real, CLI e GUI GTK3 para botões, DPI, LED e polling.

## Créditos e licença

Licença **[GPL-3.0-or-later](LICENSE)**.

Nenhum código de terceiros foi copiado; a implementação é original e baseada apenas na documentação de protocolo da família Compx/Areson (`25A7`) e referências abertas:
- [jean-devbr/redragon-battery-monitor](https://github.com/jean-devbr/redragon-battery-monitor) (MIT — arquitetura de referência e política de bateria baixa)
- [rajchauhan28/redragon-mouse-linux](https://github.com/rajchauhan28/redragon-mouse-linux) (`m693ctl`, `25A7:FA7B/FA7C`)
- [valentin-baron/m913ctl](https://github.com/valentin-baron/m913ctl) (`25A7:FA07/FA08`)
- [krisgfx9/Wireless-Device-Battery-Monitor](https://github.com/krisgfx9/Wireless-Device-Battery-Monitor) (`docs/areson.md`)
