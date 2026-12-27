import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

const BUS_NAME = 'org.m719ctl.Battery';
const OBJ_PATH = '/org/m719ctl/Battery';
const IFACE_XML = `
<node>
  <interface name="org.m719ctl.Battery">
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
</node>`;

const BatteryProxy = Gio.DBusProxy.makeProxyWrapper(IFACE_XML);

function formatAgeAndTime(isoStr) {
    if (!isoStr)
        return 'último valor conhecido';
    const dt = GLib.DateTime.new_from_iso8601(isoStr, GLib.TimeZone.new_local());
    if (!dt)
        return 'último valor conhecido';
    const now = GLib.DateTime.new_now_local();
    const mins = Math.max(0, Math.floor(now.difference(dt) / 60000000));
    const hhmm = dt.format('%H:%M');
    if (mins < 1)
        return `agora (${hhmm})`;
    if (mins < 60)
        return `há ${mins} min (${hhmm})`;
    return `há ${Math.floor(mins / 60)} h (${hhmm})`;
}

export default class M719BatteryExtension extends Extension {
    enable() {
        this._indicator = new PanelMenu.Button(0.0, this.metadata.name, false);
        this._box = new St.BoxLayout({style_class: 'panel-status-menu-box'});
        this._icon = new St.Icon({
            icon_name: 'battery-missing-symbolic',
            style_class: 'system-status-icon',
        });
        this._label = new St.Label({
            text: '',
            y_align: Clutter.ActorAlign.CENTER,
            style_class: 'm719-battery-label',
        });
        this._box.add_child(this._icon);
        this._box.add_child(this._label);
        this._indicator.add_child(this._box);

        this._statusItem = new PopupMenu.PopupMenuItem('Aguardando serviço…', {reactive: false});
        this._indicator.menu.addMenuItem(this._statusItem);
        this._indicator.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        this._refreshItem = new PopupMenu.PopupMenuItem('Atualizar agora');
        this._refreshConnId = this._refreshItem.connect('activate', () => {
            if (this._proxy) {
                this._statusItem.label.text = 'Atualizando…';
                this._proxy.RefreshRemote(() => {});
            }
        });
        this._indicator.menu.addMenuItem(this._refreshItem);

        this._openItem = new PopupMenu.PopupMenuItem('Abrir m719ctl');
        this._openConnId = this._openItem.connect('activate', () => {
            const bin = GLib.build_filenamev([GLib.get_home_dir(), '.local', 'bin', 'm719ctl']);
            try {
                Gio.Subprocess.new([bin, 'gui'], Gio.SubprocessFlags.NONE);
            } catch (e) {
                logError(e, 'm719ctl: falha ao abrir GUI');
            }
        });
        this._indicator.menu.addMenuItem(this._openItem);

        Main.panel.addToStatusArea(this.uuid, this._indicator, 0, 'right');
        this._setIndicatorVisible(false);

        this._proxy = new BatteryProxy(
            Gio.DBus.session,
            BUS_NAME,
            OBJ_PATH,
            (proxy, error) => {
                if (error) {
                    logError(error, 'm719ctl: erro ao conectar no D-Bus');
                    return;
                }
                this._syncFromProxy();
            }
        );

        this._changedId = this._proxy.connectSignal('Changed', (_proxy, _sender, params) => {
            const [pct, charging, available, stale, lastUpdate, showInTopBar] = params;
            this._applyState(pct, charging, available, stale, lastUpdate, showInTopBar);
        });
        this._propsId = this._proxy.connect('g-properties-changed', () => this._syncFromProxy());
        this._ownerId = this._proxy.connect('notify::g-name-owner', () => this._syncFromProxy());

        // Atualiza texto relativo ("há X min") a cada 30 s mesmo sem sinal D-Bus
        this._ageTimerId = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 30, () => {
            this._syncFromProxy();
            return GLib.SOURCE_CONTINUE;
        });
    }

    _setIndicatorVisible(visible) {
        if (!this._indicator)
            return;
        this._indicator.visible = visible;
        if (this._indicator.container)
            this._indicator.container.visible = visible;
    }

    _syncFromProxy() {
        if (!this._indicator || !this._proxy)
            return;
        if (!this._proxy.g_name_owner) {
            this._setIndicatorVisible(false);
            return;
        }
        this._applyState(
            Number(this._proxy.Percent),
            Boolean(this._proxy.Charging),
            Boolean(this._proxy.Available),
            Boolean(this._proxy.Stale),
            String(this._proxy.LastUpdate || ''),
            Boolean(this._proxy.ShowInTopBar),
        );
    }

    _applyState(pct, charging, available, stale, lastUpdate, showInTopBar) {
        if (!this._indicator)
            return;
        if (!showInTopBar) {
            this._setIndicatorVisible(false);
            return;
        }

        this._setIndicatorVisible(true);
        this._box.remove_style_class_name('m719-battery-low');
        this._box.remove_style_class_name('m719-battery-stale');

        if (pct < 0) {
            this._icon.icon_name = charging ? 'battery-good-charging-symbolic' : 'battery-missing-symbolic';
            this._label.text = charging ? '…' : '--';
            this._box.add_style_class_name('m719-battery-stale');
            this._statusItem.label.text = charging ? 'Carregando' : 'Mouse indisponível';
            return;
        }

        const level = Math.max(0, Math.min(100, Math.floor(pct / 10) * 10));
        this._icon.icon_name = charging
            ? `battery-level-${level}-charging-symbolic`
            : `battery-level-${level}-symbolic`;
        this._label.text = `${pct}%`;

        const ageText = formatAgeAndTime(lastUpdate);
        if (stale || !available) {
            this._box.add_style_class_name('m719-battery-stale');
            this._statusItem.label.text = `Dormindo · ${ageText}`;
        } else if (charging) {
            this._statusItem.label.text = `Carregando · ${ageText}`;
        } else {
            this._statusItem.label.text = `Última leitura: ${ageText}`;
        }

        if (!charging && pct <= 20)
            this._box.add_style_class_name('m719-battery-low');
    }

    disable() {
        if (this._ageTimerId) {
            GLib.source_remove(this._ageTimerId);
            this._ageTimerId = 0;
        }
        if (this._proxy) {
            if (this._changedId)
                this._proxy.disconnectSignal(this._changedId);
            if (this._propsId)
                this._proxy.disconnect(this._propsId);
            if (this._ownerId)
                this._proxy.disconnect(this._ownerId);
            this._proxy = null;
        }
        this._changedId = 0;
        this._propsId = 0;
        this._ownerId = 0;

        if (this._refreshItem && this._refreshConnId)
            this._refreshItem.disconnect(this._refreshConnId);
        if (this._openItem && this._openConnId)
            this._openItem.disconnect(this._openConnId);
        this._refreshConnId = 0;
        this._openConnId = 0;

        if (this._indicator) {
            this._indicator.destroy();
            this._indicator = null;
        }
        this._box = null;
        this._icon = null;
        this._label = null;
        this._statusItem = null;
        this._refreshItem = null;
        this._openItem = null;
    }
}
