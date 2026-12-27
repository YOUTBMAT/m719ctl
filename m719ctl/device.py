# SPDX-License-Identifier: GPL-3.0-or-later
"""Operações de alto nível sobre o mouse (leitura, escrita verificada, backup)."""
import errno
import json
import logging
import os
import time

from . import protocol as P
from .transport import HidrawLock, HidrawTransport, discover_candidates

logger = logging.getLogger("m719ctl.device")


class MouseError(Exception):
    pass


class NoDevice(MouseError):
    pass


class NoReply(MouseError):
    pass


class VerifyError(MouseError):
    pass


RETRIES = 4            # o primeiro comando às vezes só "acorda" o mouse
REPLY_WINDOW = 0.25    # segundos esperando cada resposta
WRITE_GAP = 0.02


def _match_reply(data, addr):
    """Resposta de leitura: 09 08 00 <hi> <lo> <len> dados..."""
    return (len(data) >= 12 and data[0] == P.REPORT_IN and data[1] == P.OP_READ
            and data[3] == (addr >> 8) & 0xFF and data[4] == addr & 0xFF)


class Mouse:
    def __init__(self, transport, dry_run=False, log=None):
        self.t = transport
        self.dry_run = dry_run
        self.log = log or (lambda msg: None)

    # ---- abertura -----------------------------------------------------------------
    @classmethod
    def open(cls, path=None, dry_run=False, log=None, preferred_type=None):
        """Abre o nó indicado, ou testa os candidatos até um responder a uma leitura."""
        emit = log or logger.debug
        if path:
            emit(f"abrindo nó explícito {path}")
            with HidrawLock(timeout=2.0) as lk:
                if lk.timed_out:
                    emit(f"aviso: flock timeout ao abrir {path}")
                return cls(HidrawTransport(path), dry_run, log)
        cands = discover_candidates(preferred_type=preferred_type)
        if not cands:
            emit("nenhum nó hidraw 25a7:fa7e/fab0 encontrado")
            raise NoDevice("mouse não encontrado (cabo/dongle conectado? regra udev instalada?)")
        errors = []
        for c in cands:
            emit(f"tentando {c.path} vid:pid={c.vid:04x}:{c.pid:04x} tipo={c.connection_type} config={c.has_config}")
            m = None
            success = False
            for attempt in range(2):
                try:
                    with HidrawLock(timeout=2.0) as lk:
                        if lk.timed_out:
                            emit(f"aviso: flock timeout em {c.path} (tentativa {attempt + 1})")
                        m = cls(HidrawTransport(c.path), dry_run, log)
                        # Primeiro tenta testar via feature report de bateria (mais confiável no dongle)
                        data, _ = m.t.get_feature_report(P.BATTERY_REPORT_ID, P.BATTERY_REPORT_LEN)
                        if data is not None and any(data):
                            success = True
                            break
                        m.read(P.POLLING_ADDR, 2)
                        success = True
                        break
                except (NoReply, OSError) as e:
                    err_no = getattr(e, "errno", None)
                    emit(f"falha em {c.path} (tentativa {attempt + 1}): errno={err_no} {e}")
                    if m is not None:
                        try:
                            m.close()
                        except Exception:
                            pass
                        m = None
                    if attempt == 1:
                        msg = getattr(e, "strerror", str(e)) if isinstance(e, OSError) else "sem resposta"
                        if err_no == errno.EACCES:
                            msg = "Permission denied (execute 'sudo sh packaging/install.sh')"
                        errors.append(f"{c.path}: {msg}")
            if success:
                emit(f"conectado em {c.path} ({c.connection_type})")
                return m
        raise NoDevice("nenhum nó respondeu: " + "; ".join(errors))

    def close(self):
        self.t.close()

    # ---- leitura ------------------------------------------------------------------
    def _wait_reply(self, addr, window):
        deadline = time.monotonic() + window
        while time.monotonic() < deadline:
            data = self.t.read_report(min(0.05, max(0.0, deadline - time.monotonic())))
            if data and _match_reply(data, addr):
                return data
            # como o app do Windows: lê o Input Report 9 ativamente
            data = self.t.get_input_report(P.REPORT_IN, P.PACKET_SIZE)
            if data and _match_reply(data, addr):
                return data
        return None

    def _read_chunk(self, addr, n):
        for _ in range(RETRIES):
            self.t.flush()                       # não aceitar resposta velha
            self.t.send_feature(P.build_read(addr, n))
            reply = self._wait_reply(addr, REPLY_WINDOW)
            if reply is not None:
                payload = reply[6:6 + n]
                if len(payload) == n:
                    return bytes(payload)
        raise NoReply(f"sem resposta ao ler 0x{addr:04X}")

    def read(self, addr, length):
        out = b""
        while len(out) < length:
            n = min(8, length - len(out))
            out += self._read_chunk(addr + len(out), n)
        return out

    def snapshot(self):
        with HidrawLock(timeout=2.0):
            return self.read(0, P.CONFIG_SIZE)

    def read_battery(self, nudge=False):
        """Status de energia (Report ID 6). Fica fora do mapa de endereços 0x00-0xA7.

        Tenta ler via feature report (HIDIOCGFEATURE) e faz fallback para input report
        (HIDIOCGINPUT) caso o firmware/kernel não suporte feature report em algum nó.
        """
        data, err = self.t.get_feature_report(P.BATTERY_REPORT_ID, P.BATTERY_REPORT_LEN)
        if data is None or not any(data):
            data = self.t.get_input_report(P.BATTERY_REPORT_ID, P.BATTERY_REPORT_LEN)
            err = "fallback to input report" if data else f"não foi possível ler o status de energia ({err})"
        if data is None:
            raise MouseError(f"não foi possível ler o status de energia ({err})")
        info = P.parse_battery(data)
        if info is None:
            raise MouseError("resposta de bateria em formato inesperado: " + data.hex())
        if nudge:
            try:
                self.t.send_feature(data)                     # eco: mesmos bytes, nada muda
            except OSError:
                pass
            time.sleep(0.1)
            data2, err2 = self.t.get_feature_report(P.BATTERY_REPORT_ID, P.BATTERY_REPORT_LEN)
            if data2 is None or not any(data2):
                data2 = self.t.get_input_report(P.BATTERY_REPORT_ID, P.BATTERY_REPORT_LEN)
            info["after_nudge"] = P.parse_battery(data2) if data2 else None
        return info

    # ---- escrita ------------------------------------------------------------------
    def commit(self):
        if self.dry_run:
            self.log("commit " + P.build_commit().hex())
            return
        self.t.send_feature(P.build_commit())
        time.sleep(0.05)

    def _expected_bytes(self, packets):
        """(addr, dados) que os pacotes de escrita deveriam deixar na memória."""
        return [((p[3] << 8) | p[4], p[6:6 + p[5]]) for p in packets]

    def write_packets(self, packets, verify=True):
        """Envia os pacotes, confere lendo de volta (até 3 tentativas) e faz o commit."""
        if self.dry_run:
            for p in packets:
                self.log(p.hex())
            self.commit()
            return
        expected = self._expected_bytes(packets)
        with HidrawLock(timeout=2.0):
            for attempt in range(3):
                for p in packets:
                    self.t.send_feature(p)
                    time.sleep(WRITE_GAP)
                if not verify:
                    break
                if all(self.read(a, len(d)) == bytes(d) for a, d in expected):
                    break
            else:
                raise VerifyError("o mouse não confirmou a escrita (leitura de volta difere)")
            self.commit()

    # ---- operações de alto nível ----------------------------------------------------
    def set_polling(self, hz):
        self.write_packets(P.polling_packets(hz))

    def set_dpi_stages(self, values):
        self.write_packets(P.dpi_table_packets(values))

    def set_dpi_colors(self, colors):
        self.write_packets(P.dpi_color_packets(colors))

    def set_led(self, effect, rgb=(255, 0, 0), speed=5, brightness=10):
        with HidrawLock(timeout=2.0):
            if effect == P.EFFECT_OFF:
                cur = self.read(P.LED_ADDR, 7)
                if not P.record_ok(cur):
                    raise MouseError("registro de LED lido não passou no checksum; abortando")
                self.write_packets(P.led_off_packets(cur[:6]))
            else:
                self.write_packets(P.led_packets(effect, rgb, speed, brightness))

    def set_dpi_effect(self, mode):
        """mode: 0 desliga; 1/2 escolhe o modo; True mantém o modo atual (ou usa 1)."""
        with HidrawLock(timeout=2.0):
            cfg = P.decode_config(self.read(0, P.CONFIG_SIZE))["dpi_effect"]
            tail = cfg["tail"] if cfg["ok"] else P.DPI_EFFECT_TAIL_DEFAULT   # preserva brilho/velocidade
            if mode is True:
                mode = cfg["mode"] if cfg["ok"] and cfg["mode"] else 1
            self.write_packets(P.dpi_effect_packets(int(mode), tail))

    def read_buttons(self):
        """As 16 ações atuais; recusa se algum registro não passar no checksum."""
        raw = self.read(P.BUTTON_ADDR, 4 * P.BUTTON_COUNT)
        recs = [raw[i:i + 4] for i in range(0, len(raw), 4)]
        if not all(P.record_ok(r) for r in recs):
            raise MouseError("tabela de botões lida com checksum inválido; abortando")
        return [tuple(r[:3]) for r in recs]

    def set_buttons(self, changes):
        """changes: {índice: (tipo, p1, p2)}. Lê a tabela, troca só esses e regrava as 16."""
        with HidrawLock(timeout=2.0):
            table = self.read_buttons()
            for idx, action in changes.items():
                if not 0 <= idx < P.BUTTON_COUNT:
                    raise ValueError(f"botão {idx} fora de 0..{P.BUTTON_COUNT - 1}")
                table[idx] = tuple(action)
            self.write_packets(P.button_packets(table))      # valida "pelo menos um clique esquerdo"

    # ---- backup / restauração ---------------------------------------------------------
    def backup(self, directory=None):
        data = self.snapshot()
        directory = directory or os.path.join(
            os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share")),
            "m719ctl", "backups")
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, time.strftime("%Y%m%d-%H%M%S") + ".json")
        with open(path, "w") as f:
            json.dump({"version": 1, "size": len(data), "data": data.hex()}, f)
        return path

    def restore(self, path):
        with open(path) as f:
            blob = json.load(f)
        data = bytes.fromhex(blob["data"])
        if len(data) != P.CONFIG_SIZE:
            raise MouseError("backup com tamanho inesperado")
        self.write_packets(P.write_packets(0, data, chunk=8))
