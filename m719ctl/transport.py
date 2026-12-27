# SPDX-License-Identifier: GPL-3.0-or-later
"""Acesso ao mouse via /dev/hidraw* (sem dependências externas)."""
import errno
import fcntl
import glob
import logging
import os
import select
import threading
import time

log = logging.getLogger("m719ctl.transport")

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


def _lock_path():
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and os.path.isdir(runtime):
        return os.path.join(runtime, "m719ctl-hidraw.lock")
    return f"/tmp/m719ctl-hidraw-{os.getuid()}.lock"


class HidrawLock:
    """Serializa acesso ao hidraw entre processos via flock (reentrante no mesmo processo)."""

    _proc_lock = threading.RLock()
    _depth = 0
    _shared_fd = None

    def __init__(self, timeout=2.0):
        self.timeout = float(timeout)
        self.acquired = False
        self.timed_out = False

    def __enter__(self):
        HidrawLock._proc_lock.acquire()
        if HidrawLock._depth > 0:
            HidrawLock._depth += 1
            self.acquired = True
            return self
        fd = None
        try:
            fd = os.open(_lock_path(), os.O_CREAT | os.O_RDWR, 0o600)
            deadline = time.monotonic() + max(0.0, self.timeout)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        self.timed_out = True
                        log.warning("flock timeout após %.1fs (%s)", self.timeout, _lock_path())
                        os.close(fd)
                        fd = None
                        break
                    time.sleep(0.05)
            if fd is not None:
                HidrawLock._shared_fd = fd
                HidrawLock._depth = 1
                self.acquired = True
        except OSError as e:
            log.debug("flock indisponível: %s", e)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        return self

    def __exit__(self, *exc):
        try:
            if self.acquired and HidrawLock._depth > 0:
                HidrawLock._depth -= 1
                if HidrawLock._depth == 0 and HidrawLock._shared_fd is not None:
                    fd = HidrawLock._shared_fd
                    HidrawLock._shared_fd = None
                    try:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    finally:
                        os.close(fd)
        finally:
            HidrawLock._proc_lock.release()


def probe_node_open(path):
    """Tenta abrir/fechar rapidamente um nó hidraw e retorna (ok, errno)."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
        os.close(fd)
        return True, 0
    except OSError as e:
        return False, e.errno or 0


def open_hidraw_with_retry(path, open_timeout=3.0):
    """Abre /dev/hidraw* com backoff curto em EACCES/EBUSY (corrida uaccess ao plugar)."""
    deadline = time.monotonic() + max(0.0, float(open_timeout))
    delay = 0.1
    while True:
        try:
            return os.open(path, os.O_RDWR | os.O_NONBLOCK)
        except OSError as e:
            if e.errno not in (errno.EACCES, errno.EBUSY) or time.monotonic() >= deadline:
                raise
            log.debug("open(%s) errno=%d (%s); tentando novamente em %.2fs",
                      path, e.errno, errno.errorcode.get(e.errno, "?"), delay)
            time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
            delay = min(0.5, delay * 1.5)


class HidrawTransport(Transport):
    def __init__(self, path, open_timeout=3.0):
        self.path = path
        self.fd = open_hidraw_with_retry(path, open_timeout=open_timeout)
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

    @property
    def connection_type(self):
        return "usb-c" if self.pid == 0xFAB0 else "dongle"

    @property
    def connection_label(self):
        return "cabo USB-C" if self.pid == 0xFAB0 else "dongle 2.4G"

    def __repr__(self):
        tag = "config" if self.has_config else "outra interface"
        return f"{self.path} {self.vid:04x}:{self.pid:04x} ({self.connection_label}, {tag})"


def _has_config_report(desc):
    """A interface de configuração declara um Feature Report com ID 0x08."""
    i = desc.find(b"\x85\x08")
    return i >= 0 and b"\xb1" in desc[i:i + 32]


def find_candidates():
    """Nós hidraw do mouse/dongle. Config e USB-C (0xFAB0) vêm primeiro."""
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
    found.sort(key=lambda c: (not c.has_config, 0 if c.pid == 0xFAB0 else 1, c.path))
    return found


def discover_candidates(device=None, *, config_only=False, prefer_usb=True,
                        preferred_type=None, candidates=None):
    """Função única de enumeração compartilhada por GUI, CLI e serviço."""
    cands = list(candidates) if candidates is not None else find_candidates()
    if device is not None:
        return [c for c in cands if c.path == device]
    if config_only:
        cands = [c for c in cands if c.has_config] or cands

    def _key(c):
        pref_rank = 0
        if preferred_type in ("usb-c", "dongle"):
            pref_rank = 0 if c.connection_type == preferred_type else 1
        elif prefer_usb:
            pref_rank = 0 if c.pid == 0xFAB0 else 1
        return (not c.has_config, pref_rank, c.path)

    cands.sort(key=_key)
    return cands
