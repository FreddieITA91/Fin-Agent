"""Giornata: rapporto del mattino, bilancio della sera e ricalibrazione automatica dei pesi del punteggio.

Il ciclo gira due volte nei giorni feriali (finagent.yml): la mattina a mercati europei aperti e la sera dopo la
chiusura di Wall Street. Nessuna AI: tutto viene dai dati del ciclo.

- Mattina: mercati e regime, i temi con più attenzione (notizie, movimento, volumi), per i primi temi i titoli
  più forti dell'universo, il confronto con ciò che possiedi e le azioni operative del piano.
- Sera: i migliori e i peggiori della giornata (universo e portafoglio), che punteggio avevano la mattina,
  e il registro dei fattori (storico/fattori.jsonl) che serve alla ricalibrazione.
- Ricalibrazione (storico/pesi_auto.json): misura ogni sera quanto ciascun fattore del punteggio ha anticipato
  i rendimenti delle 20 sedute successive (correlazione di rango tra strumenti, giorno per giorno). Sposta i pesi
  solo se la differenza tra due fattori è statisticamente solida (t > 2, con le sovrapposizioni corrette), al più
  di 0,02 alla settimana e mai oltre ±0,10 dal valore di partenza. Una sola giornata non cambia nulla: il
  rumore di un giorno è molto più grande del segnale.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

ORIZZONTE = 20        # sedute in avanti per misurare un fattore
MIN_DATE = 60         # date con esito maturo prima di toccare i pesi
FINESTRA = 250        # date usate al massimo
PASSO = 0.02          # spostamento massimo per settimana
LIMITE = 0.10         # distanza massima dal valore di partenza
T_MIN = 2.0
FATTORI = ("opportunita", "salute", "forza_relativa", "sentiment")


def fase(now: datetime) -> str:
    """mattina o sera, dall'ora di Roma (anche per un ciclo avviato a mano)."""
    try:
        from zoneinfo import ZoneInfo
        h = now.astimezone(ZoneInfo("Europe/Rome")).hour
    except Exception:  # noqa: BLE001
        h = (now.astimezone(timezone.utc).hour + 1) % 24
    return "sera" if h >= 16 else "mattina"


def _ret(s: dict | None, giorni=1):
    if not s or len(s.get("c") or []) <= giorni:
        return None, None
    c = s["c"]
    a, b = c[-1 - giorni], c[-1]
    return (b / a - 1 if a else None), s["d"][-1]


# ------------------------------------------------------------------ mattina
def mattina(data: dict, results: list) -> dict:
    S = data.get("scanner") or {}
    by = {x["t"]: x for x in results}
    held = {x["t"] for x in results if x.get("in_portafoglio")}
    temi = []
    for th in (S.get("temi") or [])[:3]:
        membri = [m["t"] for m in th.get("titoli") or [] if m["t"] in by]
        for e in (th.get("etf_ue"), th.get("etf")):
            if e in by and e not in membri:
                membri.append(e)
        cand = sorted((by[t] for t in membri), key=lambda x: -(x.get("punteggio") or 0))
        top = [dict(t=x["t"], nome=x["nome"], punteggio=x.get("punteggio"), giudizio=x.get("giudizio"),
                    decisione=x.get("decisione"), posseduto=x["t"] in held, ue=x.get("ue", True)) for x in cand[:3]]
        temi.append(dict(id=th["id"], nome=th["nome"], attenzione=th.get("attenzione"), andamento=th.get("andamento"),
                         r1m=th.get("r1m"), notizie24=th.get("notizie24"), titoli=top,
                         in_portafoglio=[t for t in membri if t in held]))
    Q = ((data.get("consulente") or {}).get("piano") or {})
    f0 = (Q.get("fasi") or [{}])[0] if Q.get("fasi") else {}
    ordini = sorted({o["t"] for o in f0.get("ordini") or []})  # un ordine in più rate conta una volta
    reg = (data.get("regime") or {}).get("etichetta")
    ap = S.get("apertura") or {}
    testo = []
    if reg:
        testo.append(f"Regime {reg.lower()}")
    if temi:
        testo.append("temi: " + ", ".join(t["nome"] for t in temi[:2]))
    testo.append(f"{len(ordini)} ordin{'e' if len(ordini) == 1 else 'i'} nel piano" if ordini else "nessun ordine da fare")
    return dict(fase="mattina", temi=temi, ordini=len(ordini), quando=f0.get("quando"), regime=reg,
                in_breve=(S.get("in_breve") or [])[:4], apertura=bool(ap), testo="; ".join(testo))


