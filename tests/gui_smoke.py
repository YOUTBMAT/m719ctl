"""Teste de fumaça da GUI sob Xvfb: xvfb-run -a -s "-screen 0 700x640x24" python3 tests/gui_smoke.py"""
import subprocess, sys, time, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
from m719ctl import device as D, protocol as P
from m719ctl.device import Mouse
from m719ctl import gui
from tests.fake import FakeMouse

D.REPLY_WINDOW = 0.03
D.WRITE_GAP = 0
OUT = os.environ.get("SHOTS", "/tmp/shots")
os.makedirs(OUT, exist_ok=True)
os.environ["XDG_DATA_HOME"] = "/tmp/m719-gui-data"


def pump(cond=lambda: True, timeout=6.0):
    end = time.time() + timeout
    while time.time() < end:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        if cond():
            return True
        time.sleep(0.01)
    return False


def settle(seconds):
    end = time.time() + seconds
    while time.time() < end:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        time.sleep(0.01)


def shot(name):
    settle(0.4)
    subprocess.run(["import", "-window", "root", f"{OUT}/{name}.png"], check=True)


fake = FakeMouse(wired=False, battery_percent=73)
win = gui.MainWindow(lambda: Mouse(fake))
win.show_all()
win.reload()
assert pump(lambda: win.loaded is not None and not win.busy), "não carregou"
assert win.status.get_text() == "Configuração lida do mouse", win.status.get_text()
assert "70%" in win.battery_label.get_text(), win.battery_label.get_text()

# --- estado carregado bate com o dump real
assert [int(s.get_value()) for s in win.dpi_spin] == [500, 1000, 2400, 3000, 10000]
assert win.led_effect.get_active_text() == "Streaming (arco-íris)"
assert win.dpi_effect.get_active_text() == "Modo 2"
assert win.polling.get_active_text() == "1000 Hz"
assert win.btn_combo[8].get_active_text() == "Disparo rápido" and win.btn_fire[8].get_visible()
assert win.btn_speed[8].get_visible() and win.btn_speed[8].get_mapped()
assert int(win.btn_speed[8].get_value()) == 40 and int(win.btn_clicks[8].get_value()) == 3
assert win.btn_combo[0].get_active_text() == "Clique esquerdo" and not win.btn_fire[0].get_visible()
for n in range(4):
    win.notebook.set_current_page(n)
    shot(f"aba{n}_inicial")

# --- snap do DPI (passo 100 até 5000, 200 acima) nos dois sentidos
sp = win.dpi_spin[0]
sp.set_value(5100); settle(0.1); assert int(sp.get_value()) == 5200, sp.get_value()
sp.set_value(5300); settle(0.1); assert int(sp.get_value()) == 5400, sp.get_value()
sp.set_value(5300); settle(0.1); assert int(sp.get_value()) == 5200, sp.get_value()
sp.set_value(5100); settle(0.1); assert int(sp.get_value()) == 5000, sp.get_value()
sp.set_value(500)

# --- aplicar DPI + cor
win.dpi_spin[2].set_value(2000)
win.apply_dpi()
assert pump(lambda: not win.busy and win.status.get_text() == "DPI aplicado"), win.status.get_text()
assert [s["dpi"] for s in P.decode_config(bytes(fake.mem[:P.CONFIG_SIZE]))["dpi"]] == [500, 1000, 2000, 3000, 10000]

# --- aplicar iluminação (mantém o modo 2 do DPI effect, não regrava)
commits = fake.commits
win.led_effect.set_active(1)        # Respiração
win.led_speed.set_value(3); win.led_bright.set_value(7)
win.apply_lighting()
assert pump(lambda: not win.busy and win.status.get_text() == "Iluminação aplicada")
led = P.decode_config(bytes(fake.mem[:P.CONFIG_SIZE]))
assert led["led"]["effect"] == "breathing" and led["dpi_effect"]["mode"] == 2 and led["led"]["ok"]
assert fake.commits == commits + 1          # só o LED foi gravado

# --- aplicar botões: troca o disparo por DPI cíclico; botão oculto (troca de perfil) intacto
win.btn_combo[8].set_active([k for k, _, _ in P.ACTION_CHOICES].index("dpi-loop"))
win.apply_buttons()
assert pump(lambda: not win.busy and win.status.get_text() == "Botões aplicados")
b = P.decode_config(bytes(fake.mem[:P.CONFIG_SIZE]))["buttons"]
assert b[8]["action"] == P.ACT_DPI_LOOP and b[6]["action"] == (9, 0, 0) and b[0]["action"] == (1, 1, 0)

# --- recusa ficar sem clique esquerdo
win.btn_combo[0].set_active(0)      # Desativado
win.apply_buttons()
settle(0.3)
assert win.infobar.get_visible() and "clique esquerdo" in win.info_label.get_text()
shot("erro_sem_clique")
assert P.decode_config(bytes(fake.mem[:P.CONFIG_SIZE]))["buttons"][0]["action"] == (1, 1, 0)
win.infobar.hide(); win.reload(); pump(lambda: not win.busy)

# --- polling
win.polling.set_active(2)
win.apply_advanced()
assert pump(lambda: not win.busy and win.status.get_text() == "Polling rate: 500 Hz")
assert P.decode_config(bytes(fake.mem[:P.CONFIG_SIZE]))["polling"]["hz"] == 500

# --- backup automático criado uma vez
assert os.path.exists(win.backup_path)
win.notebook.set_current_page(0); shot("final_botoes")

# --- erro de conexão: barra de erro com dica
win2 = gui.MainWindow(lambda: (_ for _ in ()).throw(D.NoDevice("mouse não encontrado")))
win2.show_all(); win2.reload(); pump(lambda: not win2.busy); settle(0.3)
assert win2.infobar.get_visible() and "udev" in win2.info_label.get_text()
print("GUI OK")
