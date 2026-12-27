# SPDX-License-Identifier: GPL-3.0-or-later
"""Interface gráfica (GTK3 / PyGObject, já presente no Linux Mint)."""
import logging
from pathlib import Path
import threading

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from . import battery as B  # noqa: E402
from . import config as C  # noqa: E402
from . import protocol as P  # noqa: E402
from . import service as S  # noqa: E402
from .device import Mouse, NoDevice  # noqa: E402
from .transport import HidrawLock, discover_candidates, probe_node_open  # noqa: E402

try:
    gi.require_version("GUdev", "1.0")
    from gi.repository import GUdev  # noqa: E402
except (ImportError, ValueError):
    GUdev = None

log = logging.getLogger("m719ctl.gui")

_MOUSE_CHARGING_SVG = (
    Path(__file__).resolve().parent.parent
    / "packaging"
    / "gnome-extension"
    / "m719ctl-battery@youtbmat.github.io"
    / "icons"
    / "m719ctl-mouse-charging-symbolic.svg"
)

EFFECT_ITEMS = [("steady", "Cor fixa"), ("breathing", "Respiração"),
                ("streaming", "Streaming (arco-íris)"), ("off", "Desligado")]
DPI_EFFECT_ITEMS = [(0, "Desligado"), (1, "Modo 1"), (2, "Modo 2")]
POLLING_ITEMS = [125, 250, 500, 1000]
FIRE_INDEX = [k for k, _, _ in P.ACTION_CHOICES].index("fire")


def _to_rgba(rgb):
    return Gdk.RGBA(rgb[0] / 255, rgb[1] / 255, rgb[2] / 255, 1.0)


def _from_rgba(rgba):
    return tuple(int(round(c * 255)) for c in (rgba.red, rgba.green, rgba.blue))


