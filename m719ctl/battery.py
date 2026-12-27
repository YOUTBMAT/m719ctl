# SPDX-License-Identifier: GPL-3.0-or-later
"""Leitura de bateria do Redragon M719 RGB PRO (revisão 25A7:FA7E / 25A7:FAB0).

Fonte principal: comando 0x04 (GetPower: TX 08 04 ... 49 -> RX 09 04 ...).
Fallback: Feature Report 0x06 (HIDIOCGFEATURE, somente leitura).
Sondagem de conexão: comando 0x03 (GetConnectStatus: TX 08 03 ... 4A -> RX 09 03 ...).

Aviso: a escala x10 (0..10 -> 0..100%) no 09 04 é PROVISÓRIA até observarmos
0x09 (90%) na descarga real.
"""
from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
import fcntl
import json
import logging
import os
import select
import time
from typing import Callable, Optional

from . import protocol as P
from .transport import Candidate, HidrawTransport, find_candidates

log = logging.getLogger("m719ctl.battery")

# Opcodes perigosos documentados na família 25A7 (0x09=factory restore, 0x0D=reset receptor):
# PROIBIDOS no caminho de bateria. Apenas 0x03 e 0x04 são permitidos como Feature 0x08.
FORBIDDEN_BATTERY_OPCODES = (0x09, 0x0D)
ALLOWED_BATTERY_OPCODES = (0x03, 0x04)

CMD_GET_CONNECT_STATUS = 0x03
CMD_GET_POWER = 0x04  # mesmo byte de P.OP_COMMIT (08 04 ... 49)

SOURCE_BY_PID = {
    0xFAB0: "usb-c",
    0xFA7E: "dongle-2.4g",
}

STATUS_WIRED = 0x00
STATUS_WIRELESS = 0x02

DEFAULT_TIMEOUT = 1.5
DEFAULT_RETRIES = 2
RETRY_GAP = 0.1
DEFAULT_LOW_THRESHOLD = 20
DEFAULT_REARM_MARGIN = 10  # ajustado para granularidade de 10% (use 5 se 5%)


@dataclass(frozen=True)
class BatteryStatus:
    percent: Optional[int]
    charging: bool
    stale: bool
    source: str
    updated_at: Optional[str] = None
    available: bool = True
    status_byte: Optional[int] = None
    raw_tx: Optional[str] = None
    raw_rx: Optional[str] = None
    device: Optional[str] = None
    protocol: Optional[str] = None
    error: Optional[str] = None

    @property
    def timestamp(self) -> Optional[str]:
        return self.updated_at

    def to_dict(self) -> dict:
        return asdict(self)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _build_query_frame(opcode: int) -> bytes:
    if opcode in FORBIDDEN_BATTERY_OPCODES or opcode not in ALLOWED_BATTERY_OPCODES:
        raise ValueError(f"opcode 0x{opcode:02x} não permitido no módulo de bateria")
    pkt = P._frame(opcode, 0, 0)
    assert pkt[1] not in FORBIDDEN_BATTERY_OPCODES
    return pkt


QUERY_POWER = _build_query_frame(CMD_GET_POWER)          # 08 04 ... 49
QUERY_CONNECT = _build_query_frame(CMD_GET_CONNECT_STATUS)  # 08 03 ... 4A


# --- Parsers puros --------------------------------------------------------------
def parse_get_power_reply(
    data: bytes,
    source: str,
    *,
    device: Optional[str] = None,
    updated_at: Optional[str] = None,
) -> BatteryStatus:
    """Parser puro para 09 04 00 00 00 len pct_x10 charging ... cksum (17 bytes).

    Escala x10 (0..10 -> 0..100%) marcada como PROVISÓRIA até validação em 90% (0x09).
    byte[7] deve estar em {0, 1, 2}: 0 = não carregando; 1 ou 2 = carregando.
    """
    raw = bytes(data)
    ts = updated_at or _now_iso()
    if len(raw) < P.PACKET_SIZE:
        raise ValueError(f"resposta 09 04 curta ({len(raw)} bytes, esperado {P.PACKET_SIZE})")
    pkt = raw[:P.PACKET_SIZE]
    if pkt[0] != P.REPORT_IN:
        raise ValueError(f"report ID inesperado: 0x{pkt[0]:02x} (esperado 0x09)")
    if pkt[1] != CMD_GET_POWER:
        raise ValueError(f"comando inesperado: 0x{pkt[1]:02x} (esperado 0x04)")
    if pkt[2] != 0x00:
        raise ValueError(f"status != 0x00: 0x{pkt[2]:02x}")
    if (sum(pkt) & 0xFF) != P.CHECKSUM_TARGET:
        raise ValueError(f"checksum inválido (soma={sum(pkt) & 0xFF:#04x}, esperado 0x55)")

    level_raw = pkt[6]
    charging_raw = pkt[7]
    if charging_raw not in (0, 1, 2):
        raise ValueError(f"byte[7] de carregamento inválido: {charging_raw} (esperado 0, 1 ou 2)")
    if level_raw > 10:
        raise ValueError(f"nível fora da faixa provisória 0..10: {level_raw}")

    return BatteryStatus(
        percent=level_raw * 10,  # PROVISÓRIO: escala x10 (0..10 -> 0..100%)
        charging=charging_raw in (1, 2),
        stale=False,
        source=source,
        updated_at=ts,
        available=True,
        status_byte=pkt[2],
        raw_tx=QUERY_POWER.hex(" "),
        raw_rx=pkt.hex(" "),
        device=device,
        protocol="getpower04",
    )


