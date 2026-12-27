import csv
import json

import pytest

from m719ctl import battery as B
from m719ctl import cli
from m719ctl import protocol as P
from m719ctl.transport import Candidate

# Fixtures reais capturadas do hardware 25A7:FA7E / 25A7:FAB0:
GETPOWER_WIRELESS_REAL = bytes.fromhex("09 04 00 00 00 02 0a 00 00 00 00 00 00 00 00 00 3c")
GETCONNECT_SLEEP_REAL = bytes.fromhex("09 03 00 00 00 01 00 00 00 00 00 00 00 00 00 00 48")
FEAT6_WIRELESS_REAL = bytes.fromhex("06 00 02 64 64 64 c4 8b a3")
FEAT6_WIRED_REAL = bytes.fromhex("06 00 00 00 00 00 c4 8b a3")


def _make_0904(level_x10: int, charging: int) -> bytes:
    body = bytearray([0x09, 0x04, 0x00, 0x00, 0x00, 0x02, level_x10, charging] + [0] * 8)
    return bytes(body) + bytes([P.checksum(body)])


def _make_0903(online_byte: int, cmd: int = 0x03) -> bytes:
    body = bytearray([0x09, cmd, 0x00, 0x00, 0x00, 0x01, online_byte] + [0] * 9)
    return bytes(body) + bytes([P.checksum(body)])


def test_parse_get_power_wireless_real():
    st = B.parse_get_power_reply(
        GETPOWER_WIRELESS_REAL,
        "dongle-2.4g",
        device="/dev/hidraw1",
        updated_at="2026-12-26T22:20:00",
    )
    assert st.available is True
    assert st.stale is False
    assert st.charging is False
    assert st.percent == 100
    assert st.source == "dongle-2.4g"
    assert st.updated_at == "2026-12-26T22:20:00"
    assert st.protocol == "getpower04"


def test_parse_get_power_wired_charging_values():
    for chg in (1, 2):
        st = B.parse_get_power_reply(_make_0904(8, chg), "usb-c", device="/dev/hidraw2")
        assert st.percent == 80
        assert st.charging is True
        assert st.source == "usb-c"

    with pytest.raises(ValueError):
        B.parse_get_power_reply(_make_0904(8, 3), "usb-c")


def test_parse_get_power_rejects_bad_checksum_or_out_of_range():
    with pytest.raises(ValueError):
        B.parse_get_power_reply(GETPOWER_WIRELESS_REAL[:-1] + b"\xff", "dongle-2.4g")
    with pytest.raises(ValueError):
        B.parse_get_power_reply(_make_0904(11, 0), "dongle-2.4g")


def test_probe_0904_parser_valid_and_invalid():
    res = B.parse_probe_0904_reply(bytes.fromhex("09 04 00 00 00 02 08 00 00 00 00 00 00 00 00 00 3e"))
    assert res["checksum_ok"] is True
    assert res["byte6"] == 8 and res["percent_x10"] == 80 and res["charging_candidate"] == 0
    with pytest.raises(ValueError):
        B.parse_probe_0904_reply(GETPOWER_WIRELESS_REAL[:10])


def test_parse_wireless_real():
    st = B.parse_battery_report(FEAT6_WIRELESS_REAL, "dongle-2.4g", device="/dev/hidraw1")
    assert st.available is True and st.stale is False and st.percent == 100


def test_parse_wired_zeros_uses_cache_never_zero():
    st = B.parse_battery_report(FEAT6_WIRED_REAL, "usb-c", cached_percent=85)
    assert st.available is True and st.charging is True and st.percent == 85 and st.stale is True


def test_parse_wired_zeros_without_cache_returns_none():
    st = B.parse_battery_report(FEAT6_WIRED_REAL, "usb-c", cached_percent=None)
    assert st.available is True and st.charging is True and st.percent is None and st.stale is True


