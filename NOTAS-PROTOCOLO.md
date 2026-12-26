# Notas do protocolo — Redragon M719 RGB PRO (Invader Pro)

Fonte: análise estática do `Redragon_M719RGB-PRO_Setup_v3_1_20230519.exe` (instalador
Inno Setup 5.3.3, aberto com `innoextract` sem executar nada). Endereços abaixo são VAs do
`OemDrv.exe` (imagem base 0x400000). O mapa de memória e a decodificação foram **conferidos num dump real** (v0.1); as escritas ainda não.

## Dispositivo (Cfg.ini)
- VID `0x25A7` (Compx). PID `0xFAB0` e PID2 `0xFA7E` (um é o mouse, o outro o dongle 2.4G).
- Sensor `0x3325` (PixArt PMW3325). 5 estágios de DPI. Logo LED desabilitado (`ShowLogoEffect=0`).

## Transporte
- `Lowerdev.dll` é só um wrapper de `hid.dll`: `SetFeature` → `HidD_SetFeature`,
  `GetInputReport` → `HidD_GetInputReport`.
- `SendFeature` (0x443EA0): monta `[08] + 15 bytes + checksum` = 17 bytes, envia com até 3
  tentativas (pausa 100 ms).
- Checksum (0x443000): `0x55 - soma(16 primeiros bytes)`.
- Uma thread (0x4428E0) faz `GetInputReport` em loop com Report ID **9** (17 bytes) e
  enfileira as respostas; `0x4427D0(op, out)` espera até ~1 s por uma resposta cujo opcode
  bate. No Linux: `read()` da interrupt IN **ou** `HIDIOCGINPUT` — o código tenta os dois.

## Pacotes
```
08 <op> 00 <addr_hi> <addr_lo> <len> <dados ≤10> <pad> <cksum>
op 07 escrita (0x4435D0) · op 08 leitura (0x4438F0) · op 04 commit (0x4434E0)
```
Escritas são fatiadas em pedaços de 10 bytes, ou 8 nas tabelas de 4 bytes/registro (8+8+4).
Cada registro (dados + 1 byte) também fecha em 0x55.

## Mapa de memória (chamadores de WriteMem)
| Endereço | Conteúdo | Evidência |
|---|---|---|
| 0x00 | polling: `[cód][cksum]`, 1000→1, 500→2, 250→4, 125→8 | 0x40C154–0x40C183 (o 4 é inferido do jump table) |
| 0x0C | 5×`[X][Y][flag][cksum]` (DPI) | 0x443B60 |
| 0x2C | 5×`[R][G][B][cksum]` (cor por estágio) | 0x443A30 |
| 0x4C/4E/50 | DPI effect, 3 registros de 2 bytes | 0x40C0B8 |
| 0x54/0x58 | logo effect (desabilitado no M719) | 0x40BEDD / 0x40C006 |
| 0x60 | 16×`[tipo][p1][p2][cksum]` (botões) | 0x443D70 |
| 0xA0 | LED: `[efeito][R][G][B][vel][brilho][cksum]` | 0x40BDF3 |

## DPI do sensor 0x3325 (0x43A1E0, init em 0x439F2C)
Lista exata (sem interpolação): 49 valores 200…5000 (passo 100) com os códigos da tabela em
0x5CD418 (`4,6,8,11,13,…,113,115`, ≈ +2,33 por 100 DPI). Acima de 5000 o app usa o código de
**DPI/2** e põe `flag=1` no 3º byte. O flag vem só do eixo X (um por registro). Faixa alta:
6000…10000 (passo 1000) por padrão, ou 5200…10000 (passo 200) se uma opção global estiver
ligada — os dois casos usam o mesmo mapeamento, por isso a CLI aceita passo de 200.

## LED
- Códigos confirmados: Streaming `0x00`, Breathing `0x01`, Steady `0x02`, Off `0x04`.
- Off: o app lê o registro atual, troca o 1º byte por 4 e regrava (preserva cor/vel/brilho).
- Velocidade (níveis 1–10 → byte): steady/breathing `255,230,210,190,170,150,130,110,70,40`;
  streaming `45,40,35,30,25,19,15,10,5,3`. Brilho: `25,50,…,225,255`.
