# SPDX-License-Identifier: GPL-3.0-or-later
"""Protocolo HID do Redragon M719 RGB PRO (VID 25A7). Lógica pura, sem I/O.

Tudo aqui foi conferido no OemDrv.exe v3.1 oficial (ver NOTAS-PROTOCOLO.md).

Pacote (17 bytes, HID Feature Report, Report ID 0x08):
    08 <op> 00 <addr_hi> <addr_lo> <len> <dados...> <padding> <checksum>
    op: 07 = escrever, 08 = ler, 04 = aplicar (commit)
O checksum fecha a soma dos bytes em 0x55 (mod 256). O mesmo vale para cada
"registro" gravado na memória do mouse (dados + 1 byte de checksum).
Respostas de leitura: Report ID 0x09, mesmo layout (09 08 00 hi lo len dados...).
"""

CHECKSUM_TARGET = 0x55
REPORT_OUT = 0x08
REPORT_IN = 0x09
OP_COMMIT = 0x04
OP_WRITE = 0x07
OP_READ = 0x08
PACKET_SIZE = 17
MAX_DATA = 10

# --- mapa de memória (todos os endereços confirmados nos chamadores de WriteMem) ---
POLLING_ADDR = 0x0000
DPI_ADDR = 0x000C          # 5 registros de 4 bytes: X Y flag cksum
DPI_COLOR_ADDR = 0x002C    # 5 registros de 4 bytes: R G B cksum
DPI_EFFECT_ADDR = 0x004C   # 3 registros de 2 bytes (0x4C, 0x4E, 0x50)
BUTTON_ADDR = 0x0060       # 16 registros de 4 bytes (só leitura nesta versão)
LED_ADDR = 0x00A0          # efeito principal: 7 bytes
CONFIG_SIZE = 0xA8         # 0x00..0xA7 cobre toda a configuração

DPI_STAGES = 5
BUTTON_COUNT = 16


def checksum(data):
    return (CHECKSUM_TARGET - sum(data)) & 0xFF


def record(values):
    v = [x & 0xFF for x in values]
    return v + [checksum(v)]


def record_ok(rec):
    """True se o registro (dados + checksum) fecha em 0x55."""
    return len(rec) > 0 and (sum(rec) & 0xFF) == CHECKSUM_TARGET


def _frame(op, addr, length, data=()):
    payload = [REPORT_OUT, op, 0x00, (addr >> 8) & 0xFF, addr & 0xFF, length & 0xFF]
    payload += [b & 0xFF for b in data]
    payload += [0x00] * (16 - len(payload))
    return bytes(payload + [checksum(payload)])


def build_write(addr, data):
    if not 0 < len(data) <= MAX_DATA:
        raise ValueError(f"um pacote leva de 1 a {MAX_DATA} bytes, recebi {len(data)}")
    return _frame(OP_WRITE, addr, len(data), data)


def build_read(addr, length=8):
    if not 0 < length <= MAX_DATA:
        raise ValueError(f"leitura de 1 a {MAX_DATA} bytes")
    return _frame(OP_READ, addr, length)


def build_commit():
    return _frame(OP_COMMIT, 0, 0)


def write_packets(addr, data, chunk=MAX_DATA):
    """Divide `data` em pacotes de escrita consecutivos (o app usa chunk=8 nas tabelas)."""
    data = bytes(data)
    return [build_write(addr + off, data[off:off + chunk])
            for off in range(0, len(data), chunk)]


# --- polling rate -------------------------------------------------------------
POLLING_RATES = {1000: 0x01, 500: 0x02, 250: 0x04, 125: 0x08}


def polling_packets(hz):
    if hz not in POLLING_RATES:
        raise ValueError("polling rate deve ser 125, 250, 500 ou 1000")
    return write_packets(POLLING_ADDR, record([POLLING_RATES[hz]]))


def polling_from_code(code):
    for hz, c in POLLING_RATES.items():
        if c == code:
            return hz
    return None


# --- DPI (sensor PixArt 0x3325) ------------------------------------------------
# Tabela extraída do OemDrv.exe (.data em 0x5CD1B8 / códigos em 0x5CD418):
# 49 valores base de 200 a 5000 (passo 100). Acima de 5000 o app usa o código
# de DPI/2 com o flag "faixa alta" = 1 no terceiro byte do registro.
DPI_BASE = list(range(200, 5001, 100))
DPI_CODES = [4, 6, 8, 11, 13, 15, 18, 20, 22, 25, 27, 29, 32, 34, 36, 39, 41,
             43, 46, 48, 50, 52, 55, 57, 59, 62, 64, 66, 69, 71, 73, 76, 78,
             80, 83, 85, 87, 90, 92, 94, 97, 99, 101, 104, 106, 108, 111, 113, 115]
