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
    assert {"Percent", "Charging", "Available", "Stale", "Source", "LastUpdate", "LastUpdateUnix", "ShowInTopBar"} <= props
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


def test_service_last_update_unix():
    from m719ctl import battery as B
    svc = S.BatteryService(poll_seconds=60)
    svc.status = B.BatteryStatus(
        percent=90, charging=False, stale=False, source="dongle-2.4g",
        updated_at="2026-12-27T00:10:00", available=True,
    )
    props = svc._props_dict()
    assert props["LastUpdateUnix"].unpack() > 0
    svc.status = B.BatteryStatus(
        percent=90, charging=False, stale=True, source="dongle-2.4g",
        updated_at=None, available=False,
    )
    assert svc._props_dict()["LastUpdateUnix"].unpack() == 0


def test_service_emit_changed_builds_valid_gvariants():
    class FakeConn:
        def __init__(self):
            self.emitted = []

        def emit_signal(self, dest, path, iface, name, variant):
            self.emitted.append((iface, name, variant.unpack()))

    svc = S.BatteryService(poll_seconds=60)
    svc.connection = FakeConn()
    svc._emit_changed()
    assert len(svc.connection.emitted) == 2
    assert svc.connection.emitted[0][1] == "Changed"
    assert svc.connection.emitted[1][1] == "PropertiesChanged"
    assert "ShowInTopBar" in svc.connection.emitted[1][2][1]