def parse_connect_status_reply(data: bytes) -> dict:
    """Parser puro para resposta 09 03 ... (GetConnectStatus, 17 bytes).

    Confirmado em hardware (25a7:fa7e e 25a7:fab0): byte[6] em {0, 1};
    1 = acordado/conectado, 0 = dormindo.
    """
    raw = bytes(data)
    if len(raw) < P.PACKET_SIZE:
        raise ValueError(f"resposta 09 03 curta ({len(raw)} bytes, esperado {P.PACKET_SIZE})")
    pkt = raw[:P.PACKET_SIZE]
    if pkt[0] != P.REPORT_IN:
        raise ValueError(f"report ID inesperado: 0x{pkt[0]:02x} (esperado 0x09)")
    if pkt[1] != CMD_GET_CONNECT_STATUS:
        raise ValueError(f"comando inesperado: 0x{pkt[1]:02x} (esperado 0x03)")
    if pkt[2] != 0x00:
        raise ValueError(f"status != 0x00: 0x{pkt[2]:02x}")
    if (sum(pkt) & 0xFF) != P.CHECKSUM_TARGET:
        raise ValueError(f"checksum inválido (soma={sum(pkt) & 0xFF:#04x}, esperado 0x55)")
    if pkt[6] not in (0, 1):
        raise ValueError(f"byte[6] de conexão inválido: {pkt[6]} (esperado 0 ou 1)")

    return {
        "raw_rx": pkt.hex(" "),
        "length": pkt[5],
        "online_byte": pkt[6],
        "online": pkt[6] == 1,
        "checksum_ok": True,
    }


def parse_probe_0904_reply(data: bytes) -> dict:
    """Compatibilidade para --probe: valida 09 04 e retorna detalhes brutos."""
    st = parse_get_power_reply(data, "dongle-2.4g")
    pkt = bytes.fromhex(st.raw_rx)
    b6, b7 = pkt[6], pkt[7]
    return {
        "raw_rx": st.raw_rx,
        "byte6": b6,
        "byte7": b7,
        "percent_direct": b6 if b6 <= 100 else None,
        "percent_x10": b6 * 10 if b6 <= 10 else None,
        "charging_candidate": b7,
        "checksum_ok": True,
    }


def parse_battery_report(
    data: bytes,
    source: str,
    *,
    cached_percent: Optional[int] = None,
    device: Optional[str] = None,
    updated_at: Optional[str] = None,
) -> BatteryStatus:
    """Parser de fallback para Feature Report 0x06 (9 bytes)."""
    raw = bytes(data)
    ts = updated_at or _now_iso()
    if len(raw) < 6 or raw[0] != P.BATTERY_REPORT_ID or not any(raw):
        raise ValueError(f"resposta 0x06 inválida: {raw.hex(' ')}")

    status_byte = raw[2]
    raw_hex = raw[:P.BATTERY_REPORT_LEN].hex(" ")

    if status_byte == STATUS_WIRED:
        pct = raw[3] if raw[3] > 0 else cached_percent
        return BatteryStatus(
            percent=pct,
            charging=True,
            stale=(raw[3] == 0),
            source="usb-c",
            updated_at=ts,
            available=True,
            status_byte=status_byte,
            raw_rx=raw_hex,
            device=device,
            protocol="feature6",
        )

    if status_byte == STATUS_WIRELESS:
        level = raw[3]
        if level > 100:
            raise ValueError(f"percentual fora da faixa: {level}")
        return BatteryStatus(
            percent=level,
            charging=False,
            stale=False,
            source=source,
            updated_at=ts,
            available=True,
            status_byte=status_byte,
            raw_rx=raw_hex,
            device=device,
            protocol="feature6",
        )

    return BatteryStatus(
        percent=cached_percent,
        charging=False,
        stale=True,
        source=source,
        updated_at=ts,
        available=False,
        status_byte=status_byte,
        raw_rx=raw_hex,
        device=device,
        protocol="feature6",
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
        if "timestamp" in data and "updated_at" not in data:
            data["updated_at"] = data.pop("timestamp")
        data.pop("extra", None)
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
    "timestamp", "device", "source", "protocol", "status_byte",
    "b3_or_b6", "b7_chg", "available", "stale", "charging", "percent",
    "raw_tx", "raw_rx", "error",
]


