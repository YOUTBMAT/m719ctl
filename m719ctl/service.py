# SPDX-License-Identifier: GPL-3.0-or-later
"""Serviço de usuário D-Bus (org.m719ctl.Battery) para polling da bateria."""
from __future__ import annotations

import argparse
import logging
import sys
import threading
import time
from typing import Optional

from gi.repository import Gio, GLib

from . import battery as B
from . import config as C

log = logging.getLogger("m719ctl.service")

BUS_NAME = "org.m719ctl.Battery"
OBJ_PATH = "/org/m719ctl/Battery"
IFACE_NAME = "org.m719ctl.Battery"
POLL_INTERVAL_S = 60
LOW_NOTIFY_THRESHOLD = 20

INTROSPECTION_XML = f"""
<node>
  <interface name="{IFACE_NAME}">
    <method name="Refresh"/>
    <method name="SetShowInTopBar">
      <arg type="b" name="show" direction="in"/>
    </method>
    <signal name="Changed">
      <arg type="i" name="percent"/>
      <arg type="b" name="charging"/>
      <arg type="b" name="available"/>
      <arg type="b" name="stale"/>
      <arg type="s" name="last_update"/>
      <arg type="b" name="show_in_top_bar"/>
    </signal>
    <property type="i" name="Percent" access="read"/>
    <property type="b" name="Charging" access="read"/>
    <property type="b" name="Available" access="read"/>
    <property type="b" name="Stale" access="read"/>
    <property type="s" name="Source" access="read"/>
    <property type="s" name="LastUpdate" access="read"/>
    <property type="t" name="LastUpdateUnix" access="read"/>
    <property type="b" name="ShowInTopBar" access="readwrite"/>
  </interface>
</node>
"""


def send_low_battery_notification(connection: Gio.DBusConnection, percent: int) -> None:
    """Envia notificação única de bateria baixa via org.freedesktop.Notifications."""
    try:
        connection.call(
            "org.freedesktop.Notifications",
            "/org/freedesktop/Notifications",
            "org.freedesktop.Notifications",
            "Notify",
            GLib.Variant(
                "(susssasa{sv}i)",
                (
                    "m719ctl",
                    0,
                    "battery-low-symbolic",
                    "Bateria do mouse baixa",
                    f"Redragon M719 RGB PRO está em {percent}%.",
                    [],
                    {"urgency": GLib.Variant("y", 2)},
                    5000,
                ),
            ),
            None,
            Gio.DBusCallFlags.NONE,
            2000,
            None,
            None,
        )
    except Exception:
        log.exception("falha ao enviar notificação")


def _status_from_props(props: dict) -> B.BatteryStatus:
    pct = int(props.get("Percent", -1))
    avail = bool(props.get("Available", False))
    stale = bool(props.get("Stale", True))
    last_upd = str(props.get("LastUpdate", "") or "") or None
    return B.BatteryStatus(
        percent=None if pct < 0 else pct,
        charging=bool(props.get("Charging", False)),
        stale=stale,
        source=str(props.get("Source", "unknown")),
        updated_at=last_upd,
        available=avail,
        protocol="dbus",
        error="mouse dormindo" if (not avail and stale) else None,
    )


def query_service_battery(refresh: bool = True, wait_s: float = 2.0) -> Optional[B.BatteryStatus]:
    """Consulta o serviço D-Bus se estiver ativo; retorna None se indisponível."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        has_owner = bus.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            GLib.Variant("(s)", (BUS_NAME,)),
            GLib.VariantType("(b)"),
            Gio.DBusCallFlags.NONE,
            500,
            None,
        ).unpack()[0]
        if not has_owner:
            return None
        if refresh:
            bus.call_sync(
                BUS_NAME,
                OBJ_PATH,
                IFACE_NAME,
                "Refresh",
                None,
                None,
                Gio.DBusCallFlags.NONE,
                int(wait_s * 1000),
                None,
            )
            time.sleep(0.25)
        res = bus.call_sync(
            BUS_NAME,
            OBJ_PATH,
            "org.freedesktop.DBus.Properties",
            "GetAll",
            GLib.Variant("(s)", (IFACE_NAME,)),
            GLib.VariantType("(a{sv})"),
            Gio.DBusCallFlags.NONE,
            1000,
            None,
        ).unpack()[0]
        return _status_from_props(res)
    except Exception:
        return None


def set_service_show_in_top_bar(show: bool) -> bool:
    """Atualiza ShowInTopBar no serviço D-Bus; retorna True se o serviço respondeu."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync(
            BUS_NAME,
            OBJ_PATH,
            IFACE_NAME,
            "SetShowInTopBar",
            GLib.Variant("(b)", (bool(show),)),
            None,
            Gio.DBusCallFlags.NONE,
            1000,
            None,
        )
        return True
    except Exception:
        return False


