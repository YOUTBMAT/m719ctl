# SPDX-License-Identifier: GPL-3.0-or-later
"""Leitura de bateria do Redragon M719 RGB PRO (revisões 25A7 e 3554).

Separa parsers puros (bytes -> BatteryStatus) da camada de I/O hidraw.

Créditos: o protocolo Compx da revisão 3554:F5D5 / 3554:F55E (Report ID 0x08
Input/Output, comando 0x04) foi documentado a partir de
https://github.com/jean-devbr/redragon-battery-monitor (v0.6.1, licença MIT,
Copyright (c) Jean Costa). Código reimplementado aqui para a arquitetura do
m719ctl. Ver docs/battery-protocol.md para detalhes e para o aviso de colisão
com OP_COMMIT na revisão 25A7.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import glob
import json
import os
import select
import time
from typing import Callable, Optional

from .transport import HidrawTransport

# --- Revisão 25A7 (m719ctl) — leitura segura via HIDIOCGFEATURE Report ID 0x06 ---
VID_25A7 = 0x25A7
PIDS_25A7 = {
    0xFAB0: "usb-c",
    0xFA7E: "dongle-2.4g",
}
FEATURE6_REPORT_ID = 0x06
FEATURE6_REPORT_LEN = 9

# --- Revisão 3554 (redragon-battery-monitor, MIT) — Report ID 0x08 In/Out ---
VID_3554 = 0x3554
PIDS_3554 = {
    0xF55E: "usb-c",
    0xF5D5: "dongle-2.4g",
}
COMPX_USAGE_PAGE = 0xFF02
COMPX_REPORT_ID = 0x08
COMPX_REPORT_BYTES = 16
COMPX_PACKET_LEN = 17
COMPX_BODY_LEN = 16
COMPX_CHECKSUM_MAGIC = 0x55
COMPX_CMD_POWER = 0x04
COMPX_STATUS_OK = 0x00
COMPX_CHARGING_FLAG = 1
COMPX_MAX_CHARGING_FLAG = 2

DEFAULT_TIMEOUT = 1.0
DEFAULT_RETRIES = 3
RETRY_GAP = 0.15
READ_SIZE = 64


def compx_checksum(body: bytes) -> int:
    if len(body) != COMPX_BODY_LEN:
        raise ValueError(f"checksum exige exatamente {COMPX_BODY_LEN} bytes")
    return (COMPX_CHECKSUM_MAGIC - sum(body)) & 0xFF


def build_compx_power_query() -> bytes:
    """Pacote exato de consulta de energia da revisão 3554: 08 04 00 ... 00 49.

    AVISO: NÃO enviar via HIDIOCSFEATURE em dispositivos 25A7:*, onde os mesmos
    bytes representam OP_COMMIT (aplicar configuração).
    """
    body = bytes([COMPX_REPORT_ID, COMPX_CMD_POWER]) + bytes(COMPX_BODY_LEN - 2)
    return body + bytes([compx_checksum(body)])


POWER_QUERY = build_compx_power_query()


@dataclass(frozen=True)
class BatteryStatus:
    percent: Optional[int]
    charging: bool
    source: str
    stale: bool = False
    available: bool = True
    voltage_mv: Optional[int] = None
    raw_tx: Optional[str] = None
    raw_rx: Optional[str] = None
    timestamp: Optional[str] = None
    device: Optional[str] = None
    protocol: Optional[str] = None
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class BatteryCandidate:
    path: str
    vid: int
    pid: int
    source: str
    protocol: str  # "feature6" (25a7) ou "compx08" (3554)


# --- Parser mínimo de HID report descriptor (sem dependências) ------------------
_HID_LONG_ITEM = 0xFE
_HID_TYPE_MAIN = 0
_HID_TYPE_GLOBAL = 1
_HID_MAIN_INPUT = 0x8
_HID_MAIN_OUTPUT = 0x9
_HID_GLOBAL_PUSH = 0xA
_HID_GLOBAL_POP = 0xB
_HID_GLOBAL_FIELDS = {0x0: "page", 0x7: "size", 0x8: "id", 0x9: "count"}
_HID_SIZES = (0, 1, 2, 4)


def _iter_hid_items(descriptor: bytes):
    i = 0
    n = len(descriptor)
    while i < n:
        prefix = descriptor[i]
        if prefix == _HID_LONG_ITEM:
            if i + 2 >= n:
                return
            i += 3 + descriptor[i + 1]
            continue
        size = _HID_SIZES[prefix & 0x03]
        value = int.from_bytes(descriptor[i + 1:i + 1 + size], "little")
        yield (prefix >> 2) & 0x03, prefix >> 4, value
        i += 1 + size


def has_compx_power_report(descriptor: bytes) -> bool:
    """True apenas se o descritor declara Usage Page 0xFF02, Report ID 0x08,
    16 bytes, com Input E Output (revisão 3554)."""
    state = {"page": 0, "id": 0, "size": 0, "count": 0}
    stack: list[dict] = []
    found_in = False
    found_out = False
    for kind, tag, value in _iter_hid_items(descriptor):
        if kind == _HID_TYPE_GLOBAL and tag in _HID_GLOBAL_FIELDS:
            state[_HID_GLOBAL_FIELDS[tag]] = value
        elif kind == _HID_TYPE_GLOBAL and tag == _HID_GLOBAL_PUSH:
            stack.append(dict(state))
        elif kind == _HID_TYPE_GLOBAL and tag == _HID_GLOBAL_POP and stack:
            state = stack.pop()
        elif kind == _HID_TYPE_MAIN and tag in (_HID_MAIN_INPUT, _HID_MAIN_OUTPUT):
            if (
                state["page"] == COMPX_USAGE_PAGE
                and state["id"] == COMPX_REPORT_ID
                and state["size"] * state["count"] == COMPX_REPORT_BYTES * 8
            ):
                found_in = found_in or tag == _HID_MAIN_INPUT
                found_out = found_out or tag == _HID_MAIN_OUTPUT
    return found_in and found_out


def has_feature_report_6(descriptor: bytes) -> bool:
    """True se o descritor declara Feature Report com ID 0x06 (revisão 25A7)."""
    i = descriptor.find(b"\x85\x06")
    return i >= 0 and b"\xb1" in descriptor[i:i + 32]


# --- Parsers puros --------------------------------------------------------------
def is_compx_power_response(data: bytes) -> bool:
    return (
        len(data) > 1
        and data[0] == COMPX_REPORT_ID
        and data[1] == COMPX_CMD_POWER
    )


def parse_compx_power(
    data: bytes,
    source: str,
    *,
    device: Optional[str] = None,
    raw_tx: Optional[bytes] = None,
    timestamp: Optional[str] = None,
) -> BatteryStatus:
    """Decodifica a resposta de 17 bytes do comando 0x04 (revisão 3554)."""
    if len(data) < COMPX_PACKET_LEN:
        raise ValueError(f"resposta curta: {len(data)} bytes")
    pkt = bytes(data[:COMPX_PACKET_LEN])
    if not is_compx_power_response(pkt):
        raise ValueError(f"não é resposta ao comando 0x04: {pkt[:2].hex(' ')}")
    if compx_checksum(pkt[:COMPX_BODY_LEN]) != pkt[16]:
        raise ValueError(f"checksum inválido: {pkt.hex(' ')}")
    if pkt[2] != COMPX_STATUS_OK:
        raise ValueError(f"status de erro 0x{pkt[2]:02x}")
    level = pkt[6]
    flag = pkt[7]
    if level > 100:
        raise ValueError(f"percentual fora da faixa: {level}")
    if flag > COMPX_MAX_CHARGING_FLAG:
        raise ValueError(f"flag de carregamento desconhecida: {flag}")
    voltage_mv = (pkt[8] << 8) | pkt[9]
    return BatteryStatus(
        percent=level,
        charging=(flag == COMPX_CHARGING_FLAG),
        source=source,
        stale=False,
        available=True,
        voltage_mv=voltage_mv,
        raw_tx=raw_tx.hex(" ") if raw_tx else None,
        raw_rx=pkt.hex(" "),
        timestamp=timestamp or _now_iso(),
        device=device,
        protocol="compx08",
    )


def parse_feature6_battery(
    data: bytes,
    source: str,
    *,
    device: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> BatteryStatus:
    """Decodifica a resposta de 9 bytes do Feature Report 0x06 (revisão 25A7).

    Layout confirmado em hardware: [06][00][status][pct][pct2][pct3][xx][xx][xx]
      status 0x00 = com fio (carregando/conectado; pct vem 00)
      status 0x02 = sem fio (na bateria; pct em 0..100)
    """
    raw = bytes(data)
    if len(raw) < 6 or raw[0] != FEATURE6_REPORT_ID:
        raise ValueError(f"resposta de bateria 0x06 inválida: {raw.hex(' ')}")
    status = raw[2]
    if status == 0x00:
        charging = True
        percent = None
        detected_source = "usb-c"
    elif status == 0x02:
        charging = False
        level = raw[3]
        if level > 100:
            raise ValueError(f"percentual fora da faixa: {level}")
        percent = level
        detected_source = source
    else:
        raise ValueError(f"status de energia desconhecido: 0x{status:02x}")
    return BatteryStatus(
        percent=percent,
        charging=charging,
        source=detected_source,
        stale=False,
        available=True,
        voltage_mv=None,
        raw_tx=None,
        raw_rx=raw[:FEATURE6_REPORT_LEN].hex(" "),
        timestamp=timestamp or _now_iso(),
        device=device,
        protocol="feature6",
    )


# --- Cache em disco -------------------------------------------------------------
def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def cache_path() -> str:
    base = os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache"))
    return os.path.join(base, "m719ctl", "battery.json")


def load_cached_status(path: Optional[str] = None) -> Optional[BatteryStatus]:
    p = path or cache_path()
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        return BatteryStatus(**data)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return None


def save_cached_status(status: BatteryStatus, path: Optional[str] = None) -> None:
    p = path or cache_path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(status.to_dict(), f, ensure_ascii=False)
        os.replace(tmp, p)
    except OSError:
        pass


# --- Detecção e I/O -------------------------------------------------------------
def find_battery_candidates(
    sysfs_root: str = "/sys",
    dev_root: str = "/dev",
) -> list[BatteryCandidate]:
    """Localiza interfaces hidraw para leitura de bateria (cabo antes do dongle)."""
    found: list[BatteryCandidate] = []
    hidraw_glob = os.path.join(sysfs_root, "class", "hidraw", "hidraw*")
    for node in sorted(glob.glob(hidraw_glob)):
        base = os.path.join(node, "device")
        try:
            uevent = open(os.path.join(base, "uevent"), encoding="utf-8").read()
        except OSError:
            continue
        vid = pid = None
        for line in uevent.splitlines():
            if line.startswith("HID_ID="):
                try:
                    _, v, p = line.split("=", 1)[1].split(":")
                    vid, pid = int(v, 16), int(p, 16)
                except ValueError:
                    pass
        if vid is None or pid is None:
            continue
        try:
            desc = open(os.path.join(base, "report_descriptor"), "rb").read()
        except OSError:
            desc = b""
        dev_path = os.path.join(dev_root, os.path.basename(node))
        if vid == VID_3554 and pid in PIDS_3554:
            if has_compx_power_report(desc):
                found.append(BatteryCandidate(dev_path, vid, pid, PIDS_3554[pid], "compx08"))
        elif vid == VID_25A7 and pid in PIDS_25A7:
            if has_feature_report_6(desc):
                found.append(BatteryCandidate(dev_path, vid, pid, PIDS_25A7[pid], "feature6"))
    # Prioriza cabo USB-C sobre dongle 2.4 GHz
    found.sort(key=lambda c: (0 if c.source == "usb-c" else 1, c.path))
    return found


def _query_compx08(path: str, timeout: float) -> Optional[bytes]:
    fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
    try:
        while select.select([fd], [], [], 0)[0]:
            if not os.read(fd, READ_SIZE):
                break
        os.write(fd, POWER_QUERY)
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            if not select.select([fd], [], [], left)[0]:
                return None
            data = os.read(fd, READ_SIZE)
            if is_compx_power_response(data):
                return data
        return None
    finally:
        os.close(fd)


def _query_feature6(path: str) -> Optional[bytes]:
    t = HidrawTransport(path)
    try:
        data, _ = t.get_feature_report(FEATURE6_REPORT_ID, FEATURE6_REPORT_LEN)
        if data is None or not any(data):
            data = t.get_input_report(FEATURE6_REPORT_ID, FEATURE6_REPORT_LEN)
        return data if data and any(data) else None
    finally:
        t.close()


def _unavailable_status(
    error: str,
    last_good: Optional[BatteryStatus] = None,
    device: Optional[str] = None,
    source: str = "unknown",
    protocol: Optional[str] = None,
) -> BatteryStatus:
    if last_good is not None:
        return BatteryStatus(
            percent=last_good.percent,
            charging=last_good.charging,
            source=last_good.source if source == "unknown" else source,
            stale=True,
            available=False,
            voltage_mv=last_good.voltage_mv,
            raw_tx=last_good.raw_tx,
            raw_rx=last_good.raw_rx,
            timestamp=last_good.timestamp,
            device=device or last_good.device,
            protocol=protocol or last_good.protocol,
            error=error,
        )
    return BatteryStatus(
        percent=None,
        charging=False,
        source=source,
        stale=True,
        available=False,
        device=device,
        protocol=protocol,
        error=error,
    )


def _candidate_for_device(device: str, candidates: list[BatteryCandidate]) -> Optional[BatteryCandidate]:
    for c in candidates:
        if c.path == device:
            return c
    return None


def read_battery_status(
    device: Optional[str] = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    last_good: Optional[BatteryStatus] = None,
    use_cache: bool = True,
    candidates: Optional[list[BatteryCandidate]] = None,
    query_compx: Callable[[str, float], Optional[bytes]] = _query_compx08,
    query_feat6: Callable[[str], Optional[bytes]] = _query_feature6,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> BatteryStatus:
    """Lê a bateria com retries curtos; nunca lança exceção quando o mouse dorme."""
    if last_good is None and use_cache:
        last_good = load_cached_status()

    cands = candidates if candidates is not None else find_battery_candidates()
    if device is not None:
        matched = _candidate_for_device(device, cands)
        if matched is None:
            return _unavailable_status(
                f"dispositivo {device} não é uma interface de bateria reconhecida",
                last_good=last_good,
                device=device,
            )
        cands = [matched]

    if not cands:
        return _unavailable_status(
            "mouse não encontrado (cabo/dongle conectado? regra udev instalada?)",
            last_good=last_good,
        )

    last_error = "sem resposta (mouse dormindo ou indisponível)"
    last_cand = cands[0]
    for cand in cands:
        last_cand = cand
        for attempt in range(max(1, retries)):
            try:
                if cand.protocol == "compx08":
                    raw = query_compx(cand.path, timeout)
                    if raw is not None:
                        status = parse_compx_power(
                            raw, cand.source, device=cand.path, raw_tx=POWER_QUERY
                        )
                        if use_cache:
                            save_cached_status(status)
                        return status
                    last_error = "sem resposta (mouse dormindo ou em repouso)"
                else:
                    raw = query_feat6(cand.path)
                    if raw is not None:
                        status = parse_feature6_battery(raw, cand.source, device=cand.path)
                        if use_cache:
                            save_cached_status(status)
                        return status
                    last_error = "sem resposta ao Feature Report 0x06"
            except PermissionError:
                last_error = f"sem permissão para {cand.path} (instale a regra udev)"
                break
            except (OSError, ValueError) as e:
                last_error = str(e)
            if attempt + 1 < retries:
                sleep_fn(RETRY_GAP)

    return _unavailable_status(
        last_error,
        last_good=last_good,
        device=last_cand.path,
        source=last_cand.source,
        protocol=last_cand.protocol,
    )
