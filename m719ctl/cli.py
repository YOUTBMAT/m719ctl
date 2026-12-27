# SPDX-License-Identifier: GPL-3.0-or-later
import argparse
import json
import os
import subprocess
import sys
import time

from . import __version__
from . import battery as B
from . import config as C
from . import protocol as P
from .device import Mouse, MouseError, NoReply
from .transport import discover_candidates, probe_node_open


def _rgb(text):
    t = text.lstrip("#")
    if len(t) != 6:
        raise argparse.ArgumentTypeError("cor deve ser RRGGBB (ex.: ff0000)")
    try:
        return tuple(int(t[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        raise argparse.ArgumentTypeError("cor deve ser RRGGBB (ex.: ff0000)")


def _hexdump(data, base=0):
    lines = []
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        lines.append(f"{base + i:04X}  " + " ".join(f"{b:02X}" for b in chunk))
    return "\n".join(lines)


def _mark(ok):
    return "ok" if ok else "CHECKSUM INVÁLIDO"


def cmd_list(args, _mouse):
    cands = discover_candidates()
    if not cands:
        print("Nenhum dispositivo 25a7:fab0 / 25a7:fa7e encontrado.")
        return 1
    for c in cands:
        print(c)
    return 0


def _battery_line(mouse):
    try:
        b = mouse.read_battery()
    except MouseError:
        return None
    if b["wired"]:
        return "  Bateria      : com fio (carregando/conectado)"
    extra = "" if b["extra"][0] == b["extra"][1] == b["percent"] else f"  (outros campos: {b['extra']})"
    return f"  Bateria      : ~{b['percent']}% (passos de 10%){extra}"


def _format_battery_status(st, show_raw=False):
    ts = st.updated_at or ""
    lines = []
    if not st.available:
        if st.percent is not None:
            if st.error == "mouse dormindo" and not st.updated_at:
                lines.append(
                    f"[{ts or 'desconhecido'}] {st.percent}% — dormindo (último valor conhecido, {st.source})"
                )
            elif st.error == "mouse dormindo":
                lines.append(
                    f"[{ts}] {st.percent}% — dormindo ({B.format_age(st.updated_at)}, {st.source})"
                )
            else:
                lines.append(
                    f"[{ts}] Indisponível ({st.error}). Último valor em cache: "
                    f"{st.percent}% ({st.source})"
                )
        else:
            lines.append(f"[{ts}] Indisponível ({st.error}).")
    elif st.charging:
        if st.percent is not None and st.stale:
            lines.append(
                f"[{ts}] Carregando ({st.source}) — último nível conhecido: {st.percent}% (em cache)"
            )
        elif st.percent is not None:
            lines.append(f"[{ts}] {st.percent}% (carregando, {st.source})")
        else:
            lines.append(f"[{ts}] Carregando ({st.source}, percentual indisponível)")
    else:
        lines.append(f"[{ts}] {st.percent}% (na bateria, {st.source})")
    if show_raw:
        rx = st.raw_rx or "(sem resposta)"
        sb = f"0x{st.status_byte:02x}" if st.status_byte is not None else "-"
        lines.append(f"[{ts}] RX: {rx}  dev={st.device or '-'}  proto={st.protocol or '-'}  status={sb}")
    return "\n".join(lines)


def _battery_once(args, csv_path=None):
    if args.refresh:
        mouse = Mouse.open(args.device, args.dry_run, log=print)
        try:
            b = mouse.read_battery(nudge=True)
        finally:
            mouse.close()
        if args.json:
            print(json.dumps(b, ensure_ascii=False))
            return 0
        if b["wired"]:
            print("Com fio (carregando/conectado).")
        else:
            print(f"~{b['percent']}% (o app oficial só atualiza em passos de 10%)")
        depois = b.get("after_nudge")
        if depois is None:
            print("(não foi possível reler depois do nudge)")
        elif depois["percent"] != b["percent"] or depois["wired"] != b["wired"]:
            novo = "com fio" if depois["wired"] else f"{depois['percent']}%"
            print(f"Depois do nudge: MUDOU -> {novo} "
                  f"(raw: {depois['raw']})  <-- o valor era mesmo cache, o nudge força releitura")
        else:
            print(f"Depois do nudge: igual (raw: {depois['raw']}) — o nudge não mudou nada")
        return 0

    st = None
    if not args.raw and not csv_path and not args.device:
        try:
            from . import service as S
            st = S.query_service_battery(refresh=True)
        except Exception:
            st = None
    if st is None:
        st = B.read_battery_status(device=args.device)
    if csv_path:
        B.append_battery_csv(csv_path, st)
    if args.json:
        print(json.dumps(st.to_dict(), ensure_ascii=False))
    else:
        print(_format_battery_status(st, show_raw=args.raw))
    return 0 if st.available else 2


def cmd_battery(args, _mouse):
    if args.probe or args.probe_connect:
        res = (
            B.probe_connect_0803(device=args.device)
            if args.probe_connect
            else B.probe_battery_0804(device=args.device)
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            print(f"DEV: {res.get('device', '-')} ({res.get('source', '-')})")
            print(f"TX : {res['tx_hex']}")
            if res.get("all_rx"):
                for i, rx in enumerate(res["all_rx"]):
                    print(f"RX[{i}]: {rx}")
            if res.get("ok"):
                p = res["parsed"]
                if args.probe_connect:
                    print(f"OK : checksum=0x55 | len={p['length']} | byte[6]={p['online_byte']} (online={p['online']})")
                else:
                    print(f"OK : checksum=0x55 | byte[6]={p['byte6']} (0-100: {p['percent_direct']}%, x10: {p['percent_x10']}%) | byte[7]={p['byte7']}")
            else:
                print(f"ERR: {res.get('error')}")
            if res.get("feature6_rx"):
                print(f"0x06: {res['feature6_rx']}")
        return 0 if res.get("ok") else 2

    csv_path = args.csv
    if args.watch is not None:
        if args.watch <= 0:
            raise ValueError("--watch deve ser maior que 0 segundos")
        if not csv_path and not args.no_csv:
            csv_path = B.default_csv_path()
        if csv_path and not args.json:
            print(f"Salvando log CSV em: {csv_path}")
        try:
            while True:
                _battery_once(args, csv_path=csv_path)
                sys.stdout.flush()
                time.sleep(args.watch)
        except KeyboardInterrupt:
            return 0
    return _battery_once(args, csv_path=csv_path)


def cmd_dump(args, mouse):
    mem = mouse.snapshot()
    if args.save:
        with open(args.save, "wb") as f:
            f.write(mem)
    print("Memória de configuração (0x00-0xA7):")
    print(_hexdump(mem))
    cfg = P.decode_config(mem)
    print("\nDecodificado:")
    p = cfg["polling"]
    print(f"  polling rate : {p['hz']} Hz  [{p['raw']}] {_mark(p['ok'])}")
    for i, s in enumerate(cfg["dpi"], 1):
        print(f"  DPI estágio {i}: {s['dpi']}  [{s['raw']}] {_mark(s['ok'])}")
    for i, c in enumerate(cfg["dpi_colors"], 1):
        print(f"  cor estágio {i}: #{bytes(c['rgb']).hex()}  [{c['raw']}] {_mark(c['ok'])}")
    e = cfg["dpi_effect"]
    modo = f"modo {e['mode']}" if e["on"] else "desligado"
    print(f"  DPI effect   : {modo}  [{e['raw']}] {_mark(e['ok'])}")
    l = cfg["led"]
    print(f"  LED          : {l['effect']} #{bytes(l['rgb']).hex()} "
          f"vel={l['speed_byte']} brilho={l['brightness_byte']}  [{l['raw']}] {_mark(l['ok'])}")
    print("  botões:")
    physical = dict(P.PHYSICAL_BUTTONS)
    for i, b in enumerate(cfg["buttons"]):
        nome = physical.get(i, "(oculto/preservado)")
        print(f"    {i:2d} {nome:<20} {P.action_label(b['action']):<40} [{b['raw']}] {_mark(b['ok'])}")
    bl = _battery_line(mouse)
    if bl:
        print(bl)
    bad = [k for k in ("polling", "dpi_effect", "led") if not cfg[k]["ok"]]
    bad += [f"botão[{i}]" for i, b in enumerate(cfg["buttons"]) if not b["ok"]]
    bad += [f"dpi[{i}]" for i, s in enumerate(cfg["dpi"]) if not s["ok"]]
    bad += [f"cor[{i}]" for i, s in enumerate(cfg["dpi_colors"]) if not s["ok"]]
    if bad:
        print("\nATENÇÃO: checksum inválido em: " + ", ".join(bad) +
              "\n(o mapa de memória pode diferir do esperado; NÃO grave nada e envie este dump)")
    else:
        print("\nTodos os checksums conferem: o mapa de memória bate com o esperado.")
    return 0


def cmd_raw_read(args, mouse):
    addr = int(args.addr, 0)
    data = mouse.read(addr, args.length)
    print(_hexdump(data, addr))
    return 0


def _pre_write(args, mouse):
    if mouse.dry_run or args.no_backup:
        return
    path = mouse.backup()
    print(f"Backup da configuração atual: {path}")


def cmd_led(args, mouse):
    _pre_write(args, mouse)
    mouse.set_led(P.EFFECTS[args.effect], args.color, args.speed, args.brightness)
    print("LED atualizado.")


def cmd_dpi(args, mouse):
    _pre_write(args, mouse)
    mouse.set_dpi_stages(args.stages)
    print("Estágios de DPI atualizados:", *args.stages)


def cmd_dpi_colors(args, mouse):
    _pre_write(args, mouse)
    mouse.set_dpi_colors(args.colors)
    print("Cores dos estágios de DPI atualizadas.")


def cmd_polling(args, mouse):
    _pre_write(args, mouse)
    mouse.set_polling(args.hz)
    print(f"Polling rate: {args.hz} Hz.")


def cmd_dpi_effect(args, mouse):
    _pre_write(args, mouse)
    mouse.set_dpi_effect({"off": 0, "on": True}.get(args.state) if args.state in ("off", "on")
                         else int(args.state))
    print(f"DPI effect: {args.state}.")


def _parse_action(text):
    """none|left|right|middle|back|forward|dpi-up|dpi-down|dpi-loop|fire[:VEL[:CLIQUES]]"""
    key, _, rest = text.partition(":")
    if key == "fire":
        parts = [int(x) for x in rest.split(":") if x] if rest else []
        return P.act_fire(*parts)
    if key not in P.ACTION_BY_KEY or P.ACTION_BY_KEY[key] is None:
        raise argparse.ArgumentTypeError(
            "ação inválida; use: " + ", ".join(k for k, _, a in P.ACTION_CHOICES if a is not None) +
            ", fire[:VEL[:CLIQUES]]")
    return P.ACTION_BY_KEY[key]


def cmd_buttons(args, mouse):
    physical = dict(P.PHYSICAL_BUTTONS)
    for i, a in enumerate(mouse.read_buttons()):
        print(f"{i:2d} {physical.get(i, '(oculto/preservado)'):<20} {P.action_label(a)}")


def cmd_button(args, mouse):
    _pre_write(args, mouse)
    mouse.set_buttons({args.index: args.action})
    print(f"Botão {args.index}: {P.action_label(args.action)}.")


def cmd_probe(args, _mouse):
    """Diagnóstico somente leitura: varre feature/input reports e endereços de config
    além do que já decodificamos, procurando dados de bateria/status. Não grava nada."""
    from .transport import HidrawTransport
    cands = discover_candidates()
    if not cands:
        print("Nenhum dispositivo encontrado.")
        return 1
    for c in cands:
        print(f"\n== {c} ==")
        t = HidrawTransport(c.path)
        print("-- HIDIOCGFEATURE (report ID -> bytes) --")
        for rid in range(0, args.max_report + 1):
            data, err = t.get_feature_report(rid, 32)
            if err:
                continue
            if any(data):
                print(f"  report {rid:3d}: {data.hex()}")
        print("-- HIDIOCGINPUT (report ID -> bytes) --")
        for rid in range(0, args.max_report + 1):
            data = t.get_input_report(rid, 32)
            if data and any(data):
                print(f"  report {rid:3d}: {data.hex()}")
        t.close()
    if args.config_sweep:
        print(f"\n== varredura de endereços 0x{P.CONFIG_SIZE:04X}-0x{args.config_sweep:04X} no nó de config ==")
        m = Mouse.open(args.device)
        try:
            addr = P.CONFIG_SIZE
            while addr < args.config_sweep:
                try:
                    data = m.read(addr, 8)
                    print(f"  0x{addr:04X}: {data.hex()}")
                except NoReply:
                    print(f"  0x{addr:04X}: sem resposta")
                addr += 8
        finally:
            m.close()
    print("\nProcure por um byte 0-100 (ou 0-10) que mude quando você carrega o mouse "
          "(cabo conectado vs. só na bateria) — esse é provavelmente o nível de bateria.")
    return 0


def cmd_service(args, _mouse):
    from . import service as S
    return S.main(["--debug"] if args.debug else [])


def cmd_doctor(_args, _mouse):
    print("== systemd --user (m719ctl-battery.service) ==")
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-active", "m719ctl-battery.service"],
            capture_output=True, text=True, timeout=3,
        )
        print(f"  estado: {res.stdout.strip() or res.stderr.strip()}")
    except Exception as e:
        print(f"  erro ao consultar systemd: {e}")

    print("\n== Nós hidraw (25a7:fa7e / 25a7:fab0) ==")
    cands = discover_candidates()
    if not cands:
        print("  nenhum nó encontrado")
    for c in cands:
        ok, err_no = probe_node_open(c.path)
        err_str = "ok (errno=0)" if ok else f"errno={err_no} ({os.strerror(err_no)})"
        print(f"  {c.path}  vid:pid={c.vid:04x}:{c.pid:04x}  tipo={c.connection_type}  config={c.has_config}  open={err_str}")

    print("\n== D-Bus (org.m719ctl.Battery) ==")
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        owned = bus.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
            "NameHasOwner", GLib.Variant("(s)", ("org.m719ctl.Battery",)),
            GLib.VariantType("(b)"), Gio.DBusCallFlags.NONE, 500, None,
        ).unpack()[0]
        print(f"  serviço no bus: {'sim' if owned else 'não'}")
        if owned:
            props = bus.call_sync(
                "org.m719ctl.Battery", "/org/m719ctl/Battery",
                "org.freedesktop.DBus.Properties", "GetAll",
                GLib.Variant("(s)", ("org.m719ctl.Battery",)),
                GLib.VariantType("(a{sv})"), Gio.DBusCallFlags.NONE, 1000, None,
            ).unpack()[0]
            for k, v in props.items():
                print(f"  {k}: {v}")
    except Exception as e:
        print(f"  serviço no bus: não ({e})")

    print("\n== Extensão GNOME Shell ==")
    try:
        ext_res = subprocess.run(
            ["gnome-extensions", "list", "--enabled"],
            capture_output=True, text=True, timeout=3,
        )
        ext_active = "m719ctl-battery@youtbmat.github.io" in ext_res.stdout.splitlines()
        print(f"  extensão ativa: {'sim' if ext_active else 'não'}")
    except Exception as e:
        print(f"  extensão ativa: não ({e})")

    print("\n== Config e cache ==")
    print(f"  config: {C.config_path()} -> {C.load_config()}")
    cached = B.load_cached_status()
    print(f"  cache : {B.cache_path()} -> {cached}")
    return 0


def cmd_gui(args, _mouse):
    try:
        from .gui import main as gui_main
    except (ImportError, ValueError):
        print("erro: GTK3/PyGObject não encontrado. Instale com:\n"
              "  sudo apt install python3-gi gir1.2-gtk-3.0", file=sys.stderr)
        return 2
    return gui_main(args.device, debug=getattr(args, "debug", False))


def cmd_backup(args, mouse):
    print(mouse.backup(args.dir))


def cmd_restore(args, mouse):
    if not args.yes and not mouse.dry_run:
        print("Isto regrava toda a configuração do mouse a partir do backup. Use --yes para confirmar.")
        return 1
    mouse.restore(args.file)
    print("Configuração restaurada.")


def build_parser():
    ap = argparse.ArgumentParser(prog="m719ctl",
                                 description="Configuração do Redragon M719 RGB PRO (Invader Pro) no Linux")
    ap.add_argument("--version", action="version", version=__version__)
    ap.add_argument("--device", help="caminho do hidraw (ex.: /dev/hidraw3); padrão: detectar")
    ap.add_argument("--dry-run", action="store_true",
                    help="só mostra os pacotes que seriam enviados (leituras ainda acontecem)")
    ap.add_argument("--no-backup", action="store_true", help="não salvar backup antes de gravar")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="listar nós hidraw do mouse").set_defaults(fn=cmd_list, needs_mouse=False)

    s = sub.add_parser("dump", help="ler e decodificar a configuração (somente leitura)")
    s.add_argument("--save", metavar="ARQUIVO", help="salvar os bytes brutos")
    s.set_defaults(fn=cmd_dump)

    s = sub.add_parser("raw-read", help="ler bytes crus de um endereço (depuração)")
    s.add_argument("addr")
    s.add_argument("length", type=int)
    s.set_defaults(fn=cmd_raw_read)

    s = sub.add_parser("led", help="efeito de LED principal")
    s.add_argument("effect", choices=sorted(P.EFFECTS))
    s.add_argument("--color", type=_rgb, default=(255, 0, 0), metavar="RRGGBB")
    s.add_argument("--speed", type=int, default=5, choices=range(1, 11), metavar="1-10")
    s.add_argument("--brightness", type=int, default=10, choices=range(1, 11), metavar="1-10")
    s.set_defaults(fn=cmd_led)

    s = sub.add_parser("dpi", help="definir os 5 estágios de DPI")
    s.add_argument("stages", type=int, nargs=P.DPI_STAGES, metavar="DPI")
    s.set_defaults(fn=cmd_dpi)

    s = sub.add_parser("dpi-colors", help="cor do LED de cada estágio de DPI")
    s.add_argument("colors", type=_rgb, nargs=P.DPI_STAGES, metavar="RRGGBB")
    s.set_defaults(fn=cmd_dpi_colors)

    s = sub.add_parser("polling", help="polling rate USB")
    s.add_argument("hz", type=int, choices=sorted(P.POLLING_RATES))
    s.set_defaults(fn=cmd_polling)

    s = sub.add_parser("dpi-effect", help="LED indicador do DPI (off, on = mantém o modo atual, 1, 2)")
    s.add_argument("state", choices=["off", "on", "1", "2"])
    s.set_defaults(fn=cmd_dpi_effect)

    s = sub.add_parser("battery", help="ler nível e status de bateria (25a7:fa7e/fab0)")
    s.add_argument("--json", action="store_true", help="saída em JSON")
    s.add_argument("--watch", type=float, metavar="SEGUNDOS",
                   help="atualizar periodicamente e registrar em CSV")
    s.add_argument("--raw", action="store_true", help="mostrar hex bruto com timestamp")
    s.add_argument("--csv", metavar="ARQUIVO", help="salvar amostras em CSV (padrão no --watch)")
    s.add_argument("--no-csv", action="store_true", help="não salvar CSV ao usar --watch")
    s.add_argument("--probe", action="store_true",
                   help="envia 08 04 ... 49 e valida resposta 09 04")
    s.add_argument("--probe-connect", action="store_true",
                   help="envia 08 03 ... 4A (GetConnectStatus) e valida resposta 09 03")
    s.add_argument("--refresh", action="store_true",
                   help="experimental: reenvia os mesmos bytes antes de reler")
    s.set_defaults(fn=cmd_battery, needs_mouse=False)

    sub.add_parser("buttons", help="mostrar a ação de cada botão").set_defaults(fn=cmd_buttons)

    s = sub.add_parser("button", help="mudar a ação de um botão (o resto da tabela é preservado)")
    s.add_argument("index", type=int, help="índice 0-15 (veja `buttons`)")
    s.add_argument("action", type=_parse_action, metavar="AÇÃO")
    s.set_defaults(fn=cmd_button)

    g = sub.add_parser("gui", help="abrir a interface gráfica")
    g.add_argument("--debug", action="store_true", help="log detalhado de descoberta e tema")
    g.set_defaults(fn=cmd_gui, needs_mouse=False)

    s = sub.add_parser("service", help="executar o serviço D-Bus de bateria")
    s.add_argument("--debug", action="store_true", help="log detalhado em foreground")
    s.set_defaults(fn=cmd_service, needs_mouse=False)

    sub.add_parser("doctor", help="diagnosticar serviço, nós hidraw e D-Bus").set_defaults(fn=cmd_doctor, needs_mouse=False)

    s = sub.add_parser("probe", help="diagnóstico somente leitura para achar dados não mapeados (ex.: bateria)")
    s.add_argument("--max-report", type=int, default=20, help="maior Report ID a tentar (padrão 20)")
    s.add_argument("--config-sweep", type=lambda x: int(x, 0), default=0, metavar="0xNNNN",
                   help="também varrer endereços de config até este valor (ex.: 0x200)")
    s.set_defaults(fn=cmd_probe, needs_mouse=False)

    s = sub.add_parser("backup", help="salvar a configuração atual")
    s.add_argument("--dir")
    s.set_defaults(fn=cmd_backup)

    s = sub.add_parser("restore", help="restaurar um backup")
    s.add_argument("file")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=cmd_restore)
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    mouse = None
    try:
        if getattr(args, "needs_mouse", True):
            mouse = Mouse.open(args.device, args.dry_run, log=print)
        rc = args.fn(args, mouse)
        return rc or 0
    except (MouseError, ValueError, OSError) as e:
        print(f"erro: {e}", file=sys.stderr)
        return 2
    finally:
        if mouse:
            mouse.close()


if __name__ == "__main__":
    sys.exit(main())
