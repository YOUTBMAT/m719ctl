import errno
import pytest

from m719ctl import transport as T


def test_discover_candidates_prefers_usb_by_default():
    cands = [
        T.Candidate("/dev/hidraw0", 0x25A7, 0xFA7E, False),
        T.Candidate("/dev/hidraw3", 0x25A7, 0xFA7E, True),
        T.Candidate("/dev/hidraw5", 0x25A7, 0xFAB0, True),
    ]
    out = T.discover_candidates(config_only=True, candidates=cands)
    assert [c.path for c in out] == ["/dev/hidraw5", "/dev/hidraw3"]
    assert out[0].connection_type == "usb-c"
    assert out[1].connection_type == "dongle"


def test_discover_candidates_respects_preferred_dongle():
    cands = [
        T.Candidate("/dev/hidraw3", 0x25A7, 0xFA7E, True),
        T.Candidate("/dev/hidraw5", 0x25A7, 0xFAB0, True),
    ]
    out = T.discover_candidates(config_only=True, preferred_type="dongle", candidates=cands)
    assert [c.path for c in out] == ["/dev/hidraw3", "/dev/hidraw5"]


def test_discover_candidates_filters_explicit_device():
    cands = [
        T.Candidate("/dev/hidraw3", 0x25A7, 0xFA7E, True),
        T.Candidate("/dev/hidraw5", 0x25A7, 0xFAB0, True),
    ]
    out = T.discover_candidates(device="/dev/hidraw3", candidates=cands)
    assert [c.path for c in out] == ["/dev/hidraw3"]


def test_open_hidraw_with_retry_handles_eacces_then_succeeds(monkeypatch):
    attempts = {"n": 0}

    def fake_open(path, flags):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise OSError(errno.EACCES, "Permission denied")
        return 42

    monkeypatch.setattr(T.os, "open", fake_open)
    monkeypatch.setattr(T.time, "sleep", lambda _s: None)
    assert T.open_hidraw_with_retry("/dev/hidraw4", open_timeout=1.0) == 42
    assert attempts["n"] == 3


def test_open_hidraw_with_retry_stops_on_enoent(monkeypatch):
    def fake_open(path, flags):
        raise OSError(errno.ENOENT, "No such file or directory")

    monkeypatch.setattr(T.os, "open", fake_open)
    with pytest.raises(OSError) as exc:
        T.open_hidraw_with_retry("/dev/hidraw4", open_timeout=1.0)
    assert exc.value.errno == errno.ENOENT


def test_hidraw_lock_is_reentrant(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    with T.HidrawLock(timeout=0.5) as outer:
        assert outer.acquired
        with T.HidrawLock(timeout=0.5) as inner:
            assert inner.acquired
    assert (tmp_path / "m719ctl-hidraw.lock").exists()
