# SPDX-License-Identifier: GPL-3.0-or-later
"""Leitura de bateria do Redragon M719 RGB PRO (revisão 25A7:FA7E / 25A7:FAB0).

Usa exclusivamente o Report ID 0x06 via HIDIOCGFEATURE (somente leitura),
reaproveitando HidrawTransport, find_candidates e constantes de protocol.py.
Inclui cache em disco, detecção de estado offline/carregando, log CSV e
política de aviso de bateria baixa (inspirada no redragon-battery-monitor, MIT).
"""
from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
import json
import os
import select
import time
from typing import Callable, Optional

from . import protocol as P
from .transport import Candidate, HidrawTransport, find_candidates

# Opcodes perigosos documentados na família 25A7 (0x09=factory restore, 0x0D=reset receptor):
# PROIBIDOS no caminho de bateria.
FORBIDDEN_BATTERY_OPCODES = (0x09, 0x0D)

SOURCE_BY_PID = {
    0xFAB0: "usb-c",
    0xFA7E: "dongle-2.4g",
}

STATUS_WIRED = 0x00
STATUS_WIRELESS = 0x02

DEFAULT_RETRIES = 2
RETRY_GAP = 0.1
DEFAULT_LOW_THRESHOLD = 20
DEFAULT_REARM_MARGIN = 10  # ajustado para granularidade de até 10% (use 5 se 5%)


@dataclass(frozen=True)
class BatteryStatus:
    percent: Optional[int]
    charging: bool
    source: str
    stale: bool = False
    available: bool = True
    status_byte: Optional[int] = None
    extra: Optional[tuple[int, int]] = None
    raw_rx: Optional[str] = None
    timestamp: Optional[str] = None
    device: Optional[str] = None
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def parse_battery_report(
    data: bytes,
    source: str,
    *,
    cached_percent: Optional[int] = None,
    device: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> BatteryStatus:
    """Parser puro para a resposta de 9 bytes do Feature Report 0x06 (25A7).

    Layout: [06][00][status][pct][b4][b5][b6][b7][b8]
      - status == 0x02: sem fio, na bateria (pct = raw[3])
      - status == 0x00: cabo USB-C plugado (carregando; pct vem 00 -> usa cache, nunca "0%")
      - outro status:   sinaliza mouse offline/indisponível (available=False, stale=True)
    """
    raw = bytes(data)
    ts = timestamp or _now_iso()
    if len(raw) < 6 or raw[0] != P.BATTERY_REPORT_ID or not any(raw):
        raise ValueError(f"resposta 0x06 inválida: {raw.hex(' ')}")

    status_byte = raw[2]
    raw_hex = raw[:P.BATTERY_REPORT_LEN].hex(" ")
    extra = (raw[4], raw[5])

    if status_byte == STATUS_WIRED:
        # Com cabo plugado o firmware envia zeros nos bytes de percentual; nunca exibir "0%".
        pct = raw[3] if raw[3] > 0 else cached_percent
        return BatteryStatus(
            percent=pct,
            charging=True,
            source="usb-c",
            stale=(raw[3] == 0),
            available=True,
            status_byte=status_byte,
            extra=extra,
            raw_rx=raw_hex,
            timestamp=ts,
            device=device,
        )

    if status_byte == STATUS_WIRELESS:
        level = raw[3]
        if level > 100:
            raise ValueError(f"percentual fora da faixa: {level}")
        return BatteryStatus(
            percent=level,
            charging=False,
            source=source,
            stale=False,
            available=True,
            status_byte=status_byte,
            extra=extra,
            raw_rx=raw_hex,
            timestamp=ts,
            device=device,
        )

    # Qualquer outro valor em byte[2] indica resposta não-online / offline do dongle.
    return BatteryStatus(
        percent=cached_percent,
        charging=False,
        source=source,
        stale=True,
        available=False,
        status_byte=status_byte,
        extra=extra,
        raw_rx=raw_hex,
        timestamp=ts,
        device=device,
        error=f"mouse offline/indisponível (status 0x{status_byte:02x})",
    )


# --- Cache em disco -------------------------------------------------------------
def cache_path() -> str:
    base = os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache"))
    return os.path.join(base, "m719ctl", "battery.json")


def default_csv_path() -> str:
    base = os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))
    return os.path.join(base, "m719ctl", "battery-watch.csv")


def load_cached_status(path: Optional[str] = None) -> Optional[BatteryStatus]:
    p = path or cache_path()
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        if data.get("extra") is not None:
            data["extra"] = tuple(data["extra"])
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


CSV_HEADER = [
    "timestamp", "device", "source", "status_byte",
    "b3_pct", "b4", "b5", "b6", "b7", "b8",
    "available", "stale", "charging", "percent", "raw_hex", "error",
]