def _snap_dpi(value, previous):
    """Ajusta ao passo válido: 100 até 5000, 200 acima (respeitando o sentido do clique)."""
    v = int(round(value))
    if v > 5000:
        v = ((v + 199) // 200) * 200 if v > previous else (v // 200) * 200
    else:
        v = int(round(v / 100.0)) * 100
    return max(P.DPI_MIN, min(P.DPI_MAX, v))


def _pad(widget, top=0, bottom=0):
    widget.set_margin_top(top)
    widget.set_margin_bottom(bottom)
    return widget


def _sync_gtk_theme(iface_settings, _key=None):
    gtk_settings = Gtk.Settings.get_default()
    if gtk_settings is None:
        return
    try:
        scheme = iface_settings.get_string("color-scheme")
    except Exception:
        return
    prefer_dark = scheme == "prefer-dark"
    gtk_settings.set_property("gtk-application-prefer-dark-theme", prefer_dark)
    log.info("tema do sistema: color-scheme=%s -> prefer-dark=%s", scheme, prefer_dark)


def _bind_system_theme(owner):
    try:
        schema_src = Gio.SettingsSchemaSource.get_default()
        schema = schema_src.lookup("org.gnome.desktop.interface", True) if schema_src else None
        if schema is None or not schema.has_key("color-scheme"):
            return None
        iface = Gio.Settings.new("org.gnome.desktop.interface")
        _sync_gtk_theme(iface)
        hid = iface.connect("changed::color-scheme", _sync_gtk_theme)
        owner._theme_settings = iface
        owner._theme_handler_id = hid
        return iface
    except Exception as e:
        log.debug("não foi possível vincular tema do sistema: %s", e)
        return None


class MainWindow(Gtk.Window):
    def __init__(self, opener=None, device=None):
        super().__init__(title="Redragon M719 RGB PRO")
        self._theme_settings = None
        self._theme_handler_id = 0
        _bind_system_theme(self)
        self._device = device
        self._preferred_conn = C.load_config().get("preferred_connection", "usb-c")
        self.opener = opener or (lambda: Mouse.open(
            self._device, log=log.info, preferred_type=self._preferred_conn
        ))
        self.mouse = None
        self._mouse_conn_type = None
        self.busy = False
        self._backed_up = False
        self._loading = False
        self._conn_updating = False
        self._hotplug_timer = 0
        self._udev_client = None
        self._last_cand_sig = None
        self.loaded = None
        self.set_default_size(620, 560)

        header = Gtk.HeaderBar(show_close_button=True, title="Redragon M719 RGB PRO",
                               subtitle="Configuração")
        refresh = Gtk.Button.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.BUTTON)
        refresh.set_tooltip_text("Reler a configuração do mouse")
        refresh.connect("clicked", lambda *_: self.reload())
        header.pack_start(refresh)

        self.conn_box = Gtk.Box(spacing=6)
        self.conn_box.set_no_show_all(True)
        conn_lbl = Gtk.Label(label="Conexão:")
        self.conn_combo = Gtk.ComboBoxText()
        self.conn_combo.append("usb-c", "Cabo USB-C")
        self.conn_combo.append("dongle", "Dongle 2.4G")
        self.conn_combo.connect("changed", self._on_conn_changed)
        self.conn_box.pack_start(conn_lbl, False, False, 0)
        self.conn_box.pack_start(self.conn_combo, False, False, 0)
        self.conn_box.show_all()
        self.conn_box.hide()
        header.pack_end(self.conn_box)
        self.set_titlebar(header)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(root)

        self.infobar = Gtk.InfoBar(message_type=Gtk.MessageType.ERROR, show_close_button=True)
        self.infobar.set_no_show_all(True)
        self.info_label = Gtk.Label(xalign=0, wrap=True)
        self.infobar.get_content_area().add(self.info_label)
        self.infobar.add_button("Tentar de novo", 1)
        self.infobar.connect("response", self._on_infobar)
        root.pack_start(self.infobar, False, False, 0)

        self.notebook = Gtk.Notebook()
        root.pack_start(self.notebook, True, True, 0)
        self.notebook.append_page(self._build_buttons(), Gtk.Label(label="Botões"))
        self.notebook.append_page(self._build_dpi(), Gtk.Label(label="DPI"))
        self.notebook.append_page(self._build_lighting(), Gtk.Label(label="Iluminação"))
        self.notebook.append_page(self._build_advanced(), Gtk.Label(label="Avançado"))

        bar = Gtk.Box(spacing=8, margin=8)
        self.spinner = Gtk.Spinner()
        self.status = Gtk.Label(label="Conectado: nenhum mouse", xalign=0, ellipsize=3)
        
        bat_box = Gtk.Box(spacing=4)
        self.battery_icon = Gtk.Image.new_from_icon_name("input-mouse-symbolic", Gtk.IconSize.MENU)
        self.battery_label = Gtk.Label(label="", xalign=1)
        self.battery_label.get_style_context().add_class("dim-label")
        bat_refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.MENU)
        bat_refresh_btn.set_tooltip_text("Atualizar nível da bateria")
        bat_refresh_btn.connect("clicked", lambda *_: self.reload_battery())
        bat_box.pack_start(self.battery_icon, False, False, 0)
        bat_box.pack_start(self.battery_label, False, False, 0)
        bat_box.pack_start(bat_refresh_btn, False, False, 0)

        bar.pack_start(self.spinner, False, False, 0)
        bar.pack_start(self.status, True, True, 0)
        bar.pack_start(bat_box, False, False, 0)
        root.pack_start(bar, False, False, 0)

        self._setup_hotplug()
        self._sync_connection_selector()

    # ---- construção das abas --------------------------------------------------------
    def _page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=16)
        return box

    def _apply_button(self, callback, text="Aplicar"):
        b = Gtk.Button(label=text, halign=Gtk.Align.END)
        b.get_style_context().add_class("suggested-action")
        b.connect("clicked", lambda *_: callback())
        return b

    def _build_buttons(self):
        page = self._page()
        page.pack_start(Gtk.Label(label="Escolha a ação de cada botão físico.", xalign=0), False, False, 0)
        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        self.btn_combo, self.btn_speed, self.btn_clicks, self.btn_fire = {}, {}, {}, {}
        self.btn_keep, self.btn_extra = {}, {}
        for row, (idx, name) in enumerate(P.PHYSICAL_BUTTONS):
            grid.attach(Gtk.Label(label=name, xalign=0), 0, row, 1, 1)
            combo = Gtk.ComboBoxText(hexpand=True)
            for _, label, _ in P.ACTION_CHOICES:
                combo.append_text(label)
            speed = Gtk.SpinButton.new_with_range(3, 255, 1)
            clicks = Gtk.SpinButton.new_with_range(0, 3, 1)
            speed.set_width_chars(3)
            clicks.set_width_chars(1)
            fire = Gtk.Box(spacing=6)
            fire.set_no_show_all(True)
            for text, w in (("vel.", speed), ("cliques", clicks)):
                fire.pack_start(Gtk.Label(label=text), False, False, 0)
                fire.pack_start(w, False, False, 0)
            for child in fire.get_children():      # no_show_all não recursa: mostrar os filhos
                child.show()
            combo.connect("changed", self._on_action_changed, idx)
            grid.attach(combo, 1, row, 1, 1)
            grid.attach(fire, 2, row, 1, 1)
            self.btn_combo[idx], self.btn_speed[idx] = combo, speed
            self.btn_clicks[idx], self.btn_fire[idx] = clicks, fire
            self.btn_keep[idx], self.btn_extra[idx] = None, False
        page.pack_start(grid, False, False, 0)
        note = Gtk.Label(xalign=0, wrap=True, label=(
            "Os demais registros da tabela (incluindo a troca de perfil) são preservados. "
            "Pelo menos um botão precisa continuar como clique esquerdo."))
        note.get_style_context().add_class("dim-label")
        page.pack_start(note, False, False, 0)
        page.pack_end(self._apply_button(self.apply_buttons), False, False, 0)
        return page

    def _build_dpi(self):
        page = self._page()
        page.pack_start(Gtk.Label(xalign=0, label="Os 5 estágios de DPI e a cor do LED de cada um."),
                        False, False, 0)
        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        self.dpi_spin, self.dpi_color, self._dpi_prev = [], [], []
        for i in range(P.DPI_STAGES):
            grid.attach(Gtk.Label(label=f"Estágio {i + 1}", xalign=0), 0, i, 1, 1)
            spin = Gtk.SpinButton.new_with_range(P.DPI_MIN, P.DPI_MAX, 100)
            spin.set_increments(100, 1000)
            spin.set_value(800)
            self._dpi_prev.append(800)
            spin.connect("value-changed", self._on_dpi_changed, i)
            color = Gtk.ColorButton()
            grid.attach(spin, 1, i, 1, 1)
            grid.attach(color, 2, i, 1, 1)
            self.dpi_spin.append(spin)
            self.dpi_color.append(color)
        page.pack_start(grid, False, False, 0)
        note = Gtk.Label(xalign=0, wrap=True, label=(
            "Valores aceitos pelo sensor: 200–5000 (passo 100) e 5200–10000 (passo 200)."))
        note.get_style_context().add_class("dim-label")
        page.pack_start(note, False, False, 0)
        page.pack_end(self._apply_button(self.apply_dpi), False, False, 0)
        return page

    def _build_lighting(self):
        page = self._page()
        grid = Gtk.Grid(column_spacing=12, row_spacing=10)
        self.led_effect = Gtk.ComboBoxText(hexpand=True)
        for _, label in EFFECT_ITEMS:
            self.led_effect.append_text(label)
        self.led_color = Gtk.ColorButton(halign=Gtk.Align.START)
        self.led_speed = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 10, 1)
        self.led_bright = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 10, 1)
        for sc in (self.led_speed, self.led_bright):
            sc.set_digits(0)
            sc.set_hexpand(True)
        self.dpi_effect = Gtk.ComboBoxText()
        for _, label in DPI_EFFECT_ITEMS:
            self.dpi_effect.append_text(label)
        rows = [("Efeito do LED", self.led_effect), ("Cor", self.led_color),
                ("Velocidade", self.led_speed), ("Brilho", self.led_bright),
                ("Indicador de DPI", self.dpi_effect)]
        for r, (text, w) in enumerate(rows):
            grid.attach(Gtk.Label(label=text, xalign=0), 0, r, 1, 1)
            grid.attach(w, 1, r, 1, 1)
        page.pack_start(grid, False, False, 0)
        note = Gtk.Label(xalign=0, wrap=True, label=(
            "O efeito Neon do app oficial ainda não é suportado (código não confirmado)."))
        note.get_style_context().add_class("dim-label")
        page.pack_start(note, False, False, 0)
        page.pack_end(self._apply_button(self.apply_lighting), False, False, 0)
        return page

    def _build_advanced(self):
        page = self._page()
        grid = Gtk.Grid(column_spacing=12, row_spacing=10)
        grid.attach(Gtk.Label(label="Polling rate USB", xalign=0), 0, 0, 1, 1)
        self.polling = Gtk.ComboBoxText(hexpand=True)
        for hz in POLLING_ITEMS:
            self.polling.append_text(f"{hz} Hz")
        grid.attach(self.polling, 1, 0, 1, 1)
        page.pack_start(grid, False, False, 0)
        self.show_top_bar = Gtk.CheckButton(
            label="Mostrar bateria na barra superior do sistema"
        )
        self.show_top_bar.set_active(bool(C.load_config().get("show_in_top_bar", True)))
        self.show_top_bar.connect("toggled", self._on_top_bar_toggled)
        page.pack_start(_pad(self.show_top_bar, 10), False, False, 0)
        backup = Gtk.Button(label="Salvar backup agora", halign=Gtk.Align.START)
        backup.connect("clicked", lambda *_: self.save_backup())
        page.pack_start(_pad(backup, 12), False, False, 0)
        self.backup_label = Gtk.Label(xalign=0, wrap=True, selectable=True)
        self.backup_label.get_style_context().add_class("dim-label")
        page.pack_start(self.backup_label, False, False, 0)
        page.pack_end(self._apply_button(self.apply_advanced), False, False, 0)
        return page

    # ---- eventos de widgets -------------------------------------------------------------
    def _on_action_changed(self, combo, idx):
        self.btn_fire[idx].set_visible(combo.get_active() == FIRE_INDEX)

    def _on_dpi_changed(self, spin, i):
        if self._loading:
            return
        snapped = _snap_dpi(spin.get_value(), self._dpi_prev[i])
        if snapped != int(spin.get_value()):
            self._loading = True
            spin.set_value(snapped)
            self._loading = False
        self._dpi_prev[i] = snapped

    def _on_top_bar_toggled(self, btn):
        show = bool(btn.get_active())
        cfg = C.load_config()
        cfg["show_in_top_bar"] = show
        try:
            C.save_config(cfg)
        except OSError:
            log.exception("erro ao salvar show_in_top_bar no config")
        ok = S.set_service_show_in_top_bar(show)
        log.info("ShowInTopBar toggled -> %s (dbus_ok=%s)", show, ok)
        if not ok:
            self.info_label.set_text(
                "Preferência salva em config.json, mas o serviço m719ctl-battery não está no D-Bus.\n"
                "Reinicie o serviço com: systemctl --user restart m719ctl-battery.service"
            )
            self.infobar.set_message_type(Gtk.MessageType.WARNING)
            self.infobar.show()
            self.status.set_text("Preferência salva (serviço ausente no D-Bus)")
        else:
            if self.infobar.get_message_type() == Gtk.MessageType.WARNING:
                self.infobar.hide()
            self.status.set_text("Barra superior atualizada")

    def _on_infobar(self, bar, response):
        bar.hide()
        if response == 1:
            self.reload()

    # ---- execução assíncrona --------------------------------------------------------------
    def _set_busy(self, busy, message=None):
        self.busy = busy
        self.notebook.set_sensitive(not busy)
        if busy:
            self.spinner.start()
        else:
            self.spinner.stop()
        if message:
            self.status.set_text(message)

    def _run(self, work, done, message):
        if self.busy:
            return
        self._set_busy(True, message)
        self.infobar.hide()

        def target():
            try:
                result, err = work(), None
            except Exception as e:                     # mostrado na barra de erro
                result, err = None, e
            GLib.idle_add(self._finish, done, result, err)

        threading.Thread(target=target, daemon=True).start()

    def _finish(self, done, result, err):
        self._set_busy(False)
        if err is not None:
            if isinstance(err, (OSError, NoDevice)):
                self.close_mouse()
                self.status.set_text("Conectado: nenhum mouse")
            self._error(err)
        else:
            self.infobar.hide()
            done(result)
        return False

    def _error(self, err):
        hint = ""
        if isinstance(err, NoDevice):
            hint = "\nConfira o cabo/dongle, se a regra udev está instalada e reconecte o mouse."
        self.info_label.set_text(f"{err}{hint}")
        self.infobar.show()
        self.info_label.show()
        self.status.set_text("Erro")

    def _conn_status_prefix(self):
        if self._mouse_conn_type == "usb-c":
            return "Conectado: cabo USB-C"
        if self._mouse_conn_type == "dongle":
            return "Conectado: dongle 2.4G"
        return "Conectado: nenhum mouse"

    def _log_discovery_snapshot(self, cands):
        if not log.isEnabledFor(logging.DEBUG):
            return
        if not cands:
            log.debug("descoberta: nenhum /dev/hidraw* 25a7:fa7e/fab0")
            return
        for c in cands:
            ok, err_no = probe_node_open(c.path)
            with HidrawLock(timeout=0.05) as lk:
                lock_busy = lk.timed_out
            log.debug(
                "candidato %s vid:pid=%04x:%04x tipo=%s config=%s open_errno=%d flock_ocupado=%s",
                c.path, c.vid, c.pid, c.connection_type, c.has_config, err_no, lock_busy,
            )

    def _sync_connection_selector(self):
        cands = discover_candidates(device=self._device, config_only=True)
        types = {c.connection_type for c in cands}
        both = ("usb-c" in types and "dongle" in types)
        self.conn_box.set_visible(both)
        if both:
            target = self._preferred_conn if self._preferred_conn in types else "usb-c"
            self._conn_updating = True
            try:
                self.conn_combo.set_active_id(target)
            finally:
                self._conn_updating = False
        return cands

    def _on_conn_changed(self, combo):
        if self._conn_updating:
            return
        choice = combo.get_active_id()
        if choice not in ("usb-c", "dongle") or choice == self._preferred_conn:
            return
        self._preferred_conn = choice
        cfg = C.load_config()
        cfg["preferred_connection"] = choice
        try:
            C.save_config(cfg)
        except OSError:
            log.exception("erro ao salvar preferred_connection")
        log.info("seletor de conexão alterado para %s", choice)
        self.close_mouse()
        self.reload()

    def _setup_hotplug(self):
        if GUdev is not None:
            try:
                self._udev_client = GUdev.Client(subsystems=["hidraw"])
                self._udev_client.connect("uevent", self._on_udev_event)
                log.info("monitoramento hotplug via GUdev-1.0 ativo")
                return
            except Exception as e:
                log.warning("falha ao iniciar GUdev (%s); usando polling 2s", e)
        self._hotplug_timer = GLib.timeout_add_seconds(2, self._poll_hotplug)
        log.info("monitoramento hotplug via polling 2s ativo")

    def _on_udev_event(self, _client, action, device):
        node = device.get_device_file() if device else None
        log.debug("GUdev uevent action=%s node=%s", action, node)
        if action == "remove" and self.mouse is not None and node == getattr(self.mouse.t, "path", None):
            log.info("nó ativo %s removido; fechando descritor", node)
            self.close_mouse()
        if self._hotplug_timer:
            GLib.source_remove(self._hotplug_timer)
        self._hotplug_timer = GLib.timeout_add(300, self._handle_hotplug_debounced)

    def _handle_hotplug_debounced(self):
        self._hotplug_timer = 0
        self._check_hotplug_changes()
        return False

    def _poll_hotplug(self):
        self._check_hotplug_changes()
        return True

    def _check_hotplug_changes(self):
        cands = self._sync_connection_selector()
        sig = tuple((c.path, c.pid, c.has_config) for c in cands)
        if sig == self._last_cand_sig:
            return
        self._last_cand_sig = sig
        self._log_discovery_snapshot(cands)
        active_path = getattr(self.mouse.t, "path", None) if self.mouse is not None else None
        paths = {c.path for c in cands}
        if active_path and active_path not in paths:
            log.info("nó %s não existe mais; fechando conexão", active_path)
            self.close_mouse()
        if not cands:
            self.close_mouse()
            self._mouse_conn_type = None
            self.status.set_text("Conectado: nenhum mouse")
            return
        if not self.busy and self.mouse is None:
            self.reload()

    def _ensure_mouse(self):
        if self.mouse is None:
            cands = discover_candidates(
                device=self._device,
                config_only=True,
                preferred_type=self._preferred_conn,
            )
            self._log_discovery_snapshot(cands)
            self.mouse = self.opener()
            active_path = getattr(self.mouse.t, "path", None)
            matched = next((c for c in cands if c.path == active_path), None)
            self._mouse_conn_type = matched.connection_type if matched else None
        return self.mouse

    def _backup_once(self, mouse):
        if not self._backed_up:
            self.backup_path = mouse.backup()
            self._backed_up = True

    # ---- carregar / popular -----------------------------------------------------------------
    def _set_battery_icon(self, charging: bool):
        if charging and _MOUSE_CHARGING_SVG.is_file():
            gicon = Gio.FileIcon.new(Gio.File.new_for_path(str(_MOUSE_CHARGING_SVG)))
            self.battery_icon.set_from_gicon(gicon, Gtk.IconSize.MENU)
        else:
            self.battery_icon.set_from_icon_name("input-mouse-symbolic", Gtk.IconSize.MENU)

    def _update_battery_ui(self, st):
        if st is None:
            self._set_battery_icon(False)
            self.battery_icon.set_opacity(0.55)
            self.battery_label.set_text("indisponível")
            self.battery_label.get_style_context().add_class("dim-label")
            return
        ctx = self.battery_label.get_style_context()
        if st.percent is None:
            self._set_battery_icon(st.charging)
            self.battery_icon.set_opacity(1.0 if st.charging else 0.55)
            self.battery_label.set_text("carregando" if st.charging else "indisponível")
            ctx.add_class("dim-label")
            return

        self._set_battery_icon(st.charging)
        self.battery_icon.set_opacity(0.55 if (st.stale or not st.available) else 1.0)

        if st.stale or not st.available:
            if st.updated_at:
                self.battery_label.set_text(f"{st.percent}% (dormindo, {B.format_age(st.updated_at)})")
            else:
                self.battery_label.set_text(f"{st.percent}% (dormindo, último valor conhecido)")
            ctx.add_class("dim-label")
        elif st.charging:
            self.battery_label.set_text(f"{st.percent}% (carregando)")
            ctx.remove_class("dim-label")
        else:
            self.battery_label.set_text(f"{st.percent}%")
            ctx.remove_class("dim-label")

    def _read_battery(self):
        st = S.query_service_battery(refresh=True)
        return st if st is not None else B.read_battery_status()

    def reload(self):
        def work():
            cfg = P.decode_config(self._ensure_mouse().snapshot())
            cfg["_battery"] = self._read_battery()
            return cfg
        self._run(
            work,
            lambda cfg: (
                self.populate(cfg),
                self._sync_connection_selector(),
                self.status.set_text(f"{self._conn_status_prefix()} · configuração lida"),
            ),
            "Lendo o mouse…",
        )

    def reload_battery(self):
        self._run(self._read_battery, lambda st: (self._update_battery_ui(st), self.status.set_text("Bateria atualizada")),
                  "Lendo bateria…")

    def populate(self, cfg):
        self._loading = True
        try:
            self.loaded = cfg
            self._update_battery_ui(cfg.get("_battery"))
            # botões
            self.loaded_buttons = {}
            for idx, _ in P.PHYSICAL_BUTTONS:
                action = cfg["buttons"][idx]["action"]
                self.loaded_buttons[idx] = action
                combo = self.btn_combo[idx]
                if self.btn_extra[idx]:
                    combo.remove(len(P.ACTION_CHOICES))
                    self.btn_extra[idx] = False
                key = P.action_key(action)
                if key is None:
                    combo.append_text(f"Manter atual: {P.action_label(action)}")
                    self.btn_extra[idx], self.btn_keep[idx] = True, action
                    combo.set_active(len(P.ACTION_CHOICES))
                else:
                    combo.set_active([k for k, _, _ in P.ACTION_CHOICES].index(key))
                    if key == "fire":
                        self.btn_speed[idx].set_value(action[1])
                        self.btn_clicks[idx].set_value(action[2])
                self.btn_fire[idx].set_visible(combo.get_active() == FIRE_INDEX)
            # DPI
            for i, st in enumerate(cfg["dpi"]):
                v = st["dpi"] or 800
                self.dpi_spin[i].set_value(v)
                self._dpi_prev[i] = v
                self.dpi_color[i].set_rgba(_to_rgba(cfg["dpi_colors"][i]["rgb"]))
            # iluminação
            led = cfg["led"]
            names = [k for k, _ in EFFECT_ITEMS]
            self.led_effect.set_active(names.index(led["effect"]) if led["effect"] in names else 0)
            self.led_color.set_rgba(_to_rgba(led["rgb"]))
            speed, bright = P.led_levels(led["effect"], led["speed_byte"], led["brightness_byte"])
            self.led_speed.set_value(speed)
            self.led_bright.set_value(bright)
            modes = [m for m, _ in DPI_EFFECT_ITEMS]
            mode = cfg["dpi_effect"]["mode"]
            self.dpi_effect.set_active(modes.index(mode) if mode in modes else 0)
            # avançado
            hz = cfg["polling"]["hz"]
            self.polling.set_active(POLLING_ITEMS.index(hz) if hz in POLLING_ITEMS else -1)
        finally:
            self._loading = False

    # ---- aplicar ----------------------------------------------------------------------------
    def _after(self, message):
        def done(cfg):
            self.populate(cfg)
            self.status.set_text(message)
        return done

    def _button_action(self, idx):
        active = self.btn_combo[idx].get_active()
        if active == len(P.ACTION_CHOICES):
            return self.btn_keep[idx]
        key, _, action = P.ACTION_CHOICES[active]
        if key == "fire":
            return P.act_fire(int(self.btn_speed[idx].get_value()), int(self.btn_clicks[idx].get_value()))
        return action

    def apply_buttons(self):
        changes = {idx: self._button_action(idx) for idx, _ in P.PHYSICAL_BUTTONS
                   if self._button_action(idx) != self.loaded_buttons[idx]}
        if not changes:
            self.status.set_text("Nenhuma mudança nos botões")
            return
        table = [b["action"] for b in self.loaded["buttons"]]
        for idx, a in changes.items():
            table[idx] = a
        if not P.buttons_valid(table):
            self._error(ValueError("Pelo menos um botão precisa continuar como clique esquerdo."))
            return

        def work():
            m = self._ensure_mouse()
            self._backup_once(m)
            m.set_buttons(changes)
            return P.decode_config(m.snapshot())
        self._run(work, self._after("Botões aplicados"), "Gravando botões…")

    def apply_dpi(self):
        values = [int(s.get_value()) for s in self.dpi_spin]
        colors = [_from_rgba(c.get_rgba()) for c in self.dpi_color]
        old_v = [s["dpi"] for s in self.loaded["dpi"]]
        old_c = [c["rgb"] for c in self.loaded["dpi_colors"]]

        def work():
            m = self._ensure_mouse()
            self._backup_once(m)
            if values != old_v:
                m.set_dpi_stages(values)
            if colors != old_c:
                m.set_dpi_colors(colors)
            return P.decode_config(m.snapshot())
        self._run(work, self._after("DPI aplicado"), "Gravando DPI…")

    def apply_lighting(self):
        effect = EFFECT_ITEMS[max(0, self.led_effect.get_active())][0]
        rgb = _from_rgba(self.led_color.get_rgba())
        speed, bright = int(self.led_speed.get_value()), int(self.led_bright.get_value())
        mode = DPI_EFFECT_ITEMS[max(0, self.dpi_effect.get_active())][0]
        old_mode = self.loaded["dpi_effect"]["mode"]

        def work():
            m = self._ensure_mouse()
            self._backup_once(m)
            m.set_led(P.EFFECTS[effect], rgb, speed, bright)
            if mode != old_mode:
                m.set_dpi_effect(mode)
            return P.decode_config(m.snapshot())
        self._run(work, self._after("Iluminação aplicada"), "Gravando iluminação…")

    def apply_advanced(self):
        active = self.polling.get_active()
        if active < 0:
            return
        hz = POLLING_ITEMS[active]

        def work():
            m = self._ensure_mouse()
            self._backup_once(m)
            m.set_polling(hz)
            return P.decode_config(m.snapshot())
        self._run(work, self._after(f"Polling rate: {hz} Hz"), "Gravando…")

    def save_backup(self):
        def work():
            return self._ensure_mouse().backup()

        def done(path):
            self.backup_label.set_text(f"Backup salvo em {path}")
            self.status.set_text("Backup salvo")
        self._run(work, done, "Salvando backup…")

    def close_mouse(self):
        if self.mouse is not None:
            self.mouse.close()
            self.mouse = None
        self._mouse_conn_type = None


def main(device=None, debug=False):
    if debug:
        logging.basicConfig(
            level=logging.DEBUG,
            format="%(asctime)s %(name)s %(levelname)s: %(message)s",
        )
        logging.getLogger("m719ctl").setLevel(logging.DEBUG)
    win = MainWindow(device=device)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    win._sync_connection_selector()
    win.reload()
    Gtk.main()
    win.close_mouse()
    return 0
