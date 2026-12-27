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
const IFACE_NAME = 'org.m719ctl.Battery';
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
    <property type="t" name="LastUpdateUnix" access="read"/>
    <property type="b" name="ShowInTopBar" access="readwrite"/>
  </interface>
</node>`;

const BatteryProxy = Gio.DBusProxy.makeProxyWrapper(IFACE_XML);

function unwrapVariantMap(dict) {
    const out = {};
    for (const [k, v] of Object.entries(dict || {}))
        out[k] = v instanceof GLib.Variant ? v.recursiveUnpack() : v;
    return out;
}

function parsePercent(val) {
    if (val === null || val === undefined || val === '')
        return -1;
    const n = Number(val);
    return Number.isFinite(n) ? Math.trunc(n) : -1;
}

function readConfigShowInTopBar() {
    try {
        const cfgPath = GLib.build_filenamev([
            GLib.get_user_config_dir(), 'm719ctl', 'config.json',
        ]);
        const file = Gio.File.new_for_path(cfgPath);
        const [ok, bytes] = file.load_contents(null);
        if (ok) {
            const data = JSON.parse(new TextDecoder().decode(bytes));
            if ('show_in_top_bar' in data)
                return Boolean(data.show_in_top_bar);
        }
    } catch (_e) {
        // default true
    }
    return true;
}

function formatAgeFromUnix(unixSec, isoStr) {
    let dt = null;
    if (unixSec > 0) {
        dt = GLib.DateTime.new_from_unix_local(unixSec);
    } else if (isoStr) {
        dt = GLib.DateTime.new_from_iso8601(isoStr, GLib.TimeZone.new_local());
    }
    if (!dt)
        return {text: 'desconhecido', parsed: false};
    const now = GLib.DateTime.new_now_local();
    const mins = Math.max(0, Math.floor(now.difference(dt) / 60000000));
    const hhmm = dt.format('%H:%M');
    if (mins < 1)
        return {text: `agora (${hhmm})`, parsed: true};
    if (mins < 60)
        return {text: `há ${mins} min (${hhmm})`, parsed: true};
    return {text: `há ${Math.floor(mins / 60)} h (${hhmm})`, parsed: true};
}

export default class M719BatteryExtension extends Extension {
    _readBuildTag() {
        try {
            const file = this.dir.get_child('build.json');
            const [ok, bytes] = file.load_contents(null);
            if (ok) {
                const data = JSON.parse(new TextDecoder().decode(bytes));
                if (data.commit)
                    return `build ${data.commit}`;
            }
        } catch (_e) {
            // fallback abaixo
        }
        return 'build dev';
    }

    enable() {
        this._buildTag = this._readBuildTag();
        console.log(`[m719ctl-battery] enable() ${this._buildTag}`);

        this._mouseIcon = Gio.ThemedIcon.new('input-mouse-symbolic');
        const chargingSvgPath = GLib.build_filenamev([
            this.path, 'icons', 'm719ctl-mouse-charging-symbolic.svg',
        ]);
        const chargingFile = Gio.File.new_for_path(chargingSvgPath);
        this._chargingIcon = chargingFile.query_exists(null)
            ? Gio.FileIcon.new(chargingFile)
            : this._mouseIcon;

        this._indicator = new PanelMenu.Button(0.0, this.metadata.name, false);
        this._box = new St.BoxLayout({style_class: 'panel-status-menu-box'});
        this._icon = new St.Icon({
            gicon: this._mouseIcon,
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

        this._buildItem = new PopupMenu.PopupMenuItem(this._buildTag, {reactive: false});
        this._indicator.menu.addMenuItem(this._buildItem);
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

        this._restartItem = new PopupMenu.PopupMenuItem('Reiniciar serviço');
        this._restartConnId = this._restartItem.connect('activate', () => {
            this._statusItem.label.text = 'Reiniciando serviço…';
            try {
                Gio.Subprocess.new(
                    ['systemctl', '--user', 'restart', 'm719ctl-battery.service'],
                    Gio.SubprocessFlags.NONE
                );
            } catch (e) {
                console.log(`[m719ctl-battery] erro ao reiniciar serviço: ${e}`);
            }
        });
        this._restartItem.visible = false;
        this._indicator.menu.addMenuItem(this._restartItem);

        this._openItem = new PopupMenu.PopupMenuItem('Abrir m719ctl');
        this._openConnId = this._openItem.connect('activate', () => {
            const bin = GLib.build_filenamev([GLib.get_home_dir(), '.local', 'bin', 'm719ctl']);
            try {
                Gio.Subprocess.new([bin, 'gui'], Gio.SubprocessFlags.NONE);
            } catch (e) {
                console.log(`[m719ctl-battery] erro ao abrir GUI: ${e}`);
            }
        });
        this._indicator.menu.addMenuItem(this._openItem);

        Main.panel.addToStatusArea(this.uuid, this._indicator, 0, 'right');

        this._serviceOnline = false;
        this._state = {
            percent: -1,
            charging: false,
            available: false,
            stale: true,
            lastUpdate: '',
            lastUpdateUnix: 0,
            showInTopBar: readConfigShowInTopBar(),
        };
        this._render();

        this._watchId = Gio.bus_watch_name(
            Gio.BusType.SESSION,
            BUS_NAME,
            Gio.BusNameWatcherFlags.NONE,
            (_conn, _name, owner) => {
                console.log(`[m719ctl-battery] name-owner appeared: ${owner}`);
                this._serviceOnline = true;
                this._destroyProxy();
                this._createProxy();
            },
            (_conn, _name) => {
                console.log('[m719ctl-battery] name-owner vanished');
                this._serviceOnline = false;
                this._destroyProxy();
                this._render();
            }
        );

        this._ageTimerId = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 30, () => {
            if (this._proxy && this._proxy.g_name_owner)
                this._render();
            return GLib.SOURCE_CONTINUE;
        });
    }

    _destroyProxy() {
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
    }

    _createProxy() {
        console.log('[m719ctl-battery] criando proxy D-Bus');
        this._proxy = new BatteryProxy(
            Gio.DBus.session,
            BUS_NAME,
            OBJ_PATH,
            (proxy, error) => {
                if (error) {
                    console.log(`[m719ctl-battery] erro proxy: ${error}`);
                    return;
                }
                console.log('[m719ctl-battery] proxy pronto, lendo GetAll');
                this._fetchAllProps();
            }
        );

        this._changedId = this._proxy.connectSignal('Changed', (_proxy, _sender, params) => {
            const [pct, charging, available, stale, lastUpdate, showInTopBar] = params;
            console.log(`[m719ctl-battery] Changed: pct=${pct} chg=${charging} avail=${available} stale=${stale} show=${showInTopBar}`);
            this._state.percent = Number(pct);
            this._state.charging = Boolean(charging);
            this._state.available = Boolean(available);
            this._state.stale = Boolean(stale);
            this._state.lastUpdate = String(lastUpdate || '');
            this._state.showInTopBar = Boolean(showInTopBar);
            this._fetchAllProps();
        });

        this._propsId = this._proxy.connect('g-properties-changed', (_proxy, changed, invalidated) => {
            const unpacked = unwrapVariantMap(changed ? changed.deepUnpack() : {});
            console.log(`[m719ctl-battery] PropertiesChanged: ${JSON.stringify(unpacked)} invalidated=${JSON.stringify(invalidated)}`);
            if ('Percent' in unpacked)
                this._state.percent = parsePercent(unpacked.Percent);
            if ('Charging' in unpacked)
                this._state.charging = Boolean(unpacked.Charging);
            if ('Available' in unpacked)
                this._state.available = Boolean(unpacked.Available);
            if ('Stale' in unpacked)
                this._state.stale = Boolean(unpacked.Stale);
            if ('LastUpdate' in unpacked)
                this._state.lastUpdate = String(unpacked.LastUpdate || '');
            if ('LastUpdateUnix' in unpacked)
                this._state.lastUpdateUnix = Number(unpacked.LastUpdateUnix || 0) || 0;
            if ('ShowInTopBar' in unpacked)
                this._state.showInTopBar = Boolean(unpacked.ShowInTopBar);
            this._render();
        });

        this._ownerId = this._proxy.connect('notify::g-name-owner', () => {
            const owner = this._proxy?.g_name_owner;
            console.log(`[m719ctl-battery] notify::g-name-owner -> ${owner}`);
            this._serviceOnline = Boolean(owner);
            if (owner)
                this._fetchAllProps();
            else
                this._render();
        });
    }

    _fetchAllProps() {
        if (!this._proxy)
            return;
        Gio.DBus.session.call(
            BUS_NAME,
            OBJ_PATH,
            'org.freedesktop.DBus.Properties',
            'GetAll',
            new GLib.Variant('(s)', [IFACE_NAME]),
            new GLib.VariantType('(a{sv})'),
            Gio.DBusCallFlags.NONE,
            1000,
            null,
            (conn, res) => {
                try {
                    const out = conn.call_finish(res);
                    const [rawProps] = out.recursiveUnpack();
                    const props = unwrapVariantMap(rawProps);
                    this._serviceOnline = true;
                    this._state = {
                        percent: parsePercent(props.Percent),
                        charging: Boolean(props.Charging),
                        available: Boolean(props.Available),
                        stale: Boolean(props.Stale),
                        lastUpdate: String(props.LastUpdate || ''),
                        lastUpdateUnix: Number(props.LastUpdateUnix || 0) || 0,
                        showInTopBar: 'ShowInTopBar' in props ? Boolean(props.ShowInTopBar) : true,
                    };
                    this._render();
                } catch (e) {
                    console.log(`[m719ctl-battery] erro GetAll: ${e}`);
                }
            }
        );
    }

    _setIndicatorVisible(visible) {
        if (!this._indicator)
            return;
        this._indicator.visible = visible;
        if (this._indicator.container)
            this._indicator.container.visible = visible;
    }

    _setStaleVisual(isStale, reason) {
        const widgets = [this._box, this._icon, this._label];
        for (const w of widgets) {
            if (!w)
                continue;
            if (isStale)
                w.add_style_class_name('m719-battery-stale');
            else
                w.remove_style_class_name('m719-battery-stale');
        }
        if (this._box)
            this._box.opacity = isStale ? 140 : 255;
        console.log(`[m719ctl-battery] visual: stale=${isStale} opacity=${isStale ? 140 : 255} reason="${reason}"`);
    }

    _render() {
        if (!this._indicator)
            return;
        const {percent: pct, charging, available, stale, lastUpdate, lastUpdateUnix, showInTopBar} = this._state;
        const age = formatAgeFromUnix(lastUpdateUnix, lastUpdate);
        const isSleeping = stale || !available;

        console.log(
            `[m719ctl-battery] render: Avail=${available} Stale=${stale} Pct=${pct} ` +
            `LastUpdate="${lastUpdate}" Unix=${lastUpdateUnix} Show=${showInTopBar} -> age="${age.text}" sleeping=${isSleeping}`
        );

        if (!showInTopBar) {
            this._setIndicatorVisible(false);
            return;
        }

        this._setIndicatorVisible(true);
        this._icon.remove_style_class_name('m719-battery-low');
        this._label.remove_style_class_name('m719-battery-low');

        if (!this._serviceOnline) {
            this._icon.gicon = this._mouseIcon;
            this._label.text = '--%';
            this._setStaleVisual(true, 'service-offline');
            this._statusItem.label.text = 'Serviço parado';
            this._restartItem.visible = true;
            this._refreshItem.visible = false;
            return;
        }

        this._restartItem.visible = false;
        this._refreshItem.visible = true;

        if (!Number.isFinite(pct) || pct < 0) {
            this._icon.gicon = this._mouseIcon;
            this._label.text = '--%';
            this._setStaleVisual(true, 'no-reading');
            this._statusItem.label.text = 'Aguardando leitura';
            return;
        }

        this._icon.gicon = charging ? this._chargingIcon : this._mouseIcon;
        this._label.text = `${pct}%`;

        if (isSleeping) {
            const reason = !available && stale ? 'offline+stale' : (!available ? 'not-available' : 'stale');
            this._setStaleVisual(true, reason);
            this._statusItem.label.text = age.parsed
                ? `Dormindo · ${age.text}`
                : 'Dormindo · último valor conhecido';
        } else {
            this._setStaleVisual(false, charging ? 'charging-fresh' : 'awake-fresh');
            if (charging)
                this._statusItem.label.text = `Carregando · ${age.text}`;
            else
                this._statusItem.label.text = `Última leitura: ${age.text}`;
        }

        if (!charging && pct <= 20) {
            this._icon.add_style_class_name('m719-battery-low');
            this._label.add_style_class_name('m719-battery-low');
        }
    }

    disable() {
        console.log('[m719ctl-battery] disable()');
        if (this._watchId) {
            Gio.bus_unwatch_name(this._watchId);
            this._watchId = 0;
        }
        if (this._ageTimerId) {
            GLib.source_remove(this._ageTimerId);
            this._ageTimerId = 0;
        }
        this._destroyProxy();

        if (this._refreshItem && this._refreshConnId)
            this._refreshItem.disconnect(this._refreshConnId);
        if (this._restartItem && this._restartConnId)
            this._restartItem.disconnect(this._restartConnId);
        if (this._openItem && this._openConnId)
            this._openItem.disconnect(this._openConnId);
        this._refreshConnId = 0;
        this._restartConnId = 0;
        this._openConnId = 0;

        if (this._indicator) {
            this._indicator.destroy();
            this._indicator = null;
        }
        this._box = null;
        this._icon = null;
        this._label = null;
        this._mouseIcon = null;
        this._chargingIcon = null;
        this._buildItem = null;
        this._statusItem = null;
        this._refreshItem = null;
        this._restartItem = null;
        this._openItem = null;
    }
}
