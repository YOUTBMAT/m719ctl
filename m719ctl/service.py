# SPDX-License-Identifier: GPL-3.0-or-later
"""Serviço de usuário D-Bus (org.m719ctl.Battery) para polling da bateria."""
from __future__ import annotations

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
    except Exception as e:
        log.debug("falha ao enviar notificação: %s", e)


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
            updated_at="",
            available=False,
        )
        self._refreshing = False
        self._reg_id = 0
        self._owner_id = 0
        self._timer_id = 0

    def _props_dict(self) -> dict[str, GLib.Variant]:
        pct = -1 if self.status.percent is None else int(self.status.percent)
        return {
            "Percent": GLib.Variant("i", pct),
            "Charging": GLib.Variant("b", bool(self.status.charging)),
            "Available": GLib.Variant("b", bool(self.status.available)),
            "Stale": GLib.Variant("b", bool(self.status.stale)),
            "Source": GLib.Variant("s", self.status.source or "unknown"),
            "LastUpdate": GLib.Variant("s", self.status.updated_at or ""),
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
                    "(ibbbssb)",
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
        except Exception as e:
            log.debug("erro emitindo sinal D-Bus: %s", e)

    def set_show_in_top_bar(self, show: bool) -> None:
        self.show_in_top_bar = bool(show)
        cfg = C.load_config()
        cfg["show_in_top_bar"] = self.show_in_top_bar
        try:
            C.save_config(cfg)
        except OSError as e:
            log.warning("não foi possível salvar config: %s", e)
        self._emit_changed()

    def refresh_async(self) -> None:
        if self._refreshing:
            return
        self._refreshing = True

        def worker():
            try:
                st = B.read_battery_status()
            except Exception as e:
                log.warning("erro ao ler bateria: %s", e)
                st = self.status
            GLib.idle_add(self._on_refresh_done, st)

        threading.Thread(target=worker, daemon=True).start()

    def _on_refresh_done(self, st: B.BatteryStatus) -> bool:
        self._refreshing = False
        self.status = st
        self._emit_changed()
        if self.connection and self.policy.should_alert(st) and st.percent is not None:
            send_low_battery_notification(self.connection, st.percent)
        return False

    def _on_method_call(self, _conn, _sender, _path, _iface, method, params, invocation):
        if method == "Refresh":
            self.refresh_async()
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
        self.refresh_async()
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


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s: %(message)s",
    )
    return BatteryService().run()


if __name__ == "__main__":
    sys.exit(main())