def append_battery_csv(csv_path: str, status: BatteryStatus) -> None:
    """Registra uma amostra de bateria em CSV (compatível com 09 04 e 0x06)."""
    os.makedirs(os.path.dirname(os.path.abspath(csv_path)), exist_ok=True)
    raw_bytes = bytes.fromhex(status.raw_rx) if status.raw_rx else b""
    b_pct = ""
    b_chg = ""
    if status.protocol == "getpower04" and len(raw_bytes) >= 8:
        b_pct, b_chg = raw_bytes[6], raw_bytes[7]
    elif len(raw_bytes) >= 4:
        b_pct = raw_bytes[3]
    exists = os.path.exists(csv_path) and os.path.getsize(csv_path) > 0
    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(CSV_HEADER)
        w.writerow([
            status.updated_at or _now_iso(),
            status.device or "",
            status.source,
            status.protocol or "",
            f"0x{status.status_byte:02x}" if status.status_byte is not None else "",
            b_pct,
            b_chg,
            status.available,
            status.stale,
            status.charging,
            status.percent if status.percent is not None else "",
            status.raw_tx or "",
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


# --- I/O hidraw (08 04 principal, 0x06 fallback, 08 03 sondagem) ---------------
def _lock_path() -> str:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and os.path.isdir(runtime):
        return os.path.join(runtime, "m719ctl-hidraw.lock")
    return f"/tmp/m719ctl-hidraw-{os.getuid()}.lock"


class _HidrawLock:
    """Serializa acesso ao hidraw entre processos via flock."""

    def __init__(self):
        self._fd: Optional[int] = None

    def __enter__(self):
        try:
            self._fd = os.open(_lock_path(), os.O_CREAT | os.O_RDWR, 0o600)
            fcntl.flock(self._fd, fcntl.LOCK_EX)
        except OSError as e:
            log.debug("flock indisponível: %s", e)
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
        return self

    def __exit__(self, *exc):
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None


def _drain_fd(fd: int) -> None:
    while select.select([fd], [], [], 0)[0]:
        try:
            if not os.read(fd, 64):
                break
        except (BlockingIOError, OSError):
            break


def _is_valid_09_reply(data: bytes, target_cmd: int) -> tuple[bool, str]:
    if len(data) < P.PACKET_SIZE:
        return False, f"tamanho={len(data)} (<{P.PACKET_SIZE})"
    pkt = data[:P.PACKET_SIZE]
    if pkt[0] != P.REPORT_IN:
        return False, f"report_id=0x{pkt[0]:02x} (!=0x09)"
    if pkt[1] != target_cmd:
        return False, f"eco=0x{pkt[1]:02x} (!=0x{target_cmd:02x})"
    if (sum(pkt) & 0xFF) != P.CHECKSUM_TARGET:
        return False, f"checksum=0x{sum(pkt) & 0xFF:02x} (!=0x55)"
    return True, "ok"


def _query_feature_08_cmd(
    path: str,
    pkt: bytes,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[Optional[bytes], list[str]]:
    assert pkt[1] not in FORBIDDEN_BATTERY_OPCODES
    target_cmd = pkt[1]
    with _HidrawLock():
        t = HidrawTransport(path)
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
                    b = bytes(data)
                    all_rx.append(b.hex(" "))
                    ok, reason = _is_valid_09_reply(b, target_cmd)
                    if ok:
                        matched = b
                        break
                    log.info("RX descartado em %s (cmd=0x%02x): %s [%s]", path, target_cmd, reason, b.hex(" "))
            if matched is None:
                inp = t.get_input_report(P.REPORT_IN, P.PACKET_SIZE)
                if inp and any(inp):
                    b = bytes(inp)
                    all_rx.append(b.hex(" "))
                    ok, reason = _is_valid_09_reply(b, target_cmd)
                    if ok:
                        matched = b
                    else:
                        log.info("HIDIOCGINPUT descartado em %s (cmd=0x%02x): %s [%s]", path, target_cmd, reason, b.hex(" "))
        finally:
            t.close()
        if matched is None:
            log.info("timeout em %s aguardando resposta 09 %02x (%.1fs)", path, target_cmd, timeout)
        return matched, all_rx


def _query_get_power(path: str, timeout: float = DEFAULT_TIMEOUT) -> Optional[bytes]:
    matched, _ = _query_feature_08_cmd(path, QUERY_POWER, timeout=timeout)
    return matched


def _query_connect_status(path: str, timeout: float = DEFAULT_TIMEOUT) -> Optional[bytes]:
    matched, _ = _query_feature_08_cmd(path, QUERY_CONNECT, timeout=timeout)
    return matched


def format_age(updated_at: Optional[str]) -> str:
    """Formata a idade de um timestamp ISO local (ex.: 'há 5 min')."""
    if not updated_at:
        return "há ? min"
    try:
        ts = time.mktime(time.strptime(updated_at, "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return "há ? min"
    mins = max(0, int((time.time() - ts) // 60))
    if mins < 1:
        return "agora"
    if mins < 60:
        return f"há {mins} min"
    hours = mins // 60
    return f"há {hours} h"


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
        stale=True,
        source=last_good.source if (last_good and source == "unknown") else source,
        updated_at=last_good.updated_at if last_good else _now_iso(),
        available=False,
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
    cands = [c for c in cands if c.has_config] or cands
    cands.sort(key=lambda c: (0 if c.pid == 0xFAB0 else 1, c.path))
    return cands


def read_battery_status(
    device: Optional[str] = None,
    *,
    retries: int = DEFAULT_RETRIES,
    timeout: float = DEFAULT_TIMEOUT,
    last_good: Optional[BatteryStatus] = None,
    use_cache: bool = True,
    candidates: Optional[list[Candidate]] = None,
    query_power_fn: Callable[[str, float], Optional[bytes]] = _query_get_power,
    query_connect_fn: Optional[Callable[[str, float], Optional[bytes]]] = _query_connect_status,
    query_feat6_fn: Callable[[str], Optional[bytes]] = _query_feature6,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> BatteryStatus:
    """Lê bateria usando 08 04 (09 04) como fonte principal e Report 0x06 como fallback.

    No dongle, 08 03 confirma se o mouse está acordado (1) ou dormindo (0).
    Se dormindo: usa o cache local; se não houver cache local, lê o último valor
    em cache do próprio dongle (08 04) com stale=True e updated_at=None, sem gravar
    no cache local.
    """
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

    last_error = "sem resposta"
    last_cand = cands[0]
    for cand in cands:
        last_cand = cand
        src = SOURCE_BY_PID.get(cand.pid, "unknown")
        log.info("poll bateria: nó=%s vid:pid=%04x:%04x fonte=%s", cand.path, cand.vid, cand.pid, src)

        # 0) No dongle, checa 08 03 (confirmado: 1=acordado, 0=dormindo).
        # No cabo USB-C (0xFAB0), o mouse está fisicamente conectado -> sempre acordado.
        if src == "dongle-2.4g" and query_connect_fn is not None:
            try:
                raw03 = query_connect_fn(cand.path, timeout)
                if raw03 is not None:
                    conn = parse_connect_status_reply(raw03)
                    log.info("08 03 em %s: online=%s (byte6=%d) rx=[%s]",
                             cand.path, conn["online"], conn["online_byte"], conn["raw_rx"])
                    if not conn["online"]:
                        if cached_pct is not None:
                            return BatteryStatus(
                                percent=cached_pct,
                                charging=False,
                                stale=True,
                                source=src,
                                updated_at=last_good.updated_at if last_good else None,
                                available=False,
                                status_byte=0x00,
                                raw_tx=QUERY_CONNECT.hex(" "),
                                raw_rx=conn["raw_rx"],
                                device=cand.path,
                                protocol="getconnect03",
                                error="mouse dormindo",
                            )
                        dongle_pct = None
                        dongle_rx = conn["raw_rx"]
                        try:
                            raw04_sleep = query_power_fn(cand.path, timeout)
                            if raw04_sleep is not None:
                                st04 = parse_get_power_reply(raw04_sleep, src, device=cand.path)
                                dongle_pct = st04.percent
                                dongle_rx = st04.raw_rx
                                log.info("08 04 (cache dongle) em %s: %s%% rx=[%s]",
                                         cand.path, dongle_pct, dongle_rx)
                        except (PermissionError, OSError, ValueError):
                            log.exception("erro ao ler 08 04 em cache do dongle %s", cand.path)
                        return BatteryStatus(
                            percent=dongle_pct,
                            charging=False,
                            stale=True,
                            source=src,
                            updated_at=None,
                            available=False,
                            status_byte=0x00,
                            raw_tx=QUERY_CONNECT.hex(" "),
                            raw_rx=dongle_rx,
                            device=cand.path,
                            protocol="getpower04-cached" if dongle_pct is not None else "getconnect03",
                            error="mouse dormindo",
                        )
                else:
                    log.info("08 03 em %s: sem resposta", cand.path)
            except (PermissionError, OSError, ValueError):
                log.exception("falha no 08 03 em %s", cand.path)

        # 1) Fonte principal: 08 04 -> 09 04
        for attempt in range(max(1, retries)):
            try:
                raw04 = query_power_fn(cand.path, timeout)
                if raw04 is not None:
                    st = parse_get_power_reply(raw04, src, device=cand.path)
                    log.info("08 04 em %s: %s%% charging=%s rx=[%s]",
                             cand.path, st.percent, st.charging, st.raw_rx)
                    if use_cache:
                        save_cached_status(st)
                    return st
                last_error = "sem resposta 09 04"
                log.info("08 04 em %s (tentativa %d/%d): sem resposta", cand.path, attempt + 1, retries)
            except PermissionError:
                last_error = f"sem permissão para {cand.path} (instale a regra udev)"
                log.warning("%s", last_error)
                break
            except (OSError, ValueError) as e:
                last_error = str(e)
                log.exception("erro no 08 04 em %s (tentativa %d/%d)", cand.path, attempt + 1, retries)
            if attempt + 1 < retries:
                sleep_fn(RETRY_GAP)

        # 2) Fallback: Report 0x06 (somente leitura)
        try:
            raw06 = query_feat6_fn(cand.path)
            if raw06 is not None:
                st = parse_battery_report(
                    raw06, src, cached_percent=cached_pct, device=cand.path
                )
                log.info("fallback 0x06 em %s: %s%% charging=%s stale=%s rx=[%s]",
                         cand.path, st.percent, st.charging, st.stale, st.raw_rx)
                if st.available and not st.stale and st.percent is not None and use_cache:
                    save_cached_status(st)
                return st
        except PermissionError:
            last_error = f"sem permissão para {cand.path} (instale a regra udev)"
            log.warning("%s", last_error)
        except (OSError, ValueError) as e:
            last_error = str(e)
            log.exception("erro no fallback 0x06 em %s", cand.path)

    return _unavailable_status(
        last_error,
        last_good=last_good,
        device=last_cand.path,
        source=SOURCE_BY_PID.get(last_cand.pid, "unknown"),
    )


def _probe_cmd(opcode: int, device: Optional[str] = None, timeout: float = DEFAULT_TIMEOUT) -> dict:
    pkt = _build_query_frame(opcode)
    cands = _select_candidates(device, None)
    if not cands:
        return {"ok": False, "error": "mouse 25a7:fa7e/fab0 não encontrado", "tx_hex": pkt.hex(" ")}
    cand = cands[0]
    src = SOURCE_BY_PID.get(cand.pid, "unknown")
    matched, all_rx = _query_feature_08_cmd(cand.path, pkt, timeout=timeout)
    t = HidrawTransport(cand.path)
    try:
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
        res["error"] = f"sem resposta 09 {opcode:02x} em {timeout:.1f}s"
        return res
    try:
        parsed = parse_probe_0904_reply(matched) if opcode == CMD_GET_POWER else parse_connect_status_reply(matched)
        res["ok"] = True
        res["parsed"] = parsed
    except ValueError as e:
        res["rx_hex"] = matched.hex(" ")
        res["error"] = str(e)
    return res


def probe_battery_0804(device: Optional[str] = None, timeout: float = DEFAULT_TIMEOUT) -> dict:
    return _probe_cmd(CMD_GET_POWER, device=device, timeout=timeout)


def probe_connect_0803(device: Optional[str] = None, timeout: float = DEFAULT_TIMEOUT) -> dict:
    return _probe_cmd(CMD_GET_CONNECT_STATUS, device=device, timeout=timeout)
