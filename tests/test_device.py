import pytest
from m719ctl import protocol as P
from m719ctl import device as D
from m719ctl.device import Mouse
from tests.fake import FakeMouse


@pytest.fixture(autouse=True)
def rapido(monkeypatch):
    monkeypatch.setattr(D, "REPLY_WINDOW", 0.03)
    monkeypatch.setattr(D, "WRITE_GAP", 0)


@pytest.fixture(params=["interrupt", "getinput"])
def mouse(request):
    return Mouse(FakeMouse(via=request.param))


def test_snapshot_bate_com_o_padrao(mouse):
    cfg = P.decode_config(mouse.snapshot())
    assert cfg["polling"]["hz"] == 1000
    assert [s["dpi"] for s in cfg["dpi"]] == [500, 1000, 2400, 3000, 10000]
    assert cfg["led"]["effect"] == "streaming"
    assert all(s["ok"] for s in cfg["dpi"]) and cfg["led"]["ok"] and cfg["dpi_effect"]["ok"]


def test_leitura_em_pedacos_arbitrarios(mouse):
    assert mouse.read(0x0C, 20) == bytes(mouse.t.mem[0x0C:0x0C + 20])


def test_set_polling_e_commit(mouse):
    mouse.set_polling(500)
    assert mouse.read(0, 2)[0] == 2 and mouse.t.commits == 1


def test_set_dpi(mouse):
    mouse.set_dpi_stages([400, 800, 1600, 3200, 8000])
    got = [s["dpi"] for s in P.decode_config(mouse.snapshot())["dpi"]]
    assert got == [400, 800, 1600, 3200, 8000]


def test_set_dpi_colors(mouse):
    cores = [(1, 2, 3), (4, 5, 6), (7, 8, 9), (10, 11, 12), (13, 14, 15)]
    mouse.set_dpi_colors(cores)
    assert [c["rgb"] for c in P.decode_config(mouse.snapshot())["dpi_colors"]] == cores


def test_set_led_e_desligar_preserva_cor(mouse):
    mouse.set_led(P.EFFECT_BREATHING, (0, 128, 255), speed=3, brightness=6)
    led = P.decode_config(mouse.snapshot())["led"]
    assert led["effect"] == "breathing" and led["rgb"] == (0, 128, 255)
    mouse.set_led(P.EFFECT_OFF)
    led = P.decode_config(mouse.snapshot())["led"]
    assert led["effect"] == "off" and led["rgb"] == (0, 128, 255) and led["ok"]


def test_dpi_effect_preserva_modo_e_cauda(mouse):
    mouse.t.mem[0x4E:0x50] = bytes(P.record([9]))
    mouse.set_dpi_effect(True)                       # já ligado em modo 2: "ligar" não rebaixa para 1
    e = P.decode_config(mouse.snapshot())["dpi_effect"]
    assert e["mode"] == 2 and e["tail"][0] == 9
    mouse.set_dpi_effect(0)
    assert not P.decode_config(mouse.snapshot())["dpi_effect"]["on"]
    mouse.set_dpi_effect(True)                       # desligado: não há modo anterior, usa 1
    assert P.decode_config(mouse.snapshot())["dpi_effect"]["mode"] == 1


def test_dpi_effect_troca_de_modo(mouse):
    mouse.set_dpi_effect(1)
    assert P.decode_config(mouse.snapshot())["dpi_effect"]["mode"] == 1


def test_botoes_troca_um_e_preserva_os_outros(mouse):
    antes = mouse.read_buttons()
    mouse.set_buttons({8: P.ACT_DPI_LOOP})
    depois = mouse.read_buttons()
    assert depois[8] == P.ACT_DPI_LOOP
    assert [a for i, a in enumerate(depois) if i != 8] == [a for i, a in enumerate(antes) if i != 8]
    assert depois[6] == (9, 0, 0)                     # botão oculto preservado


def test_botoes_nao_deixa_ficar_sem_clique_esquerdo(mouse):
    with pytest.raises(ValueError):
        mouse.set_buttons({0: P.ACT_NONE})
    assert mouse.read_buttons()[0] == (1, 1, 0)       # nada foi gravado


def test_escrita_nao_confirmada_da_erro_e_nao_comita():
    m = Mouse(FakeMouse(drop_writes=True))
    with pytest.raises(D.VerifyError):
        m.set_polling(125)
    assert m.t.commits == 0


def test_sem_resposta():
    m = Mouse(FakeMouse(silent=True))
    with pytest.raises(D.NoReply):
        m.read(0, 2)


def test_dry_run_nao_envia_escrita(mouse):
    mouse.dry_run = True
    logs = []
    mouse.log = logs.append
    antes = len(mouse.t.sent)
    mouse.set_polling(250)
    assert len(mouse.t.sent) == antes and logs and mouse.t.commits == 0


def test_backup_e_restore(mouse, tmp_path):
    path = mouse.backup(str(tmp_path))
    original = mouse.snapshot()
    mouse.set_dpi_stages([200, 300, 400, 500, 600])
    mouse.set_led(P.EFFECT_STEADY, (9, 9, 9))
    assert mouse.snapshot() != original
    mouse.restore(path)
    assert mouse.snapshot() == original


def test_resposta_velha_nao_e_reaproveitada():
    m = Mouse(FakeMouse(via="interrupt"))
    m.read(0, 2)
    m.t.queue.append(bytes([9, 8, 0, 0, 0, 2, 0xFF, 0xFF] + [0] * 9))   # lixo do mesmo endereço
    m.set_polling(125)                                                   # leitura de volta deve ser fresca
    assert m.read(0, 2)[0] == 8


def test_bateria_sem_fio():
    m = Mouse(FakeMouse(wired=False, battery_percent=87))
    info = m.read_battery()
    assert info["wired"] is False and info["percent"] == 90 and info["percent_raw"] == 87


def test_bateria_arredonda_para_multiplo_de_10():
    for cru, esperado in [(0, 0), (4, 0), (5, 10), (94, 90), (95, 100), (100, 100)]:
        m = Mouse(FakeMouse(wired=False, battery_percent=cru))
        assert m.read_battery()["percent"] == esperado


def test_bateria_com_fio():
    m = Mouse(FakeMouse(wired=True))
    info = m.read_battery()
    assert info["wired"] and info["percent"] is None


def test_bateria_nudge_mesmo_valor():
    m = Mouse(FakeMouse(wired=False, battery_percent=90))
    info = m.read_battery(nudge=True)
    assert info["percent"] == 90 and info["after_nudge"]["percent"] == 90
    assert m.t.battery_nudges == 1
