import csv
import json

import pytest

from m719ctl import battery as B
from m719ctl import cli
from m719ctl.transport import Candidate

# Fixtures reais capturadas do hardware 25A7:
# 1) 25A7:FA7E (este host, /dev/hidraw1, Feature Report 0x06):
FEAT6_WIRELESS_REAL = bytes.fromhex("06 00 02 64 64 64 c4 8b a3")
# 2) 25A7:FAB0 (cabo USB-C, documentado em NOTAS-PROTOCOLO.md):
FEAT6_WIRED_REAL = bytes.fromhex("06 00 00 00 00 00 c4 8b a3")


def test_parse_wireless_real():
    st = B.parse_battery_report(
        FEAT6_WIRELESS_REAL,
        "dongle-2.4g",
        device="/dev/hidraw1",
        timestamp="2026-12-26T16:00:00",
    )
    assert st.available is True
    assert st.stale is False
    assert st.charging is False
    assert st.percent == 100
    assert st.status_byte == 0x02
    assert st.extra == (100, 100)
    assert st.raw_rx == "06 00 02 64 64 64 c4 8b a3"


def test_parse_wired_zeros_uses_cache_never_zero():
    st = B.parse_battery_report(
        FEAT6_WIRED_REAL,
        "usb-c",
        cached_percent=85,
        device="/dev/hidraw2",
    )
    assert st.available is True
    assert st.charging is True
    assert st.source == "usb-c"
    assert st.percent == 85
    assert st.stale is True  # percentual é de cache, não leitura direta


def test_parse_wired_zeros_without_cache_returns_none():
    st = B.parse_battery_report(FEAT6_WIRED_REAL, "usb-c", cached_percent=None)
    assert st.available is True
    assert st.charging is True
    assert st.percent is None
    assert st.stale is True


def test_parse_unknown_status_byte_marks_offline_and_stale():
    offline_pkt = bytes.fromhex("06 00 01 00 00 00 c4 8b a3")
    st = B.parse_battery_report(offline_pkt, "dongle-2.4g", cached_percent=70)
    assert st.available is False
    assert st.stale is True
    assert st.status_byte == 0x01
    assert st.percent == 70
    assert "offline" in st.error


def test_parse_rejects_invalid_header_or_percent():
    with pytest.raises(ValueError):
        B.parse_battery_report(bytes(9), "dongle-2.4g")
    bad_pct = bytes.fromhex("06 00 02 65 64 64 c4 8b a3")
    with pytest.raises(ValueError):
        B.parse_battery_report(bad_pct, "dongle-2.4g")


def test_wired_does_not_overwrite_wireless_cache(tmp_path):
    cache_file = str(tmp_path / "battery.json")
    wireless = B.parse_battery_report(FEAT6_WIRELESS_REAL, "dongle-2.4g", device="/dev/hidraw1")
    B.save_cached_status(wireless, cache_file)

    cands = [Candidate("/dev/hidraw2", 0x25A7, 0xFAB0, True)]
    st = B.read_battery_status(
        candidates=cands,
        last_good=B.load_cached_status(cache_file),
        use_cache=False,
        query_fn=lambda _: FEAT6_WIRED_REAL,
    )
    assert st.charging is True
    assert st.percent == 100
    assert st.source == "usb-c"


def test_read_battery_prefers_usbc_over_dongle():
    cands = [
        Candidate("/dev/hidraw1", 0x25A7, 0xFA7E, True),
        Candidate("/dev/hidraw2", 0x25A7, 0xFAB0, True),
    ]
    seen = []

    def fake_query(path):
        seen.append(path)
        return FEAT6_WIRED_REAL if path == "/dev/hidraw2" else FEAT6_WIRELESS_REAL

    st = B.read_battery_status(candidates=cands, use_cache=False, query_fn=fake_query)
    assert seen == ["/dev/hidraw2"]
    assert st.source == "usb-c"
    assert st.charging is True


def test_csv_logging(tmp_path):
    csv_file = tmp_path / "battery.csv"
    st = B.parse_battery_report(
        FEAT6_WIRELESS_REAL,
        "dongle-2.4g",
        device="/dev/hidraw1",
        timestamp="2026-12-26T16:15:00",
    )
    B.append_battery_csv(str(csv_file), st)
    B.append_battery_csv(str(csv_file), st)
    rows = list(csv.reader(csv_file.open(encoding="utf-8")))
    assert len(rows) == 3
    assert rows[0] == B.CSV_HEADER
    assert rows[1][0] == "2026-12-26T16:15:00"
    assert rows[1][3] == "0x02"
    assert rows[1][4] == "100"
    assert rows[1][7:10] == ["0xc4", "0x8b", "0xa3"]


def test_low_battery_policy_hysteresis():
    policy = B.LowBatteryPolicy(threshold=20, rearm_margin=10)
    s25 = B.BatteryStatus(percent=25, charging=False, source="dongle-2.4g")
    s20 = B.BatteryStatus(percent=20, charging=False, source="dongle-2.4g")
    s15 = B.BatteryStatus(percent=15, charging=False, source="dongle-2.4g")
    s25_after = B.BatteryStatus(percent=25, charging=False, source="dongle-2.4g")
    s30 = B.BatteryStatus(percent=30, charging=False, source="dongle-2.4g")
    stale_s10 = B.BatteryStatus(percent=10, charging=False, source="dongle-2.4g", stale=True)

    assert not policy.should_alert(s25)
    assert not policy.should_alert(stale_s10)
    assert policy.should_alert(s20) is True
    assert policy.should_alert(s15) is False       # já disparou neste ciclo
    assert policy.should_alert(s25_after) is False # abaixo de threshold + rearm_margin (30)
    assert policy.should_alert(s30) is False       # rearma em >= 30%
    assert policy.should_alert(s20) is True        # dispara novamente


def test_cli_battery_json_raw_and_csv(monkeypatch, tmp_path, capsys):
    st = B.parse_battery_report(
        FEAT6_WIRELESS_REAL,
        "dongle-2.4g",
        device="/dev/hidraw1",
        timestamp="2026-12-26T16:20:00",
    )
    monkeypatch.setattr(B, "read_battery_status", lambda device=None: st)
    csv_file = tmp_path / "out.csv"

    assert cli.main(["battery", "--json", "--csv", str(csv_file)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["percent"] == 100 and payload["status_byte"] == 2
    assert csv_file.exists()

    assert cli.main(["battery", "--raw"]) == 0
    out = capsys.readouterr().out
    assert "2026-12-26T16:20:00" in out
    assert "06 00 02 64 64 64 c4 8b a3" in out


def test_cli_wired_never_prints_zero_percent(monkeypatch, capsys):
    st = B.parse_battery_report(
        FEAT6_WIRED_REAL,
        "usb-c",
        cached_percent=90,
        device="/dev/hidraw2",
        timestamp="2026-12-26T16:21:00",
    )
    monkeypatch.setattr(B, "read_battery_status", lambda device=None: st)
    assert cli.main(["battery"]) == 0
    out = capsys.readouterr().out
    assert "Carregando (usb-c)" in out
    assert "90% (em cache)" in out
    assert " 0%" not in out
