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

## 4. Colisão de comando e segurança

- Em `m719ctl/protocol.py:17,67-68`, `build_commit()` gera **exatamente**
  `08 04 00 00 00 00 00 00 00 00 00 00 00 00 00 00 49` (enviado por `HIDIOCSFEATURE`).
- Na revisão `25A7:*`, esse pacote significa **OP_COMMIT** (aplicar configuração).
- Na revisão `3554:*`, o mesmo pacote enviado por `os.write()` (Output report) significa **CMD_POWER** (ler bateria).
- **Regra adotada no `m719ctl`:** o envio de `CMD_POWER` via `os.write()` é **restrito exclusivamente** a dispositivos `3554:F5D5` / `3554:F55E` cujo `report_descriptor` declare Report ID `0x08` com **Input e Output** (16 bytes). Dispositivos `25A7:*` usam somente leitura via `HIDIOCGFEATURE(0x06)`.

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