def test_parse_unknown_status_byte_marks_offline_and_stale():
    offline_pkt = bytes.fromhex("06 00 01 00 00 00 c4 8b a3")
    st = B.parse_battery_report(offline_pkt, "dongle-2.4g", cached_percent=70)
    assert st.available is False and st.stale is True and st.percent == 70


def test_parse_rejects_invalid_header_or_percent():
    with pytest.raises(ValueError):
        B.parse_battery_report(bytes(9), "dongle-2.4g")
    with pytest.raises(ValueError):
        B.parse_battery_report(bytes.fromhex("06 00 02 65 64 64 c4 8b a3"), "dongle-2.4g")


def test_parse_connect_status_valid_and_invalid():
    res_sleep = B.parse_connect_status_reply(GETCONNECT_SLEEP_REAL)
    assert res_sleep["checksum_ok"] is True
    assert res_sleep["online_byte"] == 0 and res_sleep["online"] is False

    res_awake = B.parse_connect_status_reply(_make_0903(1))
    assert res_awake["online_byte"] == 1 and res_awake["online"] is True

    with pytest.raises(ValueError):
        B.parse_connect_status_reply(GETCONNECT_SLEEP_REAL[:-1] + b"\xff")  # checksum inválido
    with pytest.raises(ValueError):
        B.parse_connect_status_reply(_make_0903(1, cmd=0x04))  # echo errado
    with pytest.raises(ValueError):
        B.parse_connect_status_reply(_make_0903(2))  # byte[6] fora de {0, 1}


def test_sleeping_dongle_marks_stale_and_does_not_overwrite_cache(tmp_path):
    cache_file = str(tmp_path / "battery.json")
    awake_st = B.parse_get_power_reply(
        _make_0904(8, 0), "dongle-2.4g", device="/dev/hidraw1", updated_at="2026-12-26T22:00:00"
    )
    B.save_cached_status(awake_st, cache_file)

    cands = [Candidate("/dev/hidraw1", 0x25A7, 0xFA7E, True)]
    st = B.read_battery_status(
        candidates=cands,
        last_good=B.load_cached_status(cache_file),
        use_cache=False,
        query_connect_fn=lambda _p, _t: GETCONNECT_SLEEP_REAL,
        query_power_fn=lambda _p, _t: pytest.fail("não deve usar 0x04 em cache quando 0x03=offline"),
        sleep_fn=lambda _: None,
    )
    assert st.available is False
    assert st.stale is True
    assert st.percent == 80
    assert st.updated_at == "2026-12-26T22:00:00"


def test_sleeping_dongle_without_local_cache_uses_dongle_0804_without_saving(tmp_path, monkeypatch):
    cache_file = str(tmp_path / "battery.json")
    monkeypatch.setattr(B, "cache_path", lambda: cache_file)
    cands = [Candidate("/dev/hidraw1", 0x25A7, 0xFA7E, True)]

    st = B.read_battery_status(
        candidates=cands,
        use_cache=True,
        query_connect_fn=lambda _p, _t: GETCONNECT_SLEEP_REAL,
        query_power_fn=lambda _p, _t: _make_0904(7, 0),
        sleep_fn=lambda _: None,
    )
    assert st.available is False
    assert st.stale is True
    assert st.percent == 70
    assert st.updated_at is None
    assert not (tmp_path / "battery.json").exists()


def test_read_battery_uses_0804_primary_and_falls_back_to_0x06():
    cands = [Candidate("/dev/hidraw1", 0x25A7, 0xFA7E, True)]

    st1 = B.read_battery_status(
        candidates=cands,
        use_cache=False,
        query_connect_fn=lambda _p, _t: _make_0903(1),
        query_power_fn=lambda _p, _t: GETPOWER_WIRELESS_REAL,
        query_feat6_fn=lambda _p: pytest.fail("não deveria usar 0x06 quando 0x04 responde"),
        sleep_fn=lambda _: None,
    )
    assert st1.protocol == "getpower04" and st1.percent == 100

    st2 = B.read_battery_status(
        candidates=cands,
        use_cache=False,
        query_connect_fn=lambda _p, _t: _make_0903(1),
        query_power_fn=lambda _p, _t: None,
        query_feat6_fn=lambda _p: FEAT6_WIRELESS_REAL,
        sleep_fn=lambda _: None,
    )
    assert st2.protocol == "feature6" and st2.percent == 100


