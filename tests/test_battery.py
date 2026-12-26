import json

import pytest

from m719ctl import battery as B
from m719ctl import cli

# Fixtures reais capturadas de hardware:
# 1) 25A7:FA7E (este host, /dev/hidraw1, Feature Report 0x06):
FEAT6_WIRELESS_REAL = bytes.fromhex("06 00 02 64 64 64 c4 8b a3")
# 2) 25A7:FAB0 (cabo USB-C, documentado em NOTAS-PROTOCOLO.md):
FEAT6_WIRED_REAL = bytes.fromhex("06 00 00 00 00 00 c4 8b a3")
# 3) 3554:F5D5 / F55E (jean-devbr/redragon-battery-monitor tests/conftest.py):
COMPX_WIRELESS_REAL = bytes.fromhex("08 04 00 00 00 02 64 00 10 29 00 00 00 00 00 00 aa")
COMPX_CHARGING_REAL = bytes.fromhex("08 04 00 00 00 02 5f 01 10 5b 00 00 00 00 00 00 7c")

# Descritores reais:
DESC_25A7_IF1_REAL = bytes.fromhex(
    "05010906a1018501050719e029e715002501750195088102050719002aff0095"
    "067508150026ff008100c00603ff0900a10185020900150026ff007508950781"
    "02c0050c0901a10185051500263c0219002a3c02751095018100c005010980a1"
    "0185031981298315002501950375018102950175058101c00601ff0900a10185"
    "09090095107508150026ff008102c00604ff0902a10185060902150026ff0075"
    "089507b102c00602ff0902a10185080902150026ff0075089510b102c0"
)
DESC_3554_RECEIVER_IF1 = bytes.fromhex(
    "05010902a10185010901a1000509190129051500250195057501810295017503810105010930093116"
    "018026ff7f75109502810609381581257f750895018106050c0a380295018106c0c00603ff0900a101"
    "85020900150026ff00750895078102c0050c0901a101850526140519002a1405751095018100c00501"
    "0980a1018503198129832501950375018102950175058101c00602ff0902a101850826ff0075089510"
    "0902810009029100c00604ff0902a101850609029507b102c0"
)
DESC_3554_WIRED_IF1 = bytes.fromhex(
    "0605ff0900a10185100900150026ff00750895078102c00603ff0900a10185020900150026ff007508"
    "95078102c0050c0901a10185051500263c0219002a3c02751095018100c005010980a1018503198129"
    "8315002501950375018102950175058101c00602ff0902a1018508150026ff007508951009028100"
    "09029100c00604ff0902a10185060902150026ff0075089507b102c0"
)


def test_compx_power_query_exact():
    assert B.POWER_QUERY.hex(" ") == "08 04 00 00 00 00 00 00 00 00 00 00 00 00 00 00 49"


def test_descriptor_safety_25a7_never_matches_compx08():
    assert not B.has_compx_power_report(DESC_25A7_IF1_REAL)
    assert B.has_feature_report_6(DESC_25A7_IF1_REAL)


def test_descriptor_matches_3554_real():
    assert B.has_compx_power_report(DESC_3554_RECEIVER_IF1)
    assert B.has_compx_power_report(DESC_3554_WIRED_IF1)


def test_parse_feature6_wireless_real():
    st = B.parse_feature6_battery(FEAT6_WIRELESS_REAL, "dongle-2.4g", device="/dev/hidraw1")
    assert st.available is True
    assert st.stale is False
    assert st.percent == 100
    assert st.charging is False
    assert st.source == "dongle-2.4g"
    assert st.protocol == "feature6"
    assert st.raw_rx == "06 00 02 64 64 64 c4 8b a3"


def test_parse_feature6_wired_real():
    st = B.parse_feature6_battery(FEAT6_WIRED_REAL, "usb-c", device="/dev/hidraw2")
    assert st.available is True
    assert st.percent is None
    assert st.charging is True
    assert st.source == "usb-c"
    assert st.raw_rx == "06 00 00 00 00 00 c4 8b a3"


