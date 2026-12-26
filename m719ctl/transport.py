# SPDX-License-Identifier: GPL-3.0-or-later
"""Acesso ao mouse via /dev/hidraw* (sem dependências externas)."""
import fcntl
import glob
import os
import select
import time

VID = 0x25A7
# Cfg.ini do app oficial: PID=0xFAB0 e PID2=0xFA7E (um é o mouse, outro o dongle 2.4G).
PIDS = (0xFAB0, 0xFA7E)


def _ioc(direction, typ, nr, size):
    return (direction << 30) | (size << 16) | (typ << 8) | nr


def HIDIOCSFEATURE(size):
    return _ioc(3, ord("H"), 0x06, size)


def HIDIOCGINPUT(size):          # kernel >= 5.11 (Mint 21+ tem 5.15/6.x)
    return _ioc(3, ord("H"), 0x0A, size)


def HIDIOCGFEATURE(size):
    return _ioc(3, ord("H"), 0x07, size)


class Transport:
    """Interface mínima que a classe Mouse usa (facilita testar com um mouse falso)."""
    path = "?"

    def send_feature(self, data):
        raise NotImplementedError

    def read_report(self, timeout):
        """Um relatório da interrupt IN, ou None."""
        raise NotImplementedError

    def get_input_report(self, report_id, size):
        """HidD_GetInputReport equivalente (o app do Windows lê assim), ou None."""
        return None

    def get_feature_report(self, report_id, size):
        return None, "não implementado"

    def flush(self):
        pass

    def close(self):
        pass


class HidrawTransport(Transport):
    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
        time.sleep(0.05)
        self.flush()

    def send_feature(self, data):
        fcntl.ioctl(self.fd, HIDIOCSFEATURE(len(data)), bytearray(data))

    def read_report(self, timeout):
        if timeout > 0 and not select.select([self.fd], [], [], timeout)[0]:
            return None
        try:
            return os.read(self.fd, 64)
        except (BlockingIOError, OSError):
            return None

    def get_input_report(self, report_id, size):
        buf = bytearray(size)
        buf[0] = report_id
        try:
            fcntl.ioctl(self.fd, HIDIOCGINPUT(size), buf)
        except OSError:
            return None
        return bytes(buf)

    def get_feature_report(self, report_id, size):
        """HIDIOCGFEATURE: pede ao dispositivo o feature report `report_id`."""
        buf = bytearray(size)
        buf[0] = report_id
        try:
            n = fcntl.ioctl(self.fd, HIDIOCGFEATURE(size), buf)
        except OSError as e:
            return None, e.strerror
        return bytes(buf[:n]) if n and n > 0 else bytes(buf), None

    def flush(self):
        for _ in range(64):
            try:
                if not os.read(self.fd, 64):
                    break
            except (BlockingIOError, OSError):
                break

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass


class Candidate:
    def __init__(self, path, vid, pid, has_config):
        self.path, self.vid, self.pid, self.has_config = path, vid, pid, has_config

    def __repr__(self):
        tag = "config" if self.has_config else "outra interface"
        return f"{self.path} {self.vid:04x}:{self.pid:04x} ({tag})"


def _has_config_report(desc):
    """A interface de configuração declara um Feature Report com ID 0x08."""
    i = desc.find(b"\x85\x08")
    return i >= 0 and b"\xb1" in desc[i:i + 32]


def find_candidates():
    """Nós hidraw do mouse/dongle. Os que expõem o Feature Report 8 vêm primeiro."""
    found = []
    for node in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        base = os.path.join(node, "device")
        try:
            uevent = open(os.path.join(base, "uevent")).read()
        except OSError:
            continue
        vid = pid = None
        for line in uevent.splitlines():
            if line.startswith("HID_ID="):
                try:
                    _, v, p = line.split("=")[1].split(":")
                    vid, pid = int(v, 16), int(p, 16)
                except ValueError:
                    pass
        if vid != VID or pid not in PIDS:
            continue
        try:
            desc = open(os.path.join(base, "report_descriptor"), "rb").read()
        except OSError:
            desc = b""
        found.append(Candidate("/dev/" + os.path.basename(node), vid, pid,
                               _has_config_report(desc)))
    found.sort(key=lambda c: not c.has_config)
    return found