def test_read_battery_prefers_usbc_over_dongle():
    cands = [
        Candidate("/dev/hidraw1", 0x25A7, 0xFA7E, True),
        Candidate("/dev/hidraw2", 0x25A7, 0xFAB0, True),
    ]
    seen = []

    def fake_power(path, _timeout):
        seen.append(path)
        return _make_0904(9, 1) if path == "/dev/hidraw2" else GETPOWER_WIRELESS_REAL

    st = B.read_battery_status(
        candidates=cands,
        use_cache=False,
        query_connect_fn=lambda _p, _t: _make_0903(1),
        query_power_fn=fake_power,
        sleep_fn=lambda _: None,
    )
    assert seen == ["/dev/hidraw2"]
    assert st.source == "usb-c" and st.charging is True and st.percent == 90


def test_wired_does_not_overwrite_wireless_cache(tmp_path):
    cache_file = str(tmp_path / "battery.json")
    wireless = B.parse_battery_report(FEAT6_WIRELESS_REAL, "dongle-2.4g", device="/dev/hidraw1")
    B.save_cached_status(wireless, cache_file)

    cands = [Candidate("/dev/hidraw2", 0x25A7, 0xFAB0, True)]
    st = B.read_battery_status(
        candidates=cands,
        last_good=B.load_cached_status(cache_file),
        use_cache=False,
        query_power_fn=lambda _p, _t: None,
        query_feat6_fn=lambda _p: FEAT6_WIRED_REAL,
        sleep_fn=lambda _: None,
    )
    assert st.charging is True and st.percent == 100 and st.source == "usb-c"


def test_csv_logging(tmp_path):
    csv_file = tmp_path / "battery.csv"
    st = B.parse_get_power_reply(
        GETPOWER_WIRELESS_REAL,
        "dongle-2.4g",
        device="/dev/hidraw1",
        updated_at="2026-12-26T22:25:00",
    )
    B.append_battery_csv(str(csv_file), st)
    rows = list(csv.reader(csv_file.open(encoding="utf-8")))
    assert len(rows) == 2 and rows[0] == B.CSV_HEADER
    assert rows[1][3] == "getpower04" and rows[1][5] == "10" and rows[1][10] == "100"


def test_low_battery_policy_hysteresis():
    policy = B.LowBatteryPolicy(threshold=20, rearm_margin=10)
    s20 = B.BatteryStatus(percent=20, charging=False, stale=False, source="dongle-2.4g")
    s10 = B.BatteryStatus(percent=10, charging=False, stale=False, source="dongle-2.4g")
    s20_again = B.BatteryStatus(percent=20, charging=False, stale=False, source="dongle-2.4g")
    s30 = B.BatteryStatus(percent=30, charging=False, stale=False, source="dongle-2.4g")

    assert policy.should_alert(s20) is True
    assert policy.should_alert(s10) is False
    assert policy.should_alert(s20_again) is False
    assert policy.should_alert(s30) is False
    assert policy.should_alert(s20) is True