class BatteryService:
    def __init__(self, poll_seconds: int = POLL_INTERVAL_S):
        self.poll_seconds = poll_seconds
        self.node_info = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION_XML)
        self.iface_info = self.node_info.lookup_interface(IFACE_NAME)
        self.connection: Optional[Gio.DBusConnection] = None
        self.policy = B.LowBatteryPolicy(threshold=LOW_NOTIFY_THRESHOLD, rearm_margin=10)
        self.show_in_top_bar = bool(C.load_config().get("show_in_top_bar", True))
        self.status = B.load_cached_status() or B.BatteryStatus(
            percent=None,
            charging=False,
            stale=True,
            source="unknown",
            updated_at=None,
            available=False,
        )
        self._refreshing = False
        self._refresh_queued = False
        self._reg_id = 0
        self._owner_id = 0
        self._timer_id = 0

    def _last_update_unix(self) -> int:
        if not self.status.updated_at:
            return 0
        try:
            return int(time.mktime(time.strptime(self.status.updated_at, "%Y-%m-%dT%H:%M:%S")))
        except ValueError:
            return 0

    def _props_dict(self) -> dict[str, GLib.Variant]:
        pct = -1 if self.status.percent is None else int(self.status.percent)
        return {
            "Percent": GLib.Variant("i", pct),
            "Charging": GLib.Variant("b", bool(self.status.charging)),
            "Available": GLib.Variant("b", bool(self.status.available)),
            "Stale": GLib.Variant("b", bool(self.status.stale)),
            "Source": GLib.Variant("s", self.status.source or "unknown"),
            "LastUpdate": GLib.Variant("s", self.status.updated_at or ""),
            "LastUpdateUnix": GLib.Variant("t", self._last_update_unix()),
            "ShowInTopBar": GLib.Variant("b", bool(self.show_in_top_bar)),
        }

    def _emit_changed(self) -> None:
        if not self.connection:
            return
        pct = -1 if self.status.percent is None else int(self.status.percent)
        try:
            self.connection.emit_signal(
                None,
                OBJ_PATH,
                IFACE_NAME,
                "Changed",
                GLib.Variant(
                    "(ibbbsb)",
                    (
                        pct,
                        bool(self.status.charging),
                        bool(self.status.available),
                        bool(self.status.stale),
                        self.status.updated_at or "",
                        bool(self.show_in_top_bar),
                    ),
                ),
            )
            self.connection.emit_signal(
                None,
                OBJ_PATH,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                GLib.Variant(
                    "(sa{sv}as)",
                    (IFACE_NAME, self._props_dict(), []),
                ),
            )
        except Exception:
            log.exception("erro emitindo sinal D-Bus")

    def set_show_in_top_bar(self, show: bool) -> None:
        self.show_in_top_bar = bool(show)
        cfg = C.load_config()
        cfg["show_in_top_bar"] = self.show_in_top_bar
        try:
            C.save_config(cfg)
        except OSError:
            log.exception("não foi possível salvar config")
        log.info("ShowInTopBar -> %s", self.show_in_top_bar)
        self._emit_changed()

    def refresh_async(self, force: bool = False) -> None:
        if self._refreshing:
            if force:
                self._refresh_queued = True
            return
        self._refreshing = True

        def worker():
            try:
                st = B.read_battery_status()
            except Exception:
                log.exception("exceção inesperada ao ler bateria")
                st = self.status
            GLib.idle_add(self._on_refresh_done, st)

        threading.Thread(target=worker, daemon=True).start()

    def _on_refresh_done(self, st: B.BatteryStatus) -> bool:
        self._refreshing = False
        self.status = st
        log.info(
            "poll concluído: dev=%s src=%s proto=%s pct=%s chg=%s avail=%s stale=%s err=%s",
            st.device, st.source, st.protocol, st.percent, st.charging, st.available, st.stale, st.error,
        )
        self._emit_changed()
        if self.connection and self.policy.should_alert(st) and st.percent is not None:
            send_low_battery_notification(self.connection, st.percent)
        if self._refresh_queued:
            self._refresh_queued = False
            self.refresh_async(force=False)
        return False

    def _on_method_call(self, _conn, _sender, _path, _iface, method, params, invocation):
        if method == "Refresh":
            log.info("D-Bus Refresh() chamado")
            self.refresh_async(force=True)
            invocation.return_value(None)
        elif method == "SetShowInTopBar":
            (show,) = params.unpack()
            self.set_show_in_top_bar(bool(show))
            invocation.return_value(None)
        else:
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod",
                f"Método desconhecido: {method}",
            )

    def _on_get_property(self, _conn, _sender, _path, _iface, prop_name):
        return self._props_dict().get(prop_name)

    def _on_set_property(self, _conn, _sender, _path, _iface, prop_name, value):
        if prop_name == "ShowInTopBar":
            self.set_show_in_top_bar(bool(value.unpack()))
            return True
        return False

    def _on_bus_acquired(self, connection: Gio.DBusConnection, _name: str) -> None:
        self.connection = connection
        self._reg_id = connection.register_object(
            OBJ_PATH,
            self.iface_info,
            self._on_method_call,
            self._on_get_property,
            self._on_set_property,
        )
        log.info("serviço D-Bus registrado em %s %s", BUS_NAME, OBJ_PATH)
        self.refresh_async(force=True)
        self._timer_id = GLib.timeout_add_seconds(self.poll_seconds, self._on_timer)

    def _on_timer(self) -> bool:
        self.refresh_async()
        return True

    def run(self) -> int:
        loop = GLib.MainLoop()
        self._owner_id = Gio.bus_own_name(
            Gio.BusType.SESSION,
            BUS_NAME,
            Gio.BusNameOwnerFlags.REPLACE,
            self._on_bus_acquired,
            None,
            lambda _conn, _name: loop.quit(),
        )
        try:
            loop.run()
        except KeyboardInterrupt:
            pass
        finally:
            if self._timer_id:
                GLib.source_remove(self._timer_id)
            if self._reg_id and self.connection:
                self.connection.unregister_object(self._reg_id)
            if self._owner_id:
                Gio.bus_unown_name(self._owner_id)
        return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="m719ctl service")
    ap.add_argument("--debug", action="store_true", help="log detalhado em foreground")
    args = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s: %(message)s",
    )
    return BatteryService().run()


if __name__ == "__main__":
    sys.exit(main())
