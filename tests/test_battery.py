import csv
import json

import pytest

from m719ctl import battery as B
from m719ctl import cli
from m719ctl import protocol as P
from m719ctl.transport import Candidate

# Fixtures reais capturadas do hardware 25A7:FA7E / 25A7:FAB0:
GETPOWER_WIRELESS_REAL = bytes.fromhex("09 04 00 00 00 02 0a 00 00 00 00 00 00 00 00 00 3c")
FEAT6_WIRELESS_REAL = bytes.fromhex("06 00 02 64 64 64 c4 8b a3")
FEAT6_WIRED_REAL = bytes.fromhex("06 00 00 00 00 00 c4 8b a3")


def _make_0904(level_x10: int, charging: int) -> bytes:
    body = bytearray([0x09, 0x04, 0x00, 0x00, 0x00, 0x02, level_x10, charging] + [0] * 8)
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

    # byte[7] fora de {0, 1, 2} é inválido
    with pytest.raises(ValueError):
        B.parse_get_power_reply(_make_0904(8, 3), "usb-c")


def test_parse_get_power_rejects_bad_checksum_or_out_of_range():
    with pytest.raises(ValueError):
        B.parse_get_power_reply(GETPOWER_WIRELESS_REAL[:-1] + b"\xff", "dongle-2.4g")
    with pytest.raises(ValueError):
        B.parse_get_power_reply(_make_0904(11, 0), "dongle-2.4g")


def test_read_battery_uses_0804_primary_and_falls_back_to_0x06():
    cands = [Candidate("/dev/hidraw1", 0x25A7, 0xFA7E, True)]

    st1 = B.read_battery_status(
        candidates=cands,
        use_cache=False,
        query_power_fn=lambda _p, _t: GETPOWER_WIRELESS_REAL,
        query_feat6_fn=lambda _p: pytest.fail("não deveria usar 0x06 quando 0x04 responde"),
        sleep_fn=lambda _: None,
    )
    assert st1.protocol == "getpower04"
    assert st1.percent == 100

    st2 = B.read_battery_status(
        candidates=cands,
        use_cache=False,
        query_power_fn=lambda _p, _t: None,
        query_feat6_fn=lambda _p: FEAT6_WIRELESS_REAL,
        sleep_fn=lambda _: None,
    )
    assert st2.protocol == "feature6"
    assert st2.percent == 100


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
        query_power_fn=fake_power,
        sleep_fn=lambda _: None,
    )
    assert seen == ["/dev/hidraw2"]
    assert st.source == "usb-c"
    assert st.charging is True
    assert st.percent == 90


def test_fallback_wired_zeros_uses_cache_never_zero():
    st = B.parse_battery_report(FEAT6_WIRED_REAL, "usb-c", cached_percent=85)
    assert st.available is True
    assert st.charging is True
    assert st.percent == 85
    assert st.stale is True


def test_parse_connect_status_reply():
    body = bytearray([0x09, 0x03, 0x00, 0x00, 0x00, 0x01, 0x01] + [0] * 9)
    pkt = bytes(body) + bytes([P.checksum(body)])
    res = B.parse_connect_status_reply(pkt)
    assert res["checksum_ok"] is True
    assert res["online"] is True
    assert res["online_byte"] == 1


def test_csv_logging_getpower04(tmp_path):
    csv_file = tmp_path / "battery.csv"
    st = B.parse_get_power_reply(
        GETPOWER_WIRELESS_REAL,
        "dongle-2.4g",
        device="/dev/hidraw1",
        updated_at="2026-12-26T22:25:00",
    )
    B.append_battery_csv(str(csv_file), st)
    rows = list(csv.reader(csv_file.open(encoding="utf-8")))
    assert len(rows) == 2
    assert rows[0] == B.CSV_HEADER
    assert rows[1][3] == "getpower04"
    assert rows[1][5] == "10"
    assert rows[1][6] == "0"
    assert rows[1][10] == "100"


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


def test_cli_battery_json_and_raw(monkeypatch, capsys):
    st = B.parse_get_power_reply(
        GETPOWER_WIRELESS_REAL,
        "dongle-2.4g",
        device="/dev/hidraw1",
        updated_at="2026-12-26T22:25:00",
    )
    monkeypatch.setattr(B, "read_battery_status", lambda device=None: st)

    assert cli.main(["battery", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["percent"] == 100 and payload["updated_at"] == "2026-12-26T22:25:00"

    assert cli.main(["battery", "--raw"]) == 0
    out = capsys.readouterr().out
    assert "getpower04" in out
    assert "09 04 00 00 00 02 0a 00" in out


def test_forbidden_opcodes_never_in_battery_path():
    assert set(B.FORBIDDEN_BATTERY_OPCODES) == {0x09, 0x0D}
    assert set(B.ALLOWED_BATTERY_OPCODES) == {0x03, 0x04}
    assert B.QUERY_POWER.hex(" ") == "08 04 00 00 00 00 00 00 00 00 00 00 00 00 00 00 49"
    assert B.QUERY_CONNECT.hex(" ") == "08 03 00 00 00 00 00 00 00 00 00 00 00 00 00 00 4a"
    for op in B.FORBIDDEN_BATTERY_OPCODES:
        with pytest.raises(ValueError):
            B._build_query_frame(op)