def test_cli_battery_json_raw_and_csv(monkeypatch, tmp_path, capsys):
    st = B.parse_get_power_reply(
        GETPOWER_WIRELESS_REAL,
        "dongle-2.4g",
        device="/dev/hidraw1",
        updated_at="2026-12-26T22:25:00",
    )
    monkeypatch.setattr(B, "read_battery_status", lambda device=None: st)
    csv_file = tmp_path / "out.csv"

    assert cli.main(["battery", "--json", "--csv", str(csv_file)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["percent"] == 100 and payload["updated_at"] == "2026-12-26T22:25:00"
    assert csv_file.exists()

    assert cli.main(["battery", "--raw"]) == 0
    out = capsys.readouterr().out
    assert "getpower04" in out and "09 04 00 00 00 02 0a 00" in out


def test_cli_wired_never_prints_zero_percent(monkeypatch, capsys):
    from m719ctl import service as S

    st = B.parse_battery_report(
        FEAT6_WIRED_REAL, "usb-c", cached_percent=90, device="/dev/hidraw2", updated_at="2026-12-26T22:26:00"
    )
    monkeypatch.setattr(S, "query_service_battery", lambda refresh=True: None)
    monkeypatch.setattr(B, "read_battery_status", lambda device=None: st)
    assert cli.main(["battery"]) == 0
    out = capsys.readouterr().out
    assert "Carregando (usb-c)" in out and "90% (em cache)" in out and " 0%" not in out


def test_forbidden_opcodes_never_in_battery_path():
    assert set(B.FORBIDDEN_BATTERY_OPCODES) == {0x09, 0x0D}
    assert set(B.ALLOWED_BATTERY_OPCODES) == {0x03, 0x04}
    assert B.QUERY_POWER.hex(" ") == "08 04 00 00 00 00 00 00 00 00 00 00 00 00 00 00 49"
    assert B.QUERY_CONNECT.hex(" ") == "08 03 00 00 00 00 00 00 00 00 00 00 00 00 00 00 4a"
    for op in B.FORBIDDEN_BATTERY_OPCODES:
        with pytest.raises(ValueError):
            B._build_query_frame(op)


def test_is_valid_09_reply_discards_crossed_or_corrupt_frames():
    ok, _ = B._is_valid_09_reply(GETPOWER_WIRELESS_REAL, B.CMD_GET_POWER)
    assert ok is True

    # Eco errado (09 03 quando esperava 09 04) é descartado
    ok_cross, reason_cross = B._is_valid_09_reply(GETCONNECT_SLEEP_REAL, B.CMD_GET_POWER)
    assert ok_cross is False and "eco=" in reason_cross

    # Checksum inválido é descartado
    ok_ck, reason_ck = B._is_valid_09_reply(GETPOWER_WIRELESS_REAL[:-1] + b"\xff", B.CMD_GET_POWER)
    assert ok_ck is False and "checksum=" in reason_ck

    # Frame curto é descartado
    ok_short, _ = B._is_valid_09_reply(GETPOWER_WIRELESS_REAL[:8], B.CMD_GET_POWER)
    assert ok_short is False


def test_usbc_skips_0803_and_uses_0804_directly():
    cands = [Candidate("/dev/hidraw4", 0x25A7, 0xFAB0, True)]
    st = B.read_battery_status(
        candidates=cands,
        use_cache=False,
        query_connect_fn=lambda _p, _t: pytest.fail("cabo USB-C não deve depender de 08 03"),
        query_power_fn=lambda _p, _t: _make_0904(8, 1),
        sleep_fn=lambda _: None,
    )
    assert st.available is True
    assert st.charging is True
    assert st.percent == 80
    assert st.source == "usb-c"


def test_cli_battery_prefers_service_when_running(monkeypatch, capsys):
    from m719ctl import service as S

    svc_st = B.BatteryStatus(
        percent=90, charging=False, stale=False, source="dongle-2.4g",
        updated_at="2026-12-26T23:55:00", available=True, protocol="dbus",
    )
    monkeypatch.setattr(S, "query_service_battery", lambda refresh=True: svc_st)
    monkeypatch.setattr(B, "read_battery_status", lambda **_kw: pytest.fail("não deve abrir hidraw quando serviço responde"))
    assert cli.main(["battery"]) == 0
    assert "90%" in capsys.readouterr().out


def test_cli_doctor_runs(monkeypatch, capsys):
    monkeypatch.setattr("m719ctl.cli.discover_candidates", lambda: [])
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "systemd --user" in out and "hidraw" in out and "D-Bus" in out
