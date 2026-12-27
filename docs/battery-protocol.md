# Protocolo de bateria — Redragon M719 RGB PRO

Comparação entre a implementação de referência
[`jean-devbr/redragon-battery-monitor`](https://github.com/jean-devbr/redragon-battery-monitor)
(v0.6.1, MIT) e o hardware suportado pelo `m719ctl`.

> **Descoberta crítica:** existem **duas revisões de hardware diferentes** do
> Redragon M719 RGB PRO, com VID/PID, descritores HID e mecanismos de I/O
> distintos — e o pacote `08 04 00 ... 49` **colide** com o `OP_COMMIT` do
> `m719ctl` na revisão `25A7`. **Nunca** envie `08 04` via `HIDIOCSFEATURE`
> para dispositivos `25A7:*`.

## 1. VID/PID e localização do dispositivo

### Referência (`redragon-battery-monitor` — MIT)
- **VID:** `0x3554` (`src/redragon_monitor/device/infrastructure/models/redragon_m719/redragon_m719.py:7`)
- **PID receptor 2.4 GHz:** `0xF5D5` (`redragon_m719.py:9`)
- **PID cabo USB-C:** `0xF55E` (`redragon_m719.py:8`)
- **Ordem de preferência:** cabo USB-C antes do receptor (`redragon_m719.py:19`, `sysfs_device_detector.py:29`).
- **Interface alvo:** `bInterfaceNumber == 01` na regra udev (`packaging/udev/70-redragon-m719.rules:2`). Em tempo de execução, faz varredura em `/sys/bus/hid/devices/0003:*` (`sysfs_device_detector.py:11-12,27`) e valida o `report_descriptor` com `VendorReportMatcher`:
  - `Usage Page == 0xFF02` (`redragon_m719.py:10`)
  - `Report ID == 0x08` (`redragon_m719.py:11`)
  - Tamanho `16 bytes` (128 bits) (`redragon_m719.py:12`, `vendor_report_matcher.py:10`)
  - **Exige Input E Output** no mesmo report (`vendor_report_matcher.py:29-32`).

### Hardware atual do `m719ctl`
- **VID:** `0x25A7` (`m719ctl/transport.py:9`)
- **PID receptor 2.4 GHz:** `0xFA7E` (`m719ctl/transport.py:11`, confirmado via sysfs neste host)
- **PID cabo USB-C:** `0xFAB0` (`m719ctl/transport.py:11`)
- **Descritor real de `/dev/hidraw1` (`25a7:fa7e`) neste host:**
  - `06 01 ff 09 00 a1 01 85 09 09 00 95 10 75 08 15 00 26 ff 00 81 02 c0`
    → Usage Page `0xFF01`, Report ID `0x09`, **Input**, 16 bytes (+1 ID = 17).
  - `06 04 ff 09 02 a1 01 85 06 09 02 15 00 26 ff 00 75 08 95 07 b1 02 c0`
    → Usage Page `0xFF04`, Report ID `0x06`, **Feature**, 7 bytes (+1 ID = 8).
  - `06 02 ff 09 02 a1 01 85 08 09 02 15 00 26 ff 00 75 08 95 10 b1 02 c0`
    → Usage Page `0xFF02`, Report ID `0x08`, **Feature apenas** (sem Input/Output), 16 bytes (+1 ID = 17).
- Nota: o descritor de referência `3554:F5D5/F55E` **também** contém Report ID `0x06` Feature (Usage Page `0xFF04`, 7 bytes) no final (`tests/conftest.py:9,16`), mas o `redragon-battery-monitor` usa o Report ID `0x08` Input/Output.

## 2. Mecanismo de I/O

| Revisão | Mecanismo | Report ID | Tamanho |
|---|---|---|---|
| `3554:F5D5` / `F55E` (Jean) | `os.write(fd, pkt)` / `os.read(fd, 64)` no `/dev/hidraw*` (`hidraw_transport.py:8,26-34`) | `0x08` (Input/Output) | 17 bytes (`compx_packet_layout.py:3`) |
| `25A7:FA7E` / `FAB0` (m719ctl) | `ioctl(HIDIOCGFEATURE)` (fallback `HIDIOCGINPUT`) (`m719ctl/transport.py:68-86`, `m719ctl/device.py:113-129`) | `0x06` (Feature) | 9 bytes lidos (`m719ctl/protocol.py:310`) |

Na referência, o fd é aberto com `O_RDWR | O_CLOEXEC` (`hidraw_transport.py:17`), drena relatórios pendentes com `select(..., 0)` (`hidraw_transport.py:45-48`), escreve os 17 bytes e lê em loop até encontrar um pacote que satisfaça `is_response()`.

## 3. Bytes do request e formato da resposta

### Revisão `3554:F5D5` / `F55E` (Jean)
- **Request (17 bytes):** `08 04 00 00 00 00 00 00 00 00 00 00 00 00 00 00 49`
  - `[0]` = `0x08` (Report ID) (`compx_packet_layout.py:2,8`)
  - `[1]` = `0x04` (`CMD_POWER`) (`compx_packet_layout.py:6,9`)
  - `[2..15]` = `0x00` (`compx_power_query.py:10`)
  - `[16]` = checksum `(0x55 - sum(body[:16])) & 0xFF` (`compx_checksum.py:8`)
- **Resposta (17 bytes):**
  - `[0]` = `0x08`, `[1]` = `0x04` (`compx_power_response_parser.py:12`)
  - `[2]` = `0x00` (`STATUS_OK`; outro valor gera erro) (`compx_packet_layout.py:7,10`, `compx_power_response_parser.py:33-34`)
  - `[6]` = percentual `0..100` em passos de 5% (`compx_packet_layout.py:11,16`, `README.md:94`)
  - `[7]` = flag de carregamento: `0` = bateria, `1` = carregando, `2` = cheio/conectado; `>2` rejeitado (`compx_packet_layout.py:12,17-18`, `compx_power_response_parser.py:22,37-38`)
  - `[8:10]` = tensão em mV, uint16 big-endian (`compx_power_response_parser.py:24`)
  - `[16]` = checksum `(0x55 - sum(resp[:16])) & 0xFF` (`compx_checksum.py:10-11`)
- **Exemplos reais capturados** (`tests/conftest.py:21-22`):
  - Sem fio (100%, 4137 mV): `08 04 00 00 00 02 64 00 10 29 00 00 00 00 00 00 aa`
  - Carregando (95%, 4187 mV): `08 04 00 00 00 02 5f 01 10 5b 00 00 00 00 00 00 7c`

### Revisão `25A7:FA7E` / `FAB0` (m719ctl)
- **Request:** nenhum pacote `write()`/`HIDIOCSFEATURE` — apenas leitura `HIDIOCGFEATURE` do Report ID `0x06` (`m719ctl/device.py:120`).
- **Resposta (9 bytes):** `[06][00][status][pct][pct2][pct3][xx][xx][xx]` (`m719ctl/protocol.py:298-311`)
  - `[2]` = `0x00` com fio (carregando/conectado), `0x02` sem fio (na bateria)
  - `[3]` = percentual bruto (0–100); `m719ctl` arredondava para passos de 10%
  - `[6:9]` = constantes `c4 8b a3`
- **Exemplos reais capturados:**
  - Sem fio neste host (`25a7:fa7e`, `/dev/hidraw1`): `06 00 02 64 64 64 c4 8b a3`
  - Com fio (`NOTAS-PROTOCOLO.md:77`): `06 00 00 00 00 00 c4 8b a3`

## 4. Tabela comparativa de opcodes (`25A7` e `3554`) e origem do `OP_COMMIT` no `m719ctl`

Fontes comparadas (somente leitura, nenhum frame novo enviado ao mouse):
- **m719ctl (`25A7:FA7E/FAB0`)**: [m719ctl/protocol.py](file:///var/home/youtbmat/Documentos/m719ctl/m719ctl/protocol.py) e [NOTAS-PROTOCOLO.md](file:///var/home/youtbmat/Documentos/m719ctl/NOTAS-PROTOCOLO.md) (análise estática do `OemDrv.exe` v3.1).
- **m693ctl (`25A7:FA7B/FA7C`)**: `rajchauhan28/redragon-mouse-linux` (`PROTOCOL.md`, `m693/device.py`, `tests/test_battery.py`). Família mais próxima do `25A7:FA7E`.
- **m913ctl (`25A7:FA07/FA08`)**: `valentin-baron/m913ctl` (`src/protocol.rs`, `src/device.rs`).
- **Wireless-Device-Battery-Monitor (`25A7:FA07/FA08`)**: `krisgfx9/Wireless-Device-Battery-Monitor` (`docs/areson.md`, captura Windows do M915RGB-WL).
- **redragon-battery-monitor (`3554:F5D5/F55E`)**: `jean-devbr/redragon-battery-monitor` (referência original, I/O via `os.write` no Report `0x08`).

| Opcode (`byte[1]`) | `m719ctl` (`25A7:FA7E/FAB0`) | `m693ctl` (`25A7:FA7B/FA7C`) | `m913ctl` / `areson.md` (`25A7:FA07/FA08`) | `jean-devbr` (`3554:F5D5/F55E`) |
|---|---|---|---|---|
| `0x01` | "Handshake" (`0x4431B0`, não usado) | `CheckPsd` (nonce + CID/MID) | — | — |
| `0x02` | "cmd 2" (não usado) | `TellDrvStatus(on)` (keepalive, evita standby ~20s) | `QUERY_SOFTWARE_RUNNING` (evita standby ~20s) | — |
| `0x03` | "cmd 3" (não usado) | `GetConnectStatus` (local do receptor; `resp[5]=1` se ligado e acordado) | `QUERY_ONLINE` / `GetConnectStatus` (`1` = online) | — |
| **`0x04`** | **`OP_COMMIT`** ("aplicar", `0x4434E0`) | **`GetPower`** (`resp[5]` = 0–100%, `resp[6]` = charging; receptor responde cache se offline) | **`GetPower`** (`resp[5]` = **0–10** ×10%, `resp[6]` = charging) | **`CMD_POWER`** (`os.write` 0x08; `resp[6]` = 0–100, `resp[7]` = charging, `resp[8:10]` = mV) |
| `0x05` / `0x06` | — | Pareamento RF 2.4G (`fa7c` apenas; `fa7b` rejeita com `0x01`) | — | — |
| `0x07` | `OP_WRITE` | `WriteEEPROM` (efeito imediato, sem commit) | `0x07` write (sem commit) | — |
| `0x08` | `OP_READ` | `ReadEEPROM` | `0x08` read | — |
| `0x09` | — | **PROIBIDO no código:** Factory restore (`0x411959`) | — | — |
| `0x0A` | — | Evento não solicitado (DPI/perfil) | — | — |
| `0x0D` | — | **PROIBIDO no código:** Reset receptor / troca banco | — | — |
| `0x0E` / `0x10` | — | `GetCurProfile` / Set profile | — | — |

### De onde o `m719ctl` tirou `08 04 = OP_COMMIT`?

Em [NOTAS-PROTOCOLO.md](file:///var/home/youtbmat/Documentos/m719ctl/NOTAS-PROTOCOLO.md#L21), a análise estática do `OemDrv.exe` v3.1 encontrou a função `0x4434E0` enviando o opcode `0x04` (pacote `08 04 00 ... 49`) e **interpretou** essa chamada como `OP_COMMIT` ("aplicar configuração").
Porém, nas **quatro** referências independentes da mesma família de chip Compx/Areson (`m693ctl`, `m913ctl`, `areson.md` e `redragon-battery-monitor`):
- **`0x04` é `GetPower`** (consulta de bateria);
- **`WriteEEPROM` (`0x07`) tem efeito imediato** e não existe etapa de commit separada (`m693ctl/PROTOCOL.md`, `m913ctl/src/device.rs`).

### Regra de segurança e protocolo adotado no `m719ctl` (`25A7:FA7E/FAB0`)

- **Fonte principal (`08 04` → `09 04`):** confirmado em hardware real (`25a7:fa7e` e `25a7:fab0`):
  - `TX`: `08 04 00 00 00 00 00 00 00 00 00 00 00 00 00 00 49`
  - `RX`: `09 04 00 00 00 02 0a 00 00 00 00 00 00 00 00 00 3c` (dongle 100%, checksum `0x55`)
  - No cabo (`25a7:fab0`), `byte[6]` mantém o nível e `byte[7] == 1` (`charging=True`).
  - **Escala x10 (`0..10 → 0..100%`) marcada como PROVISÓRIA** até observarmos `0x09` (90%) na descarga real.
- **Fallback:** Report `0x06` (`HIDIOCGFEATURE`), caso `09 04` falhe.
- **Detecção de repouso (`08 03` → `09 03`, CONFIRMADA):** `GetConnectStatus` (`08 03 00 ... 4a`). Confirmado empiricamente no hardware:
  - No dongle (`25a7:fa7e`): `byte[6] == 1` com o mouse em uso/acordado e `byte[6] == 0` ~5–10 s após a última leitura acordada, sem voltar sozinho (checksums válidos); consultar `08 03` a cada 5 s **não** mantém o mouse acordado.
  - No cabo (`25a7:fab0`): `byte[6] == 1` em todas as 12 leituras testadas.
  - Quando `online == False` (`byte[6] == 0`), marca `stale=True` e usa o último valor salvo em `~/.cache/m719ctl/battery.json` (sem sobrescrever o cache). Se não existir cache local, lê o último valor em cache do próprio dongle (`08 04`) com `stale=True` e `updated_at=None` (desconhecido), sem gravá-lo no cache local.
- **Opcodes permitidos no módulo de bateria:** apenas `0x03` (`GetConnectStatus`) e `0x04` (`GetPower`). `0x09` e `0x0D` são **PROIBIDOS no código** e bloqueados por teste automatizado.

## 5. Timeouts, retries e repouso

- Referência: timeout único de `2.0 s` por interface (`read_battery_use_case.py:18`), sem retry interno no `ReadBatteryUseCase`. Se nenhuma interface responder, retorna `ReadStatus.UNAVAILABLE` e mantém `_last_good` (`read_battery_use_case.py:34,47-48,80`).
- Notificação de bateria baixa (`low_battery_policy.py:3-4,25-35`): limiar padrão `20%`, histerese de rearme `+5%`, desarma após disparar e só rearma ao carregar ou subir para `>= threshold + rearm_margin`.
- No `m719ctl` (Fase 1): retry curto (3 tentativas) e timeout por tentativa, retornando `available=False`/`stale=True` com último valor em cache quando o mouse estiver dormindo.

## 6. Regras udev

- Referência (`packaging/udev/70-redragon-m719.rules:1-2`):
  ```udev
  SUBSYSTEM=="hidraw", ATTRS{idVendor}=="3554", ATTRS{idProduct}=="f5d5|f55e", ENV{REDRAGON_M719}="1"
  SUBSYSTEM=="hidraw", ENV{REDRAGON_M719}=="1", ATTRS{bInterfaceNumber}=="01", TAG+="uaccess"
  ```
- `m719ctl` atual (`packaging/99-m719.rules:9-10`): usa `MODE="0660", GROUP="plugdev", TAG+="uaccess"` para `25a7:fab0` e `25a7:fa7e`.
- Para Fedora Silverblue (Fase 3): manter regra somente com `TAG+="uaccess"` (sem `MODE=0666` e sem depender de `plugdev`), cobrindo os VID/PID reais (`25a7:fab0`, `25a7:fa7e`, e opcionalmente `3554:f5d5`, `3554:f55e`).

## 7. Dúvidas reais e achados empíricos no hardware (`25a7:fa7e` / `25a7:fab0`)

1. **Confirmado no cabo USB-C (`25a7:fab0`):** no log [battery-watch.csv](file:///var/home/youtbmat/.local/share/m719ctl/battery-watch.csv), ao plugar o cabo o dispositivo apareceu em `/dev/hidraw4` retornando `06 00 00 00 00 00 c4 8b a3` (`status=0x00`, `b3..b5=0`).
2. **Confirmado com mouse desligado no dongle (`25a7:fa7e`):** mesmo desligando o mouse na chave física, o dongle continuou respondendo `HIDIOCGFEATURE(0x06)` com o último valor em cache (`06 00 02 64 64 64 c4 8b a3`), sem erro e sem mudar o byte `[2]`. Ou seja, `0x06` lê o cache do dongle, não acorda nem consulta o mouse em tempo real.
3. **Como detectar mouse desligado/dormindo no dongle (a testar):** uma leitura de memória de configuração somente leitura (`raw-read 0x00 2`, Report `0x08` + resposta `0x09`) consulta o mouse de fato pelo rádio 2.4 GHz; se falhar (`NoReply`), indica que o mouse está desligado ou em repouso (tornando o valor de `0x06` `stale`).
4. **Em aberto:** acompanhar a descarga por mais horas para confirmar se `b3` cai em passos de 5% ou 10%, o papel de `b4`/`b5` e o significado de `c4 8b a3` (que não mudou nem no cabo nem no dongle).
