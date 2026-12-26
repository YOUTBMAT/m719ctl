"""Mouse falso em memória: valida checksums e responde como o firmware (Report ID 9)."""
import collections
from m719ctl import protocol as P
from m719ctl.transport import Transport


def default_memory():
    m = bytearray(0x200)
    m[0:2] = bytes(P.record([P.POLLING_RATES[1000]]))
    d = []
    for dpi in (500, 1000, 2400, 3000, 10000):
        c, f = P.dpi_encode(dpi)
        d += P.record([c, c, f])
    m[P.DPI_ADDR:P.DPI_ADDR + 20] = bytes(d)
    cols = []
    for rgb in ((255, 0, 0), (0, 255, 255), (0, 255, 0), (255, 255, 0), (255, 0, 255)):
        cols += P.record(rgb)
    m[P.DPI_COLOR_ADDR:P.DPI_COLOR_ADDR + 20] = bytes(cols)
    m[P.DPI_EFFECT_ADDR:P.DPI_EFFECT_ADDR + 6] = bytes(P.record([2]) + P.record([0x80]) + P.record([3]))
    acts = {0: (1, 1, 0), 1: (1, 2, 0), 2: (1, 4, 0), 3: (1, 8, 0), 4: (1, 0x10, 0),
            6: (9, 0, 0), 8: (4, 0x28, 3), 10: (2, 2, 0), 11: (2, 3, 0)}
    for i in range(16):
        m[P.BUTTON_ADDR + 4 * i:P.BUTTON_ADDR + 4 * i + 4] = bytes(P.record(list(acts.get(i, (0, 0, 0)))))
    m[P.LED_ADDR:P.LED_ADDR + 7] = bytes(P.record(P.led_bytes(P.EFFECT_STREAMING, (255, 0, 0), 6, 10)))
    return m


class FakeMouse(Transport):
    path = "fake"

    def __init__(self, via="interrupt", drop_writes=False, silent=False,
                wired=False, battery_percent=100):
        self.mem = default_memory()
        self.via = via                    # "interrupt" ou "getinput"
        self.drop_writes = drop_writes
        self.silent = silent
        self.queue = collections.deque()
        self.pending = None               # última resposta (para GetInputReport)
        self.sent = []
        self.commits = 0
        self.wired = wired
        self.battery_percent = battery_percent

    def _config_send_feature(self, data):
        data = bytes(data)
        self.sent.append(data)
        assert len(data) == 17 and data[0] == 0x08, "pacote fora do formato"
        assert P.record_ok(data), "checksum do pacote não fecha em 0x55"
        op, addr, n = data[1], (data[3] << 8) | data[4], data[5]
        if op == P.OP_WRITE:
            if not self.drop_writes:
                self.mem[addr:addr + n] = data[6:6 + n]
        elif op == P.OP_READ:
            if self.silent:
                return
            body = [P.REPORT_IN, P.OP_READ, 0, data[3], data[4], n] + list(self.mem[addr:addr + n])
            body += [0] * (16 - len(body))
            reply = bytes(body + [P.checksum(body)])
            if self.via == "interrupt":
                self.queue.append(reply)
            else:
                self.pending = reply
        elif op == P.OP_COMMIT:
            self.commits += 1

    def read_report(self, timeout):
        return self.queue.popleft() if self.queue else None

    def get_input_report(self, report_id, size):
        return self.pending if self.via == "getinput" else None

    def get_feature_report(self, report_id, size):
        if report_id != P.BATTERY_REPORT_ID:
            return None, "não simulado"
        if self.wired:
            body = [P.BATTERY_REPORT_ID, 0, 0, 0, 0, 0, 0xc4, 0x8b, 0xa3]
        else:
            p = self.battery_percent
            body = [P.BATTERY_REPORT_ID, 0, 2, p, p, p, 0xc4, 0x8b, 0xa3]
        return bytes((body + [0] * size)[:size]), None

    def send_feature(self, data):
        data = bytes(data)
        if data and data[0] == P.BATTERY_REPORT_ID:
            self.battery_nudges = getattr(self, "battery_nudges", 0) + 1
            return
        self._config_send_feature(data)

    def flush(self):
        self.queue.clear()
        self.pending = None