def append_battery_csv(csv_path: str, status: BatteryStatus) -> None:
    """Registra uma amostra de bateria (com todos os bytes crus) em CSV."""
    os.makedirs(os.path.dirname(os.path.abspath(csv_path)), exist_ok=True)
    raw_bytes = bytes.fromhex(status.raw_rx) if status.raw_rx else b""
    padded = list(raw_bytes) + [None] * max(0, 9 - len(raw_bytes))
    exists = os.path.exists(csv_path) and os.path.getsize(csv_path) > 0
    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(CSV_HEADER)
        w.writerow([
            status.timestamp or _now_iso(),
            status.device or "",
            status.source,
            f"0x{status.status_byte:02x}" if status.status_byte is not None else "",
            padded[3] if padded[3] is not None else "",
            padded[4] if padded[4] is not None else "",
            padded[5] if padded[5] is not None else "",
            f"0x{padded[6]:02x}" if padded[6] is not None else "",
            f"0x{padded[7]:02x}" if padded[7] is not None else "",
            f"0x{padded[8]:02x}" if padded[8] is not None else "",
            status.available,
            status.stale,
            status.charging,
            status.percent if status.percent is not None else "",
            status.raw_rx or "",
            status.error or "",
        ])


# --- Política de bateria baixa (20%, rearme ajustável à granularidade) ----------
class LowBatteryPolicy:
    def __init__(
        self,
        threshold: int = DEFAULT_LOW_THRESHOLD,
        rearm_margin: int = DEFAULT_REARM_MARGIN,
    ):
        if not 1 <= threshold <= 99:
            raise ValueError("threshold deve estar entre 1 e 99")
        if rearm_margin < 1:
            raise ValueError("rearm_margin deve ser >= 1")
        self._threshold = threshold
        self._rearm_margin = rearm_margin
        self._armed = True

    @property
    def threshold(self) -> int:
        return self._threshold

    def should_alert(self, status: BatteryStatus) -> bool:
        if not status.available or status.stale or status.percent is None:
            return False
        if status.charging or status.percent >= self._threshold + self._rearm_margin:
            self._armed = True
            return False
        if status.percent > self._threshold or not self._armed:
            return False
        self._armed = False
        return True


# --- I/O via HidrawTransport (Report ID 0x06) -----------------------------------
def _query_feature6(path: str) -> Optional[bytes]:
    t = HidrawTransport(path)
    try:
        data, _ = t.get_feature_report(P.BATTERY_REPORT_ID, P.BATTERY_REPORT_LEN)
        if data is None or not any(data):
            data = t.get_input_report(P.BATTERY_REPORT_ID, P.BATTERY_REPORT_LEN)
        return data if data and any(data) else None
    finally:
        t.close()


def _unavailable_status(
    error: str,
    last_good: Optional[BatteryStatus] = None,
    device: Optional[str] = None,
    source: str = "unknown",
) -> BatteryStatus:
    return BatteryStatus(
        percent=last_good.percent if last_good else None,
        charging=False,
        source=last_good.source if (last_good and source == "unknown") else source,
        stale=True,
        available=False,
        timestamp=_now_iso(),
        device=device or (last_good.device if last_good else None),
        error=error,
    )


def _select_candidates(
    device: Optional[str],
    candidates: Optional[list[Candidate]],
) -> list[Candidate]:
    cands = list(candidates) if candidates is not None else find_candidates()
    if device is not None:
        return [c for c in cands if c.path == device]
    # Prefere interface de config (Report 0x06) e prioriza cabo USB-C (0xFAB0) sobre dongle (0xFA7E)
    cands = [c for c in cands if c.has_config] or cands
    cands.sort(key=lambda c: (0 if c.pid == 0xFAB0 else 1, c.path))
    return cands


def read_battery_status(
    device: Optional[str] = None,
    *,
    retries: int = DEFAULT_RETRIES,
    last_good: Optional[BatteryStatus] = None,
    use_cache: bool = True,
    candidates: Optional[list[Candidate]] = None,
    query_fn: Callable[[str], Optional[bytes]] = _query_feature6,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> BatteryStatus:
    """Lê o Feature Report 0x06 do mouse 25A7; nunca lança exceção se offline."""
    if last_good is None and use_cache:
        last_good = load_cached_status()
    cached_pct = last_good.percent if last_good else None

    cands = _select_candidates(device, candidates)
    if not cands:
        msg = (
            f"dispositivo {device} não encontrado"
            if device
            else "mouse 25a7:fa7e/fab0 não encontrado (cabo/dongle conectado? regra udev instalada?)"
        )
        return _unavailable_status(msg, last_good=last_good, device=device)

    last_error = "sem resposta ao Report 0x06"
    last_cand = cands[0]
    for cand in cands:
        last_cand = cand
        src = SOURCE_BY_PID.get(cand.pid, "unknown")
        for attempt in range(max(1, retries)):
            try:
                raw = query_fn(cand.path)
                if raw is not None:
                    st = parse_battery_report(
                        raw, src, cached_percent=cached_pct, device=cand.path
                    )
                    # Só atualiza o cache de percentual em leitura sem fio válida (status 0x02)
                    if st.available and not st.stale and st.percent is not None and use_cache:
                        save_cached_status(st)
                    return st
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
        source=SOURCE_BY_PID.get(last_cand.pid, "unknown"),
    )