# ------------------------------------------------------------------ sera
def sera(data: dict, results: list, series: dict, oggi: str) -> dict:
    by = {x["t"]: x for x in results}
    giorno = []
    for x in results:
        r, d = _ret(series.get(x["t"]))
        if r is None or d != oggi or abs(r) > 0.5:
            continue
        giorno.append(dict(t=x["t"], nome=x["nome"], r=round(r, 5), punteggio=x.get("punteggio"), giudizio=x.get("giudizio"),
                           posseduto=bool(x.get("in_portafoglio"))))
    giorno.sort(key=lambda z: -z["r"])
    P = data.get("portafoglio") or {}
    pos = [dict(t=p["t"], nome=p.get("nome"), eur=round(p.get("var_giorno") or 0, 2)) for p in P.get("posizioni") or []]
    pos.sort(key=lambda z: -z["eur"])
    tot = round(sum(p["eur"] for p in pos), 2) if pos else None
    # i migliori avevano un punteggio più alto dei peggiori? (solo descrittivo: un giorno non dice nulla)
    n = max(1, len(giorno) // 5)
    s_top = _media([z["punteggio"] for z in giorno[:n]])
    s_bot = _media([z["punteggio"] for z in giorno[-n:]])
    testo = (f"Portafoglio {'+' if (tot or 0) >= 0 else ''}{tot:.0f} € oggi" if tot is not None else "Giornata chiusa")
    if pos:
        testo += f"; meglio {pos[0]['t']}, peggio {pos[-1]['t']}"
    return dict(fase="sera", seduta=oggi, strumenti=len(giorno), migliori=giorno[:5], peggiori=giorno[::-1][:5],
                portafoglio=dict(totale=tot, migliori=pos[:3], peggiori=pos[::-1][:3]),
                punteggio_quinto_migliore=s_top, punteggio_quinto_peggiore=s_bot, testo=testo)


def _media(v):
    v = [x for x in v if x is not None]
    return round(sum(v) / len(v), 1) if v else None


# ------------------------------------------------------------------ registro dei fattori e ricalibrazione
def registra_fattori(state: Path, oggi: str, results: list) -> int:
    p = state / "storico" / "fattori.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists() and any(json.loads(l).get("d") == oggi for l in p.read_text().splitlines()[-400:] if l.strip()):
        return 0
    rows = {x["t"]: [x.get(f) for f in FATTORI] for x in results if x.get("punteggio") is not None}
    with p.open("a") as fh:
        fh.write(json.dumps(dict(d=oggi, f=FATTORI, v=rows), separators=(",", ":")) + "\n")
    return len(rows)


def _rank(v):
    o = sorted(range(len(v)), key=lambda i: v[i])
    r = [0.0] * len(v)
    i = 0
    while i < len(o):
        j = i
        while j + 1 < len(o) and v[o[j + 1]] == v[o[i]]:
            j += 1
        for k in range(i, j + 1):
            r[o[k]] = (i + j) / 2
        i = j + 1
    return r


def _spearman(a, b):
    if len(a) < 15:
        return None
    ra, rb = _rank(a), _rank(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    num = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    den = math.sqrt(sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb))
    return num / den if den else None


def ic_storici(state: Path, series: dict) -> dict:
    """Correlazione di rango, data per data, tra ogni fattore e il rendimento delle 20 sedute successive."""
    p = state / "storico" / "fattori.jsonl"
    if not p.exists():
        return {}
    righe = [json.loads(l) for l in p.read_text().splitlines() if l.strip()][-(FINESTRA + ORIZZONTE + 5):]
    idx = {t: {d: i for i, d in enumerate(s.get("d") or [])} for t, s in series.items() if s}
    out = {f: [] for f in FATTORI}
    date = []
    for r in righe:
        fw = {}
        for t in r["v"]:
            s, ix = series.get(t), idx.get(t, {})
            i = ix.get(r["d"])
            if s is None or i is None or i + ORIZZONTE >= len(s["c"]) or not s["c"][i]:
                continue
            fw[t] = s["c"][i + ORIZZONTE] / s["c"][i] - 1
        if len(fw) < 15:
            continue
        date.append(r["d"])
        for k, f in enumerate(r.get("f") or FATTORI):
            if f not in out:
                continue
            xs = [(r["v"][t][k], fw[t]) for t in fw if r["v"][t][k] is not None]
            out[f].append(_spearman([a for a, _ in xs], [b for _, b in xs]) if len(xs) >= 15 else None)
    return dict(date=date[-FINESTRA:], ic={f: v[-FINESTRA:] for f, v in out.items()})


def _t_diff(a, b):
    """t della differenza media tra due serie di IC, con le sovrapposizioni di 20 sedute (n efficace = n/20)."""
    d = [x - y for x, y in zip(a, b) if x is not None and y is not None]
    if len(d) < MIN_DATE:
        return None, None, len(d)
    m = sum(d) / len(d)
    sd = math.sqrt(sum((x - m) ** 2 for x in d) / (len(d) - 1)) or 1e-9
    return m, m / sd * math.sqrt(len(d) / ORIZZONTE), len(d)


def ricalibra(state: Path, series: dict, base: dict, oggi: str) -> dict:
    p = state / "storico" / "pesi_auto.json"
    prima = {}
    if p.exists():
        try:
            prima = json.loads(p.read_text())
        except ValueError:
            prima = {}
    pesi = dict(base, **(prima.get("pesi") or {}))
    S = ic_storici(state, series)
    ic = S.get("ic") or {}
    media = {f: (round(sum(x for x in v if x is not None) / max(1, sum(x is not None for x in v)), 4) if v else None) for f, v in ic.items()}
    ultima = prima.get("modificato")
    settimana = not ultima or (datetime.fromisoformat(oggi) - datetime.fromisoformat(ultima)).days >= 7
    mosse = []

    def sposta(a, b, chiave_a, chiave_b):
        """Trasferisce peso tra due fattori in base a quale ha anticipato meglio i rendimenti; la somma resta uguale."""
        m, t, n = _t_diff(ic.get(a) or [], ic.get(b) or [])
        if t is None or abs(t) < T_MIN or not settimana:
            return dict(coppia=f"{a}/{b}", differenza=m and round(m, 4), t=t and round(t, 2), date=n, mossa=0)
        step = PASSO if t > 0 else -PASSO
        nuovo = max(base[chiave_a] - LIMITE, min(base[chiave_a] + LIMITE, pesi[chiave_a] + step))
        dx = round(nuovo - pesi[chiave_a], 4)
        if dx:
            pesi[chiave_a] = round(pesi[chiave_a] + dx, 4)
            pesi[chiave_b] = round(pesi[chiave_b] - dx, 4)
            mosse.append(f"{chiave_a} {'+' if dx > 0 else ''}{dx:.2f}, {chiave_b} {'+' if -dx > 0 else ''}{-dx:.2f}")
        return dict(coppia=f"{a}/{b}", differenza=round(m, 4), t=round(t, 2), date=n, mossa=dx)

    prove = [sposta("opportunita", "salute", "opportunita", "salute"),
             sposta("forza_relativa", "sentiment", "forza", "sentiment")]
    n_date = len(S.get("date") or [])
    stato = ("in raccolta" if n_date < MIN_DATE else "modificati" if mosse else "confermati")
    out = dict(aggiornato=oggi, modificato=oggi if mosse else ultima, stato=stato, pesi=pesi, base=base,
               date_mature=n_date, servono=MIN_DATE, ic_medio=media, prove=prove, mosse=mosse,
               regola=f"IC di rango a {ORIZZONTE} sedute; si sposta peso solo con t>{T_MIN:g}, al più {PASSO:g} a settimana, "
                     f"mai oltre ±{LIMITE:g} dal valore di partenza",
               storia=((prima.get("storia") or []) + ([dict(d=oggi, mosse=mosse, pesi=pesi)] if mosse else []))[-30:])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    return out


def carica_pesi(state: Path, base: dict) -> dict:
    p = state / "storico" / "pesi_auto.json"
    try:
        w = json.loads(p.read_text()).get("pesi") or {}
    except (OSError, ValueError):
        return dict(base)
    out = dict(base)
    for k, v in w.items():  # solo chiavi note, e mai fuori dai limiti
        if k in base and isinstance(v, (int, float)):
            out[k] = max(base[k] - LIMITE, min(base[k] + LIMITE, float(v)))
    return out
