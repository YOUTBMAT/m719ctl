import pytest
from m719ctl import protocol as P


def test_checksum_fecha_em_0x55():
    for pkt in (P.build_commit(), P.build_read(0x0C, 8), P.build_write(0xA0, [1, 2, 3])):
        assert len(pkt) == 17 and pkt[0] == 8 and sum(pkt) & 0xFF == 0x55


def test_commit_bytes():
    assert P.build_commit().hex() == "0804" + "00" * 14 + "49"      # 0x55 - 0x0C


def test_layout_escrita():
    p = P.build_write(0x1234, [0xAA, 0xBB])
    assert list(p[:8]) == [8, 7, 0, 0x12, 0x34, 2, 0xAA, 0xBB]


def test_limites_de_pacote():
    with pytest.raises(ValueError):
        P.build_write(0, [0] * 11)
    with pytest.raises(ValueError):
        P.build_write(0, [])


def test_divisao_em_pacotes_8_8_4():
    pk = P.write_packets(P.DPI_ADDR, bytes(20), chunk=8)
    assert [(p[3] << 8 | p[4], p[5]) for p in pk] == [(0x0C, 8), (0x14, 8), (0x1C, 4)]


def test_tabela_dpi_tem_49_e_e_monotona():
    assert len(P.DPI_BASE) == 49
    assert P.DPI_CODES == sorted(P.DPI_CODES) and len(set(P.DPI_CODES)) == 49


def test_dpi_roundtrip_todos_os_validos():
    validos = [d for d in range(0, 10001) if P.dpi_valid(d)]
    assert len(validos) == 49 + 25          # 200-5000 (49) + 5200..10000 passo 200 (25)
    for d in validos:
        c, f = P.dpi_encode(d)
        assert P.dpi_decode(c, f) == d


@pytest.mark.parametrize("dpi,code,flag", [(200, 4, 0), (1000, 22, 0), (5000, 115, 0),
                                            (6000, 69, 1), (10000, 115, 1)])
def test_dpi_valores_conhecidos(dpi, code, flag):
    assert P.dpi_encode(dpi) == (code, flag)


@pytest.mark.parametrize("dpi", [0, 100, 250, 5100, 5300, 10200, 20000])
def test_dpi_invalidos(dpi):
    with pytest.raises(ValueError):
        P.dpi_encode(dpi)


def test_registro_dpi_padrao_do_app():
    pk = P.dpi_table_packets([500, 1000, 2000, 3000, 10000])
    data = b"".join(p[6:6 + p[5]] for p in pk)
    assert len(data) == 20
    recs = [data[i:i + 4] for i in range(0, 20, 4)]
    assert all(P.record_ok(r) for r in recs)
    assert recs[4][:3] == bytes([115, 115, 1])


def test_led_steady_vermelho():
    (p,) = P.led_packets(P.EFFECT_STEADY, (255, 0, 0), speed_level=5, brightness_level=10)
    assert p[5] == 7
    assert list(p[6:13]) == [2, 255, 0, 0, 170, 255, P.checksum([2, 255, 0, 0, 170, 255])]


def test_led_streaming_usa_tabela_propria():
    d = P.led_bytes(P.EFFECT_STREAMING, (0, 0, 0), speed_level=10, brightness_level=1)
    assert d == [0, 0, 0, 0, 3, 25]


@pytest.mark.parametrize("kw", [dict(speed_level=0), dict(speed_level=11),
                                dict(brightness_level=0), dict(brightness_level=11)])
def test_led_niveis_invalidos(kw):
    with pytest.raises(ValueError):
        P.led_bytes(P.EFFECT_STEADY, (1, 2, 3), **kw)


def test_polling():
    for hz, code in {1000: 1, 500: 2, 250: 4, 125: 8}.items():
        (p,) = P.polling_packets(hz)
        assert list(p[6:8]) == [code, 0x55 - code]
    with pytest.raises(ValueError):
        P.polling_packets(333)


def test_dpi_effect_ligado_e_desligado():
    (on,) = P.dpi_effect_packets(1)
    assert on[5] == 6 and list(on[6:12]) == [1, 0x54, 0x80, 0xD5, 3, 0x52]
    (off,) = P.dpi_effect_packets(False)
    assert off[5] == 2 and list(off[6:8]) == [0, 0x55]


def test_dpi_effect_modo2_igual_ao_dump_real():
    (p,) = P.dpi_effect_packets(2)
    assert p[6:12].hex() == "025380d50352"            # bytes lidos no mouse real


DUMP_REAL = bytes.fromhex(
    "0154055003520055005500550B0B003F16160029373700E7454500CB7373016E"
    "7373016E7373016E7373016EFF00005600FFFF5700FF0056FFFF0057FF00FF57"
    "FF8000D6FF7D7D5C7D7DFF5C025380D50352005 5FF00FF57035280D503520055"
    "010100530102005201040050010800 4C0110004400000055090000 4C00000055"
    "04280326000000550202005102030050000000550000005500000055 00000055"
    "00FF000013FF4400".replace(" ", ""))


def test_dump_real_decodifica_e_confere():
    assert len(DUMP_REAL) == P.CONFIG_SIZE
    cfg = P.decode_config(DUMP_REAL)
    assert cfg["polling"]["hz"] == 1000
    assert [s["dpi"] for s in cfg["dpi"]] == [500, 1000, 2400, 3000, 10000]
    assert cfg["dpi_effect"]["mode"] == 2 and cfg["dpi_effect"]["on"]
    assert cfg["led"]["effect"] == "streaming" and cfg["led"]["rgb"] == (255, 0, 0)
    assert all(b["ok"] for b in cfg["buttons"])
    acts = [b["action"] for b in cfg["buttons"]]
    assert acts[0] == (1, 1, 0) and acts[8] == (4, 0x28, 3) and acts[10] == P.ACT_DPI_UP


def test_pacote_do_dpi_real_reproduz_os_bytes_lidos():
    pk = P.dpi_table_packets([500, 1000, 2400, 3000, 10000])
    data = b"".join(p[6:6 + p[5]] for p in pk)
    assert data == DUMP_REAL[P.DPI_ADDR:P.DPI_ADDR + 20]


def test_botoes_do_dump_real_reproduzem_os_bytes_lidos():
    acts = [b["action"] for b in P.decode_config(DUMP_REAL)["buttons"]]
    pk = P.button_packets(acts)
    assert len(pk) == 8
    assert b"".join(p[6:6 + p[5]] for p in pk) == DUMP_REAL[P.BUTTON_ADDR:P.BUTTON_ADDR + 64]


def test_botoes_exigem_clique_esquerdo():
    acts = [(0, 0, 0)] * 16
    with pytest.raises(ValueError):
        P.button_packets(acts)
    acts[0] = P.act_mouse(P.MOUSE_LEFT)
    P.button_packets(acts)


def test_led_do_dump_real_volta_aos_niveis():
    assert P.led_levels("streaming", 19, 255) == (6, 10)
    (p,) = P.led_packets(P.EFFECT_STREAMING, (255, 0, 0), 6, 10)
    assert p[6:13].hex() == "00ff000013ff44"