def test_parse_compx_wireless_real():
    st = B.parse_compx_power(COMPX_WIRELESS_REAL, "dongle-2.4g", raw_tx=B.POWER_QUERY)
    assert st.available is True
    assert st.percent == 100
    assert st.charging is False
    assert st.voltage_mv == 4137
    assert st.source == "dongle-2.4g"
    assert st.protocol == "compx08"
    assert st.raw_tx == B.POWER_QUERY.hex(" ")
    assert st.raw_rx == COMPX_WIRELESS_REAL.hex(" ")


def test_parse_compx_charging_real():
    st = B.parse_compx_power(COMPX_CHARGING_REAL, "usb-c", raw_tx=B.POWER_QUERY)
    assert st.available is True
    assert st.percent == 95
    assert st.charging is True
    assert st.voltage_mv == 4187
    assert st.source == "usb-c"


@pytest.mark.parametrize(
    "bad",
    [
        COMPX_WIRELESS_REAL[:10],
        COMPX_WIRELESS_REAL[:16] + b"\xab",  # checksum inválido
        bytes([0x08, 0x03]) + COMPX_WIRELESS_REAL[2:],  # comando errado
        bytes([0x08, 0x04, 0x01]) + COMPX_WIRELESS_REAL[3:],  # status erro (checksum tb inválido)
    ],
)
def test_parse_compx_rejects_invalid(bad):
    with pytest.raises(ValueError):
        B.parse_compx_power(bad, "dongle-2.4g")


def test_parse_compx_rejects_out_of_range_percent():
    pkt = bytearray(COMPX_WIRELESS_REAL)
    pkt[6] = 101
    pkt[16] = B.compx_checksum(bytes(pkt[:16]))
    with pytest.raises(ValueError):
        B.parse_compx_power(bytes(pkt), "dongle-2.4g")


def test_read_battery_timeout_returns_stale_cache():
    cached = B.BatteryStatus(
        percent=75,
        charging=False,
        source="dongle-2.4g",
        available=True,
        stale=False,
        timestamp="2026-12-26T15:00:00",
        protocol="compx08",
    )
    cand = B.BatteryCandidate("/dev/hidraw9", B.VID_3554, 0xF5D5, "dongle-2.4g", "compx08")
    calls = []

    def fake_query(path, timeout):
        calls.append(path)
        return None

    st = B.read_battery_status(
        candidates=[cand],
        last_good=cached,
        use_cache=False,
        retries=3,
        query_compx=fake_query,
        sleep_fn=lambda _: None,
    )
    assert len(calls) == 3
    assert st.available is False
    assert st.stale is True
    assert st.percent == 75
    assert st.source == "dongle-2.4g"
    assert st.timestamp == "2026-12-26T15:00:00"


def test_cli_battery_json_and_raw(monkeypatch, capsys):
    st = B.parse_feature6_battery(FEAT6_WIRELESS_REAL, "dongle-2.4g", device="/dev/hidraw1")
    monkeypatch.setattr(B, "read_battery_status", lambda device=None: st)

    assert cli.main(["battery", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["percent"] == 100
    assert payload["charging"] is False
    assert payload["source"] == "dongle-2.4g"
    assert payload["available"] is True

    assert cli.main(["battery", "--raw"]) == 0
    out = capsys.readouterr().out
    assert "100%" in out
    assert "06 00 02 64 64 64 c4 8b a3" in out


def test_cli_battery_unavailable_returns_2(monkeypatch, capsys):
    st = B.BatteryStatus(
        percent=None,
        charging=False,
        source="unknown",
        stale=True,
        available=False,
        error="sem resposta",
    )
    monkeypatch.setattr(B, "read_battery_status", lambda device=None: st)
    assert cli.main(["battery"]) == 2
    assert "Indisponível" in capsys.readouterr().out
