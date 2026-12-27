from gi.repository import Gio

from m719ctl import config as C
from m719ctl import service as S


def test_config_roundtrip(tmp_path):
    p = str(tmp_path / "config.json")
    assert C.load_config(p)["show_in_top_bar"] is True
    C.save_config({"show_in_top_bar": False}, p)
    assert C.load_config(p)["show_in_top_bar"] is False


def test_service_introspection_xml_is_valid():
    node = Gio.DBusNodeInfo.new_for_xml(S.INTROSPECTION_XML)
    iface = node.lookup_interface(S.IFACE_NAME)
    assert iface is not None
    methods = {m.name for m in iface.methods}
    props = {p.name for p in iface.properties}
    signals = {s.name for s in iface.signals}
    assert {"Refresh", "SetShowInTopBar"} <= methods
    assert {"Percent", "Charging", "Available", "Stale", "Source", "LastUpdate", "ShowInTopBar"} <= props
    assert "Changed" in signals


def test_service_set_show_in_top_bar_persists(tmp_path, monkeypatch):
    cfg_file = str(tmp_path / "config.json")
    monkeypatch.setattr(C, "config_path", lambda: cfg_file)
    svc = S.BatteryService(poll_seconds=60)
    svc.set_show_in_top_bar(False)
    assert svc.show_in_top_bar is False
    assert C.load_config(cfg_file)["show_in_top_bar"] is False
    assert svc._props_dict()["ShowInTopBar"].unpack() is False


def test_service_refresh_force_queues_when_busy():
    svc = S.BatteryService(poll_seconds=60)
    svc._refreshing = True
    svc.refresh_async(force=True)
    assert svc._refresh_queued is True