# --- Sondagem controlada de 08 04 (reaproveita P.build_commit) ------------------
PROBE_TIMEOUT = 1.5


def parse_probe_0904_reply(data: bytes) -> dict:
    """Valida e extrai candidatos de bateria de um Input Report 0x09 (17 bytes)."""
    raw = bytes(data)
    if len(raw) < P.PACKET_SIZE:
        raise ValueError(f"resposta curta ({len(raw)} bytes, esperado {P.PACKET_SIZE})")
    pkt = raw[:P.PACKET_SIZE]
    if pkt[0] != P.REPORT_IN:
        raise ValueError(f"report ID inesperado: 0x{pkt[0]:02x} (esperado 0x09)")
    if pkt[1] != P.OP_COMMIT:
        raise ValueError(f"comando inesperado: 0x{pkt[1]:02x} (esperado 0x04)")
    if pkt[2] != 0x00:
        raise ValueError(f"status != 0x00: 0x{pkt[2]:02x}")
    if (sum(pkt) & 0xFF) != P.CHECKSUM_TARGET:
        raise ValueError(f"checksum inválido (soma={sum(pkt) & 0xFF:#04x}, esperado 0x55)")

    b6, b7 = pkt[6], pkt[7]
    return {
        "raw_rx": pkt.hex(" "),
        "byte6": b6,
        "byte7": b7,
        "percent_direct": b6 if b6 <= 100 else None,
        "percent_x10": b6 * 10 if b6 <= 10 else None,
        "charging_candidate": b7,
        "checksum_ok": True,
    }


def _drain_fd(fd: int) -> None:
    while select.select([fd], [], [], 0)[0]:
        try:
            if not os.read(fd, 64):
                break
        except (BlockingIOError, OSError):
            break


def probe_battery_0804(device: Optional[str] = None, timeout: float = PROBE_TIMEOUT) -> dict:
    """Envia apenas P.build_commit() (08 04 ... 49) via HIDIOCSFEATURE e aguarda 09 04."""
    pkt = P.build_commit()
    assert pkt[1] not in FORBIDDEN_BATTERY_OPCODES
    cands = _select_candidates(device, None)
    if not cands:
        return {"ok": False, "error": "mouse 25a7:fa7e/fab0 não encontrado", "tx_hex": pkt.hex(" ")}

    cand = cands[0]
    src = SOURCE_BY_PID.get(cand.pid, "unknown")
    t = HidrawTransport(cand.path)
    all_rx: list[str] = []
    matched: Optional[bytes] = None
    try:
        _drain_fd(t.fd)
        t.send_feature(pkt)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rem = max(0.0, deadline - time.monotonic())
            data = t.read_report(min(0.05, rem))
            if data:
                all_rx.append(bytes(data).hex(" "))
                if len(data) >= 2 and data[0] == P.REPORT_IN and data[1] == P.OP_COMMIT:
                    matched = bytes(data)
                    break
            inp = t.get_input_report(P.REPORT_IN, P.PACKET_SIZE)
            if inp and any(inp) and len(inp) >= 2 and inp[0] == P.REPORT_IN and inp[1] == P.OP_COMMIT:
                all_rx.append(bytes(inp).hex(" "))
                matched = bytes(inp)
                break
        feat6, _ = t.get_feature_report(P.BATTERY_REPORT_ID, P.BATTERY_REPORT_LEN)
    finally:
        t.close()

    res: dict = {
        "ok": False,
        "device": cand.path,
        "source": src,
        "tx_hex": pkt.hex(" "),
        "all_rx": all_rx,
        "feature6_rx": feat6.hex(" ") if feat6 else None,
    }
    if matched is None:
        res["error"] = f"sem resposta 09 04 em {timeout:.1f}s"
        return res
    try:
        parsed = parse_probe_0904_reply(matched)
        res["ok"] = True
        res["parsed"] = parsed
    except ValueError as e:
        res["rx_hex"] = matched.hex(" ")
        res["error"] = str(e)
    return res