assert len(DPI_BASE) == len(DPI_CODES) == 49
_ENC = dict(zip(DPI_BASE, DPI_CODES))
_DEC = {c: d for d, c in _ENC.items()}
DPI_MIN, DPI_MAX = 200, 10000


def dpi_valid(dpi):
    """200..5000 em passos de 100; 5200..10000 em passos de 200."""
    if dpi in _ENC:
        return True
    return dpi > 5000 and dpi <= DPI_MAX and dpi % 200 == 0 and (dpi // 2) in _ENC


def dpi_encode(dpi):
    """DPI -> (código, flag_faixa_alta)."""
    if not dpi_valid(dpi):
        raise ValueError(f"DPI {dpi} inválido: use 200-5000 (passo 100) ou 5200-10000 (passo 200)")
    if dpi > 5000:
        return _ENC[dpi // 2], 1
    return _ENC[dpi], 0


def dpi_decode(code, flag=0):
    base = _DEC.get(code)
    if base is None:
        return None
    return base * 2 if flag else base


def dpi_table_packets(values):
    if len(values) != DPI_STAGES:
        raise ValueError(f"são necessários {DPI_STAGES} estágios de DPI")
    data = []
    for v in values:
        code, flag = dpi_encode(v)
        data += record([code, code, flag])
    return write_packets(DPI_ADDR, data, chunk=8)          # 8 + 8 + 4, como o app


def dpi_color_packets(colors):
    if len(colors) != DPI_STAGES:
        raise ValueError(f"são necessárias {DPI_STAGES} cores")
    data = []
    for r, g, b in colors:
        data += record([r, g, b])
    return write_packets(DPI_COLOR_ADDR, data, chunk=8)


# --- LED principal (0xA0): EFEITO R G B VELOCIDADE BRILHO cksum -----------------
EFFECT_STREAMING = 0x00
EFFECT_BREATHING = 0x01
EFFECT_STEADY = 0x02
EFFECT_OFF = 0x04
# (Neon aparece na interface, mas seu código não foi confirmado: não é escrito.)
EFFECTS = {"streaming": EFFECT_STREAMING, "breathing": EFFECT_BREATHING,
           "steady": EFFECT_STEADY, "off": EFFECT_OFF}
EFFECT_NAMES = {v: k for k, v in EFFECTS.items()}

# Níveis 1..10 dos sliders do app (tabelas em 0x5CE237, 0x5CE22B, 0x5CE243).
SPEED_STEADY = [255, 230, 210, 190, 170, 150, 130, 110, 70, 40]   # maior = mais lento
SPEED_STREAMING = [45, 40, 35, 30, 25, 19, 15, 10, 5, 3]
BRIGHTNESS = [25, 50, 75, 100, 125, 150, 175, 200, 225, 255]


def led_bytes(effect, rgb, speed_level=5, brightness_level=10):
    """Os 6 bytes de dados do LED (sem checksum)."""
    if effect not in EFFECT_NAMES:
        raise ValueError("efeito inválido")
    if not (1 <= speed_level <= 10 and 1 <= brightness_level <= 10):
        raise ValueError("velocidade e brilho vão de 1 a 10")
    table = SPEED_STREAMING if effect == EFFECT_STREAMING else SPEED_STEADY
    r, g, b = rgb
    return [effect, r, g, b, table[speed_level - 1], BRIGHTNESS[brightness_level - 1]]


def led_packets(effect, rgb, speed_level=5, brightness_level=10):
    return write_packets(LED_ADDR, record(led_bytes(effect, rgb, speed_level, brightness_level)))


def led_off_packets(current6):
    """Desliga preservando cor/velocidade/brilho atuais (é o que o app faz)."""
    cur = list(current6)
    cur[0] = EFFECT_OFF
    return write_packets(LED_ADDR, record(cur))


# --- DPI effect (0x4C): [modo][cksum] + brilho + velocidade -----------------------
# Confirmado no hardware: o registro 0x4C guarda o MODO (0 = desligado; o mouse do
# desenvolvedor veio com 2). 0x4E = brilho (tabela do app), 0x50 = velocidade.
# Desligar grava só o primeiro registro; ligar grava os três.
DPI_EFFECT_TAIL_DEFAULT = (0x80, 0x03)


def dpi_effect_packets(mode, tail=DPI_EFFECT_TAIL_DEFAULT):
    mode = int(mode)
    if mode == 0:
        return write_packets(DPI_EFFECT_ADDR, record([0x00]))
    data = record([mode])
    for v in tail:
        data += record([v])
    return write_packets(DPI_EFFECT_ADDR, data)


# --- botões (0x60): 16 registros [tipo][p1][p2][cksum] ------------------------------
# Tipos vistos no dump real: 1 = botão do mouse (p1 = máscara), 2 = DPI (p1: 2 = +, 3 = -),
# 4 = disparo rápido (p1 = velocidade 3-255, p2 = cliques 0-3), 9 = troca de perfil
# (inferido: índice 6 == ProSwKeyIndex do Cfg.ini), 0 = sem ação.
MOUSE_LEFT, MOUSE_RIGHT, MOUSE_MIDDLE, MOUSE_BACK, MOUSE_FORWARD = 0x01, 0x02, 0x04, 0x08, 0x10
ACT_NONE = (0x00, 0x00, 0x00)


def act_mouse(mask):
    return (0x01, mask, 0x00)


ACT_DPI_UP = (0x02, 0x02, 0x00)
ACT_DPI_DOWN = (0x02, 0x03, 0x00)
ACT_DPI_LOOP = (0x02, 0x01, 0x00)          # não confirmado no M719 (vem do M711 Pro)


def act_fire(speed=0x28, clicks=3):
    if not (3 <= speed <= 255 and 0 <= clicks <= 3):
        raise ValueError("disparo: velocidade 3-255 e cliques 0-3")
    return (0x04, speed, clicks)


# (chave, rótulo, ação) — o disparo tem parâmetros e é montado à parte
ACTION_CHOICES = [
    ("none", "Desativado", ACT_NONE),
    ("left", "Clique esquerdo", act_mouse(MOUSE_LEFT)),
    ("right", "Clique direito", act_mouse(MOUSE_RIGHT)),
    ("middle", "Clique do meio", act_mouse(MOUSE_MIDDLE)),
    ("back", "Voltar (lateral)", act_mouse(MOUSE_BACK)),
    ("forward", "Avançar (lateral)", act_mouse(MOUSE_FORWARD)),
    ("dpi-up", "DPI +", ACT_DPI_UP),
    ("dpi-down", "DPI -", ACT_DPI_DOWN),
    ("dpi-loop", "DPI cíclico (não confirmado)", ACT_DPI_LOOP),
    ("fire", "Disparo rápido", None),
]
ACTION_BY_KEY = {k: a for k, _, a in ACTION_CHOICES}

# Botões físicos configuráveis -> índice na tabela. Os índices 0-4, 8, 10 e 11 aparecem com
# ações coerentes no dump real; 5, 6, 7, 9 e 12-15 são preservados sem edição.
PHYSICAL_BUTTONS = [
    (0, "Esquerdo"), (1, "Direito"), (2, "Roda (clique)"),
    (3, "Lateral (voltar)"), (4, "Lateral (avançar)"),
    (8, "Disparo"), (10, "DPI +"), (11, "DPI -"),
]


def action_key(action):
    """Chave amigável de uma ação (ou None se for um tipo desconhecido)."""
    t, p1, _ = action
    if t == 4:
        return "fire"
    for key, _, a in ACTION_CHOICES:
        if a == tuple(action):
            return key
    return None


def action_label(action):
    key = action_key(action)
    if key == "fire":
        return f"Disparo rápido (vel {action[1]}, {action[2]} cliques)"
    for k, label, _ in ACTION_CHOICES:
        if k == key:
            return label
    if action[0] == 9:
        return "Troca de perfil (preservado)"
    return f"Tipo 0x{action[0]:02X} ({action[1]:#04x}, {action[2]:#04x})"


def button_packets(actions):
    if len(actions) != BUTTON_COUNT:
        raise ValueError(f"a tabela tem {BUTTON_COUNT} botões")
    if not buttons_valid(actions):
        raise ValueError("pelo menos um botão precisa continuar como clique esquerdo")
    data = []
    for a in actions:
        data += record(list(a))
    return write_packets(BUTTON_ADDR, data, chunk=8)          # 8 pacotes de 2 botões


def buttons_valid(actions):
    """O app oficial recusa tabelas sem nenhum clique esquerdo."""
    return any(a[0] == 0x01 and a[1] & MOUSE_LEFT for a in actions)


def led_levels(effect_name, speed_byte, brightness_byte):
    """Bytes do LED -> níveis 1..10 dos sliders (o mais próximo nas tabelas do app)."""
    table = SPEED_STREAMING if effect_name == "streaming" else SPEED_STEADY
    near = lambda tbl, v: min(range(10), key=lambda i: abs(tbl[i] - v)) + 1
    return near(table, speed_byte), near(BRIGHTNESS, brightness_byte)


# --- bateria (Report ID 6, fora do mapa de endereços 0x00-0xA7) -----------------
# Confirmado no hardware real (dongle 2.4G): comparando "na bateria" com "no cabo",
# só估 estes bytes mudam. Layout: [06][00][status][pct?][pct?][pct?][xx][xx][xx]
#   status: 0x00 = com fio (carregando/conectado), 0x02 = sem fio, na bateria
#   os 3 bytes seguintes vieram idênticos nos dois testes (00,00,00 / 64,64,64=100),
#   então uso o primeiro deles como o percentual; os outros dois ficam disponíveis em
#   "extra" caso um dia apareçam divergentes (ex.: てtrês curvas de estimativa diferentes).
#   Confirmado pelo usuário: o app oficial só atualiza esse indicador em passos de 10%
#   (por isso o valor não se mexeu logo após pouco uso). Arredondo pro múltiplo de 10
#   mais próximo para refletir exatamente a granularidade real, em vez de sugerir uma
#   precisão que o firmware não tem.
BATTERY_REPORT_ID = 0x06
BATTERY_REPORT_LEN = 9
BATTERY_STEP = 10


def parse_battery(raw):
    raw = bytes(raw)
    if len(raw) < 6 or raw[0] != BATTERY_REPORT_ID:
        return None
    wired = raw[2] == 0x00
    if wired:
        percent = None
    else:
        percent = min(100, ((raw[3] + BATTERY_STEP // 2) // BATTERY_STEP) * BATTERY_STEP)
    return {"wired": wired, "percent": percent, "percent_raw": raw[3],
            "extra": (raw[4], raw[5]), "raw": raw[:9].hex()}


# --- decodificação de um dump 0x00..0xA7 -----------------------------------------
def decode_config(mem):
    """Interpreta a memória lida. Retorna dict; cada seção traz 'ok' (checksums)."""
    m = bytes(mem)
    out = {}
    rec = m[0:2]
    out["polling"] = {"hz": polling_from_code(rec[0]), "raw": rec.hex(), "ok": record_ok(rec)}
    stages = []
    for i in range(DPI_STAGES):
        r = m[DPI_ADDR + 4 * i: DPI_ADDR + 4 * i + 4]
        stages.append({"dpi": dpi_decode(r[0], r[2]), "x": r[0], "y": r[1],
                       "flag": r[2], "raw": r.hex(), "ok": record_ok(r)})
    out["dpi"] = stages
    cols = []
    for i in range(DPI_STAGES):
        r = m[DPI_COLOR_ADDR + 4 * i: DPI_COLOR_ADDR + 4 * i + 4]
        cols.append({"rgb": tuple(r[:3]), "raw": r.hex(), "ok": record_ok(r)})
    out["dpi_colors"] = cols
    e = [m[DPI_EFFECT_ADDR + 2 * i: DPI_EFFECT_ADDR + 2 * i + 2] for i in range(3)]
    out["dpi_effect"] = {"mode": e[0][0], "on": e[0][0] != 0, "tail": (e[1][0], e[2][0]),
                         "raw": b"".join(e).hex(), "ok": all(record_ok(x) for x in e)}
    btn = []
    for i in range(BUTTON_COUNT):
        r = m[BUTTON_ADDR + 4 * i: BUTTON_ADDR + 4 * i + 4]
        btn.append({"raw": r.hex(), "ok": record_ok(r), "action": tuple(r[:3])})
    out["buttons"] = btn
    led = m[LED_ADDR:LED_ADDR + 7]
    out["led"] = {"effect": EFFECT_NAMES.get(led[0], f"0x{led[0]:02x}"), "rgb": tuple(led[1:4]),
                  "speed_byte": led[4], "brightness_byte": led[5],
                  "raw": led.hex(), "ok": record_ok(led)}
    return out
