import pytest
from m719ctl import cli, device as D, protocol as P
from m719ctl.device import Mouse
from tests.fake import FakeMouse


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(D, "REPLY_WINDOW", 0.03)
    monkeypatch.setattr(D, "WRITE_GAP", 0)
    f = FakeMouse()
    monkeypatch.setattr(Mouse, "open",
                        classmethod(lambda cls, path=None, dry_run=False, log=None: Mouse(f, dry_run, log)))
    monkeypatch.setenv("XDG_DATA_HOME", "/tmp/m719-test-data")
    return f


def test_dump_ok(fake, capsys):
    assert cli.main(["dump"]) == 0
    out = capsys.readouterr().out
    assert "Todos os checksums conferem" in out and "10000" in out


def test_dump_detecta_checksum_ruim(fake, capsys):
    fake.mem[P.DPI_ADDR + 3] ^= 0xFF
    cli.main(["dump"])
    out = capsys.readouterr().out
    assert "ATENÇÃO" in out and "dpi[0]" in out


def test_led_cli(fake, capsys):
    assert cli.main(["led", "breathing", "--color", "#00ff00", "--speed", "2", "--brightness", "4"]) == 0
    led = P.decode_config(bytes(fake.mem[:P.CONFIG_SIZE]))["led"]
    assert led["effect"] == "breathing" and led["rgb"] == (0, 255, 0)
    assert "Backup" in capsys.readouterr().out


def test_dpi_cli_e_erro_de_valor(fake, capsys):
    assert cli.main(["dpi", "400", "800", "1600", "3200", "6000"]) == 0
    assert cli.main(["dpi", "400", "800", "1600", "3200", "6100"]) == 2
    assert "inválido" in capsys.readouterr().err


def test_dry_run_nao_grava(fake, capsys):
    antes = bytes(fake.mem)
    assert cli.main(["--dry-run", "polling", "125"]) == 0
    assert bytes(fake.mem) == antes


def test_restore_pede_confirmacao(fake, tmp_path, capsys):
    p = Mouse(fake).backup(str(tmp_path))
    assert cli.main(["restore", p]) == 1
    assert cli.main(["restore", p, "--yes"]) == 0


def test_buttons_lista_com_rotulos(fake, capsys):
    assert cli.main(["buttons"]) == 0
    out = capsys.readouterr().out
    assert "Disparo rápido (vel 40, 3 cliques)" in out and "DPI +" in out and "Troca de perfil" in out


def test_button_cli_troca_e_preserva(fake, capsys):
    assert cli.main(["button", "8", "fire:60:2"]) == 0
    assert P.decode_config(bytes(fake.mem[:P.CONFIG_SIZE]))["buttons"][8]["action"] == (4, 60, 2)
    assert P.decode_config(bytes(fake.mem[:P.CONFIG_SIZE]))["buttons"][6]["action"] == (9, 0, 0)


def test_button_cli_recusa_ficar_sem_clique(fake, capsys):
    assert cli.main(["button", "0", "none"]) == 2
    assert "clique esquerdo" in capsys.readouterr().err
    assert P.decode_config(bytes(fake.mem[:P.CONFIG_SIZE]))["buttons"][0]["action"] == (1, 1, 0)


def test_dpi_effect_cli_mantem_modo(fake, capsys):
    assert cli.main(["dpi-effect", "on"]) == 0
    assert P.decode_config(bytes(fake.mem[:P.CONFIG_SIZE]))["dpi_effect"]["mode"] == 2
    assert cli.main(["dpi-effect", "off"]) == 0
    assert not P.decode_config(bytes(fake.mem[:P.CONFIG_SIZE]))["dpi_effect"]["on"]


@pytest.fixture
def fake_bat(monkeypatch):
    from m719ctl import device as D
    monkeypatch.setattr(D, "REPLY_WINDOW", 0.03)
    monkeypatch.setattr(D, "WRITE_GAP", 0)
    f = FakeMouse(wired=False, battery_percent=42)
    from m719ctl.device import Mouse
    monkeypatch.setattr(Mouse, "open",
                        classmethod(lambda cls, path=None, dry_run=False, log=None: Mouse(f, dry_run, log)))
    return f


def test_battery_cli(monkeypatch, capsys):
    from m719ctl import battery as B, service as S
    st = B.BatteryStatus(
        percent=42, charging=False, source="dongle-2.4g",
        available=True, stale=False,
    )
    monkeypatch.setattr(S, "query_service_battery", lambda refresh=True: None)
    monkeypatch.setattr(B, "read_battery_status", lambda device=None: st)
    assert cli.main(["battery"]) == 0
    assert "42%" in capsys.readouterr().out


def test_dump_mostra_bateria(fake_bat, capsys):
    cli.main(["dump"])
    assert "Bateria" in capsys.readouterr().out


def test_battery_refresh_cli(fake_bat, capsys):
    assert cli.main(["battery", "--refresh"]) == 0
    out = capsys.readouterr().out
    assert "nudge" in out.lower()
