# m719ctl — Redragon M719 RGB PRO (Invader Pro) no Linux

Port do app oficial (Windows, `Redragon_M719RGB-PRO_Setup_v3_1`) para Linux, com interface
gráfica (GTK3, já vem no Linux Mint) e linha de comando. Sem dependências além do Python 3
e do GTK que o Mint já instala (`python3-gi`).

**Status v0.2:** o mapa de memória foi **validado no mouse real** (o `dump` do v0.1 fechou
todos os checksums) e a decodificação de DPI/LED/botões bate com os bytes lidos. As
**escritas** ainda não foram exercitadas no hardware por ninguém: por isso cada escrita salva
backup, confere lendo de volta e só então aplica. Teste uma coisa simples primeiro (ex.: cor
do LED) antes de mexer em botões.

## Instalação

```sh
sh packaging/install.sh      # regra udev (pede sudo) + atalho no menu + comando m719ctl
# desconecte e reconecte o mouse/dongle (a permissão só vale depois disso)
m719ctl list                 # ou: python3 -m m719ctl list
m719ctl gui                  # ou abra "Redragon M719 RGB PRO" no menu
```

Se o `dump` disser `Permission denied`, reconecte o dongle/ligue e desligue o mouse e tente de novo.

## Interface gráfica

Abas **Botões**, **DPI**, **Iluminação** e **Avançado**, cada uma com seu botão *Aplicar*.
Só o que você mudou é gravado. O botão de recarregar (canto superior esquerdo) relê o mouse.

- **Botões:** os 8 físicos (esquerdo, direito, roda, 2 laterais, disparo, DPI+, DPI−). Os
  demais registros da tabela (incluindo a troca de perfil) são preservados. O programa
  recusa uma tabela sem nenhum clique esquerdo, como o app oficial.
- **DPI:** 5 estágios (200–5000 passo 100; 5200–10000 passo 200) e a cor de cada um.
- **Iluminação:** Cor fixa, Respiração, Streaming, Desligado; cor, velocidade, brilho e o
  indicador de DPI (Desligado / Modo 1 / Modo 2).
- **Avançado:** polling rate (125/250/500/1000 Hz) e backup manual.

## Linha de comando

| Comando | O que faz |
|---|---|
| `dump [--save arq]` | lê e decodifica toda a configuração (somente leitura) |
| `buttons` / `button IDX AÇÃO` | ver / mudar um botão (`left right middle back forward dpi-up dpi-down dpi-loop none fire[:VEL[:CLIQUES]]`) |
| `led steady\|breathing\|streaming\|off [--color RRGGBB] [--speed 1-10] [--brightness 1-10]` | LED principal |
| `dpi D1 D2 D3 D4 D5` / `dpi-colors C1..C5` | estágios de DPI / cores |
| `polling 125\|250\|500\|1000` | polling rate |
| `dpi-effect off\|on\|1\|2` | indicador de DPI (`on` mantém o modo atual) |
| `backup` / `restore arq --yes` | salvar / restaurar |
| `battery` | status de energia (provisório — ver "Limitações") |
| `raw-read 0xADDR N`, `list`, `gui`, `probe` | depuração, dispositivos, interface gráfica, sondagem |

Globais: `--device /dev/hidrawN`, `--dry-run` (mostra os pacotes sem enviar), `--no-backup`.
Backups em `~/.local/share/m719ctl/backups/`.

## Limitações conhecidas

- **Bateria**: `m719ctl battery` / aba de status da GUI. O firmware só atualiza esse
  indicador em passos de 10% (mesmo comportamento do app oficial), então o número
  arredonda pro múltiplo de 10 mais próximo. **Ainda não confirmado**: em testes reais o
  valor ficou travado mesmo após uso prolongado — pode ser cache desde a última conexão.
  Rode `m719ctl battery --refresh` para testar (reenvia os mesmos bytes e relê, pra ver
  se força uma leitura nova) e veja `NOTAS-PROTOCOLO.md` para os detalhes.
- **Efeito Neon**: existe no app oficial, mas o código dele não foi confirmado; não é escrito.
- **Macros, atalhos de teclado e teclas multimídia** nos botões: ainda não implementados.
- Nomes dos botões *Disparo / DPI+ / DPI−* (índices 8, 10, 11) vêm das ações padrão e do
  `Cfg.ini`; se o rótulo não bater com o botão físico, me avise.
- Perfis (Mode1–3): não implementados.

## Testes

```sh
pip install pytest && python3 -m pytest -q                                    # protocolo, dispositivo, CLI
xvfb-run -a -s "-screen 0 760x640x24" python3 tests/gui_smoke.py            # GUI (precisa de xvfb + imagemagick)
```

## Instalação manual

Como alternativa ao script de instalação, é possível executar diretamente a partir da pasta:

```sh
python3 -m m719ctl list
python3 -m m719ctl gui
```

A interface gráfica requer os pacotes do Linux:

```sh
sudo apt install python3 python3-gi gir1.2-gtk-3.0
```

Para permitir acesso sem `sudo`, instale a regra udev fornecida:

```sh
sudo install -m 0644 packaging/99-m719.rules /etc/udev/rules.d/99-m719.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=hidraw --action=add
```

Pode ser necessário reconectar o mouse ou dongle. Em sistemas que não entram
automaticamente no grupo `plugdev`, o script `packaging/install.sh` cria o grupo e adiciona o
usuário atual.

## Desenvolvimento

Requisitos:

- Python 3.8 ou mais recente
- Linux com suporte a nós `hidraw`
- `pytest` para a suíte automatizada

```sh
python3 -m pip install --user -e .
python3 -m pip install --user pytest
python3 -m pytest -q
```

O projeto não envia dados pela rede. Ele lê e grava apenas os nós HID do dispositivo informado
ou detectado. Backups locais ficam em `~/.local/share/m719ctl/backups/`.

## Segurança e integridade

- Escritas são verificadas por leitura de volta antes do commit.
- Backups são criados automaticamente antes das mudanças, exceto em `--dry-run` ou
  `--no-backup`.
- A tabela de botões exige pelo menos a ação de clique esquerdo e protege os registros não
  decodificados.
- Os testes cobrem checksum, pacotes, confirmação de escrita, baterias e dados reais coletados
  do dispositivo.
- Não há manipulação automática de arquivos externos, execução de comandos a partir de dados
  do mouse ou credenciais armazenadas pelo programa.

## Solução de problemas

**Nenhum dispositivo encontrado**

- Confirme que o mouse/dongle está conectado.
- Execute `python3 -m m719ctl list`.
- O VID/PID esperado é `25a7:fab0` ou `25a7:fa7e`.

**Permission denied**

- Execute `sudo sh packaging/install.sh`.
- Reconecte o dispositivo.
- Saia e entre novamente no sistema caso o script informe que você entrou no grupo
  `plugdev`.

**Leitura ou escrita não responde**

- Feche o app oficial do Redragon antes de usar o `m719ctl`.
- Desligue e ligue o mouse ou reconecte o dongle.
- Faça um dump com `python3 -m m719ctl dump --save /tmp/m719-dump.bin`.
- Não use `restore` em outro modelo ou backup de outra configuração.

**Verifica a interface gráfica**

```sh
sudo apt install xvfb imagemagick
xvfb-run -a -s "-screen 0 760x640x24" python3 tests/gui_smoke.py
```

## Licença

Licença [GPL-3.0-or-later](https://www.gnu.org/licenses/gpl-3.0.html). Os achados de outros
projetos sobre a mesma família de chip (open-m711pro, m913-ctl) serviram de referência cruzada;
o código deste projeto é original.