- **Neon** aparece no `text.xml`, mas o código não foi fechado (branch `modo>=5` usa o
  próprio valor do modo). Não é escrito.

## Não usado
- Handshake com bytes aleatórios (0x4431B0, cmd 1) e cmds 2/3: não são necessários para
  ler/gravar configuração no protocolo da mesma família (validado por outro projeto no M711 Pro).
- Registro 0x02 (2 bytes: contagem de algo) e macros em `(n+8)*32`: não decodificados.

## Confirmado no dump real do mouse (dongle 2.4G, fa7e)
- Todos os registros fecham em 0x55. DPI lido: 500, 1000, 2400, 3000, 10000 (código 0x37 = 2400
  confirma a tabela do sensor), polling 1000 Hz, LED streaming #ff0000 vel 19 (nível 6) brilho 255.
- **DPI effect (0x4C)**: o primeiro registro é o **modo** (0 = off; o mouse veio com 2), 0x4E =
  brilho (0x80), 0x50 = velocidade (3). O v0.1 tratava só o valor 1 como "ligado" (bug corrigido).
- **Botões** (registros 0x60+4·i): 0 = 01 01 esquerdo · 1 = 01 02 direito · 2 = 01 04 meio ·
  3 = 01 08 voltar · 4 = 01 10 avançar · 6 = tipo 09 (troca de perfil, inferido de
  `ProSwKeyIndex=7`) · 8 = 04 28 03 disparo (vel 40, 3 cliques; texto do app: "Speed 3-255,
  Times 0-3") · 10 = 02 02 DPI+ · 11 = 02 03 DPI−. Índices 5, 7, 9 e 12–15 vazios.
  Índices ↔ K1..K10 do Cfg.ini seguem `último campo − 1` (K1→0 … K6→8, K7→10, K8→11).
- Registros não decodificados, preservados: 0x40–0x4B (3 cores: FF8000, FF7D7D, 7D7DFF) e
  0x54–0x5F (logo effect, desabilitado no M719).

## Bateria (Report ID 6, fora do mapa 0x00-0xA7)
Descoberto por sondagem no hardware real (dongle 2.4G), não pela análise estática do
`OemDrv.exe` (a rotina que formata "%d%%" na interface é um helper genérico de barra de
progresso reaproveitado, não deu pra rastrear estaticamente até a leitura de bateria).

`HIDIOCGFEATURE` com Report ID 6 devolve 9 bytes, iguais nas duas interfaces do dongle
(fa7e) e também na interface com fio (fab0):
```
com fio:    06 00 00 00 00 00 c4 8b a3
sem fio:    06 00 02 64 64 64 c4 8b a3   (0x64 = 100, bateria cheia)
```
Layout: `[06][00][status][pct][pct2][pct3][xx][xx][xx]`
- `status`: `0x00` = com fio (carregando/conectado), `0x02` = sem fio, na bateria.
- Uso o primeiro dos três bytes seguintes (`pct`) como o percentual (0-100).
- **Confirmado pelo usuário**: o app oficial só atualiza esse indicador em passos de 10%.
  Mesmo assim, depois de uso real prolongado o valor continuou travado em 100 — não caiu
  nem um degrau. Não achei ninguém documentando esse chip especificamente (nem o
  open-m711pro, do mesmo fabricante Compx, implementa leitura de bateria).
  Hipótese confirmada por testes em tempo real (escuta de interrupt IN): o mouse **não faz push** de relatórios de bateria de forma espontânea. A leitura depende estritamente de `GetFeature` (Report ID 6), e o firmware mantém um valor em **cache** de longa duração (só atualizado periodicamente pelo próprio firmware ou ao reconectar/acordar), o que explica o valor parecer congelado por longos períodos. O app oficial no Windows compartilha exatamente desse comportamento.
  `m719ctl battery --refresh` tenta forçar releitura. Os últimos 3 bytes (`c4 8b a3`) seguem inalterados em todos os testes.
