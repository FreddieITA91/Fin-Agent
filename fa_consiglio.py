"""Consiglio delle AI: una sessione al mese, aperta dal primo ciclo del mese nel repository privato dello stato.
Calendario: un round a settimana il venerdì (round 1, 2, 3), implementazione e collaudo nell'ultima settimana.

La sessione è una cartella consiglio/AAAA-MM-GG/ con:
- fascicolo.json   dati raccolti ed elaborati dal motore (compatti, senza i grafici)
- fascicolo.md     guida al fascicolo e alle fonti (codice pubblico, file di stato)
- STATO.json       a che punto è il dibattito
- r1_<ai>.md, r2_<ai>.md, r3_<ai>.md   i contributi dei partecipanti, round per round
- sintesi.md       la sintesi finale e le modifiche proposte (scritta da Claude Code)

Le regole del dibattito sono in consiglio/ISTRUZIONI.md. Il motore non usa AI: questo modulo prepara
solo i file e legge lo stato per la pagina. Nessuna chiamata a servizi esterni.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from pathlib import Path

PARTECIPANTI = ["claude", "chatgpt"]
ROUND_SCADENZA_ORE = 160  # un round a settimana: se un partecipante salta il suo venerdì, il round si chiude con chi c'è


def _compact_instrument(x):
    tm = x.get("tecnico") or {}
    f = x.get("fondamentali") or {}
    return dict(t=x["t"], nome=x.get("nome"), isin=x.get("isin"), classe=x.get("classe"), gruppo=x.get("gruppo"),
                giudizio=x.get("giudizio"), punteggio=x.get("punteggio"), opportunita=x.get("opportunita"),
                salute=x.get("salute"), adeguatezza=x.get("adeguatezza"), forza_relativa=x.get("forza_relativa"),
                in_portafoglio=x.get("in_portafoglio"), consulente=x.get("consulente"), decisione=x.get("decisione"),
                r1m=tm.get("r1m"), r6m=tm.get("r6m"), r12m=tm.get("r12m"), vol1a=tm.get("vol1a"),
                dd_max_1a=tm.get("dd_max_1a"), dal_massimo=tm.get("dal_massimo"),
                pe_fwd=f.get("pe_fwd"), costo_annuo=f.get("costo_annuo"),
                probabilita_batte_60s=(x.get("probabilita") or {}).get("p_x60"),
                strategia=(x.get("strategia") or {}).get("scelta"))


def _trim(v, n=25):
    if isinstance(v, list):
        return [_trim(x, n) for x in v[:n]]
    if isinstance(v, dict):
        return {k: _trim(x, n) for k, x in v.items() if k not in ("serie", "grafico", "curve", "curva")}
    return v


def risultato_reale(andamento):
    """Il risultato vero del conto, compatto: rendimento dopo commissioni, Tobin, imposte e bollo contro il passivo
    del profilo nello stesso periodo, guadagno dall'inizio sul denaro versato e costi pagati (fa_andamento)."""
    A = andamento or {}
    P = A.get("punti") or []
    if len(P) < 2:
        return None
    f, l = P[0], P[-1]
    yrs = max((date.fromisoformat(l[0]) - date.fromisoformat(f[0])).days / 365.25, 1e-9)
    r = l[3] / f[3] - 1 if f[3] and l[3] else None
    b = l[4] / f[4] - 1 if len(f) > 4 and f[4] and l[4] else None
    ann = lambda x: round((1 + x) ** (1 / yrs) - 1, 4) if x is not None and yrs >= 1 else None
    yearly, prev = {}, None
    for p in P:  # rendimento per anno solare, conto e passivo: dall'ultimo punto dell'anno prima
        y = p[0][:4]
        if y not in yearly:
            yearly[y] = [prev or p, p]
        yearly[y][1] = p
        prev = p
    anni = [dict(anno=y, conto=round(e[3] / s[3] - 1, 4) if s[3] else None,
                 passivo=round(e[4] / s[4] - 1, 4) if len(s) > 4 and s[4] and e[4] else None) for y, (s, e) in sorted(yearly.items())]
    return dict(metodo=A.get("metodo"), dal=f[0], al=l[0], rendimento=round(r, 4) if r is not None else None,
                rendimento_annuo=ann(r), passivo=round(b, 4) if b is not None else None, passivo_annuo=ann(b),
                confronto=(A.get("confronto") or {}).get("nome"), per_anno=anni, conto=A.get("conto"),
                titoli_stimati_dalle_operazioni=A.get("stimati"), titoli_esclusi=len(A.get("esclusi") or []),
                nota=("conto = titoli + liquidità al netto di commissioni, Tobin, imposte e bollo; il passivo è al lordo dei "
                      "costi (pochi ordini l'anno). Il rendimento annuo del conto è anche ponderato per i versamenti "
                      "(conto.rendimento_annuo)") if A.get("metodo") == "conto" else "solo titoli, al lordo di costi e imposte")


def fascicolo(data):
    """Tutto ciò che serve per giudicare strategia e risultati, senza grafici e serie storiche."""
    tar = data.get("taratura") or {}
    return dict(
        generato=data.get("generato"), versione_motore=data.get("versione"),
        profilo={k: v for k, v in (data.get("profilo") or {}).items()},
        allocazione_obiettivo=data.get("allocazione_obiettivo"), regime=data.get("regime"),
        macro=[{k: v for k, v in m.items() if k != "serie"} for m in data.get("macro") or []],
        portafoglio=data.get("portafoglio"), consulente=data.get("consulente"),
        allerte=data.get("allerte"), novita=data.get("novita"),
        studio_impostazioni=data.get("studio_attivo"),
        taratura=_trim({k: v for k, v in tar.items() if k not in ("combinazioni",)}, 40),
        scelta_automatica=(((data.get("consulente") or {}).get("parametri")) or {}).get("scelta"),
        verifica_giudizi=data.get("verifica"), collaudo_forza_relativa=data.get("collaudo"),
        strumenti=[_compact_instrument(x) for x in data.get("strumenti") or []],
        scanner=_trim(data.get("scanner"), 20),
        notizie=(data.get("notizie") or [])[:30], fonti=data.get("fonti"), gap=data.get("gap"),
        scheda_fiscale=data.get("fisco"),
        risultato_reale=risultato_reale(data.get("andamento")),
        educazione_appunti=(data.get("educazione") or {}).get("appunti"),
        giornata=_giornata(data.get("giornata")),
    )


def _giornata(g):
    """Cicli del mattino e della sera: ultimo rapporto, bilancio e stato della ricalibrazione automatica dei pesi."""
    if not g:
        return None
    out = {k: g.get(k) for k in ("ultima", "pesi_in_uso") if g.get(k) is not None}
    if g.get("pesi"):
        out["ricalibrazione"] = {k: v for k, v in g["pesi"].items() if k != "storia"}
    for k in ("mattina", "sera"):
        if g.get(k):
            out[k] = _trim(g[k], 12)
    return out


GUIDA = """# Fascicolo della sessione {sessione}

Generato dal ciclo del {generato}. Il motore FinAgent non usa AI: tutto ciò che trovi qui è calcolato con regole.

## Dove guardare
- `fascicolo.json` (questa cartella): profilo, regime, portafoglio, consulente (modello, piano, tasse, controllo
  del rischio, parametri in uso), studio delle impostazioni e ipotesi già collaudate, taratura, verifica dei
  giudizi passati, collaudo della forza relativa, {n} strumenti con giudizi e dati tecnici, scanner, notizie,
  `scheda_fiscale` (zainetto con scadenze, realizzato per anno e regime, natura fiscale delle posizioni) e
  `risultato_reale` (rendimento del conto dopo tutti i costi contro il passivo, per anno, costi pagati) e
  `giornata` (rapporto del mattino, bilancio della sera, ricalibrazione automatica dei pesi del giudizio).
- Codice del motore (pubblico): repository `FreddieITA91/Fin-Agent`, in particolare `fa_advisor.py` (consulente,
  piano, tasse), `fa_backtest.py` (collaudo e taratura), `fa_analysis.py`/`fa_decision.py` (giudizi),
  `fa_scanner.py`, `README.md`, `studi/`.
- Stato privato (questo repository): `config/` (profilo, portafoglio, prezzi medi), `taratura/fa_tuning.json`,
  `storico/` (registro dei giudizi e confronto con il ciclo precedente), sessioni precedenti in `consiglio/`.

## Numeri chiave di oggi
{chiave}
"""


def _key_numbers(data):
    C = data.get("consulente") or {}
    P = data.get("portafoglio") or {}
    S = data.get("studio_attivo") or {}
    par = C.get("parametri") or {}
    lines = [f"- Capitale {C.get('capitale')} €, regime {((data.get('regime') or {}).get('etichetta'))}.",
             f"- Parametri in uso: {json.dumps({k: v for k, v in par.items() if k != 'fonte'}, ensure_ascii=False)}",
             f"- Fonte dei parametri: {par.get('fonte')}",
             f"- Portafoglio: valore {P.get('totale')} €, risultato {P.get('risultato')} € sul costo {P.get('costo')} €.",
             f"- Piano: {(C.get('piano') or {}).get('ordini')} ordini, tasse {((C.get('piano') or {}).get('fisco') or {}).get('imposte_con_compensazione')} €."]
    if S.get("passivo"):
        lines.append(f"- Passivo (obiettivo {S.get('obiettivo')}): {S['passivo']}")
    R = risultato_reale(data.get("andamento"))
    if R and R.get("rendimento") is not None:
        pas = f", passivo {R['passivo']:+.1%}" if R.get("passivo") is not None else ""
        lines.append(f"- Risultato reale ({R['metodo']}) dal {R['dal']}: {R['rendimento']:+.1%}{pas}.")
        K = R.get("conto") or {}
        if K:
            c = K.get("costi") or {}
            paid = sum(float(c.get(k) or 0) for k in ("commissioni", "tobin", "imposte_vendite", "ricalcoli_imposte", "imposte_proventi", "bollo"))
            xr = K.get("rendimento_annuo")
            lines.append(f"- Dall'inizio: guadagno {K.get('guadagno')} € su {K.get('versato')} € versati"
                         + (f", {xr:+.1%} l'anno sul denaro versato" if xr is not None else "")
                         + f"; costi pagati {paid:.0f} € (commissioni {c.get('commissioni')} €).")
    F = data.get("fisco") or {}
    if F:
        lines.append(f"- Zainetto: {F.get('zainetto_totale')} € ({F.get('zainetto_fonte') or 'nessuna fonte'}), "
                     + ", ".join(f"{z['importo']} € del {z['anno']} entro il {z['scade']}" for z in F.get("zainetto") or [])
                     + f"; usabile solo con plusvalenze di azioni, ETC, obbligazioni e titoli di Stato (non ETF).")
    return "\n".join(lines)


def maybe_open(state: Path, data, today: date | None = None, force=False):
    """Apre una sessione se nel mese di oggi non ce n'è ancora una (o se force). Restituisce il nome o None."""
    today = today or date.today()
    root = state / "consiglio"
    sessions = sorted(p.name for p in root.glob("20??-??-??") if p.is_dir()) if root.exists() else []
    if sessions and not force:
        if sessions[-1][:7] == today.isoformat()[:7]:
            return None
    name = today.isoformat()
    d = root / name
    if d.exists():
        return None
    d.mkdir(parents=True)
    fas = fascicolo(data)
    (d / "fascicolo.json").write_text(json.dumps(fas, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (d / "fascicolo.md").write_text(GUIDA.format(sessione=name, generato=data.get("generato"), n=len(fas["strumenti"]),
                                                  chiave=_key_numbers(data)), encoding="utf-8")
    now = datetime.now(timezone.utc).isoformat(timespec="minutes")
    st = dict(sessione=name, aperta=now, round=1, round_aperto=now, partecipanti=PARTECIPANTI,
              scadenza_round_ore=ROUND_SCADENZA_ORE, fase="dibattito", precedente=sessions[-1] if sessions else None)
    (d / "STATO.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    return name


def proposals(text):
    """Proposte dal blocco YAML di un contributo (lettura semplice, compresi i valori scritti su più righe)."""
    import re
    m = re.search(r"```yaml\s*\n(.*?)```", text or "", re.S)
    out, cur, key, base = [], None, None, 0
    for line in (m.group(1) if m else "").splitlines():
        k = re.match(r"(\s*-\s+)id:\s*(.*)", line)
        if k:
            cur, key, base = dict(id=k.group(2).strip().strip("'\"")), None, len(k.group(1))
            out.append(cur)
            continue
        if cur is None or not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        kv = re.match(r"\s*([a-z_]+):\s*(.*)", line)
        if indent > base and key:  # continuazione del valore precedente
            cur[key] = (cur[key] + " " + line.strip()).strip()
        elif kv:
            key = kv.group(1) if kv.group(1) not in cur else None
            if key:
                v = kv.group(2).strip()
                cur[key] = "" if re.fullmatch(r"[|>][+-]?", v) else v
    for c in out:
        for k in c.keys() - {"id"}:
            c[k] = c[k].strip().strip("'\"")[:1500 if k == "posizione_altri" else 400]
    return out


def piano_corrente(data) -> dict:
    """Le decisioni del motore di oggi, strumento per strumento, per la valutazione del consiglio
    (storico/piano_corrente.json nello stato privato, riscritto a ogni ciclo): modello con pesi e azioni, posizioni fuori
    modello (vendite, sostituzioni, tenute), ordini del piano in fasi e i migliori candidati scartati (opportunità)."""
    C = data.get("consulente") or {}
    Q = C.get("piano") or {}
    k = lambda x, ks: {f: x.get(f) for f in ks if x.get(f) is not None}
    return dict(
        generato=data.get("generato"), capitale=C.get("capitale"), regime=(data.get("regime") or {}).get("etichetta"),
        parametri={a: b for a, b in (C.get("parametri") or {}).items() if a != "scelta"},
        revisione=C.get("revisione"),
        modello=[k(p, ("t", "nome", "ruolo", "classe", "settore", "peso", "importo", "attuale", "differenza", "azione",
                       "giudizio", "punteggio", "motivo", "perche")) for p in C.get("portafoglio") or []],
        fuori_modello=[k(o, ("t", "nome", "valore", "giudizio", "punteggio", "azione", "motivo", "sostituto",
                             "punteggio_sostituto", "r12", "r12_confronto")) for o in C.get("fuori_modello") or []],
        ordini=[dict(fase=f.get("fase"), quando=f.get("quando"), **k(o, ("tipo", "t", "nome", "importo", "motivo", "plusvalenza", "imposta")))
                for f in Q.get("fasi") or [] for o in f.get("ordini") or []],
        fisco={a: (Q.get("fisco") or {}).get(a) for a in ("imposte_con_compensazione", "raccolta", "realizzo", "minusvalenze_residue")},
        opportunita=[k(x, ("t", "nome", "punteggio", "giudizio", "motivo")) for x in (C.get("scartati") or [])[:15]],
    )


def _session(d: Path):
    try:
        st = json.loads((d / "STATO.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        st = {}
    contributi = {}
    for f in sorted(d.glob("r[123]_*.md")):
        r, who = f.stem.split("_", 1)
        txt = f.read_text(encoding="utf-8")
        contributi.setdefault(r[1], {})[who] = dict(testo=txt[:30000], proposte=proposals(txt))
    sint = d / "sintesi.md"
    try:
        val = json.loads((d / "valutazione.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        val = None
    return dict(sessione=d.name, stato=st, contributi=contributi, valutazione=val,
                sintesi=sint.read_text(encoding="utf-8")[:30000] if sint.exists() else None)


PR_RE = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")


def pr_della_sessione(d: Path) -> list:
    """Pull request citate da una sessione: STATO.json, esiti.json e sintesi.md (anche quelle aperte dopo il passo finale)."""
    testi = []
    for f in ("STATO.json", "esiti.json", "sintesi.md"):
        try:
            testi.append((d / f).read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
    seen = {}
    for t in testi:
        for repo, n in PR_RE.findall(t):
            seen.setdefault(f"https://github.com/{repo}/pull/{n}", None)
    return list(seen)


def stato_pr(urls, token=None, timeout=15) -> dict:
    """Stato attuale delle pull request dall'API di GitHub: unita (con data), aperta, chiusa senza unire.
    Senza rete o senza permesso la voce manca: la pagina mostra allora solo il link."""
    import urllib.request
    out = {}
    for u in urls:
        m = PR_RE.match(u)
        if not m:
            continue
        req = urllib.request.Request(f"https://api.github.com/repos/{m.group(1)}/pulls/{m.group(2)}",
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": "fin-agent",
                                              **({"Authorization": f"Bearer {token}"} if token else {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                p = json.loads(r.read().decode("utf-8"))
        except Exception:  # noqa: BLE001 - repository privato, limite di richieste, rete assente
            continue
        stato = "unita" if p.get("merged_at") else "aperta" if p.get("state") == "open" else "chiusa"
        out[u] = dict(numero=p.get("number"), titolo=p.get("title"), stato=stato,
                      data=(p.get("merged_at") or p.get("closed_at") or p.get("created_at") or "")[:10])
    return out


def summary(state: Path, pr_token=None, leggi_pr=None):
    """Ultime sessioni per la pagina (la più recente per prima): stato, contributi round per round, sintesi,
    e lo stato attuale delle pull request di ogni sessione (implementazioni)."""
    root = state / "consiglio"
    sessions = sorted((p for p in root.glob("20??-??-??") if p.is_dir()), reverse=True) if root.exists() else []
    if not sessions:
        return None
    import os
    if leggi_pr is None:
        leggi_pr = os.environ.get("FA_CONSIGLIO_PR", "1") != "0"
    stati = stato_pr([u for d in sessions[:4] for u in pr_della_sessione(d)], pr_token) if leggi_pr else {}
    out = _session(sessions[0])
    out["archivio"] = [_session(d) for d in sessions[1:4]]
    for s, d in zip([out] + out["archivio"], sessions[:4]):
        s["implementazioni"] = [dict(url=u, **stati[u]) if u in stati else dict(url=u) for u in pr_della_sessione(d)]
    out["registro"] = registro(sessions)
    for v in out["registro"]["voci"]:
        st = stati.get(v.get("pr") or "")
        if st:
            v["pr_stato"] = st["stato"]
            if v.get("adottata") is None and st["stato"] != "aperta":  # il titolare ha deciso: unita o respinta
                v["adottata"] = st["stato"] == "unita"
    for a, c in out["registro"]["conti"].items():
        c["adottate"] = sum(1 for v in out["registro"]["voci"] if v["autore"] == a and v["adottata"] is True)
    out["firma"] = _firma(out)
    return out


def registro(sessions):
    """Registro delle proposte di tutte le sessioni con il loro esito (da esiti.json, scritto nel passo finale).

    Serve a misurare quanto rende il consiglio: quante proposte diventano condivise, collaudate, superano le
    quattro prove e vengono adottate dal titolare, per partecipante.
    """
    voci = []
    for d in sorted(sessions):
        s = _session(d)
        fase = (s["stato"] or {}).get("fase")
        try:
            esiti = {e.get("id"): e for e in json.loads((d / "esiti.json").read_text(encoding="utf-8")).get("proposte", [])}
        except (FileNotFoundError, ValueError, AttributeError):
            esiti = {}
        ultime = {}
        for r in sorted(s["contributi"]):
            for c in s["contributi"][r].values():
                for p in c.get("proposte", []):
                    if p.get("id"):
                        ultime[p["id"]] = dict(p, round=int(r))
        for pid, p in ultime.items():
            e = esiti.get(pid, {})
            esito = e.get("esito") or ("in discussione" if fase in ("dibattito", "finale") else "senza esito")
            voci.append(dict(sessione=d.name, id=pid, autore=pid.split("-")[0], titolo=p.get("titolo", pid),
                             tipo=p.get("tipo"), priorita=p.get("priorita"), round=p["round"], esito=esito,
                             condivisa=e.get("condivisa"), collaudata=e.get("collaudata"), pr=e.get("pr"),
                             adottata=e.get("adottata"), nota=e.get("nota")))
    conti = {}
    for v in voci:
        c = conti.setdefault(v["autore"], dict(proposte=0, decise=0, condivise=0, collaudate=0, superate=0, adottate=0))
        c["proposte"] += 1
        c["decise"] += v["esito"] not in ("in discussione", "senza esito")
        c["condivise"] += bool(v["condivisa"])
        c["collaudate"] += bool(v["collaudata"])
        c["superate"] += v["esito"] == "supera"
        c["adottate"] += v["adottata"] is True
    return dict(voci=voci, conti=conti, sessioni=len(sessions))


def _firma(summary_):
    """Impronta del contenuto del consiglio: cambia a ogni contributo, avanzamento di round o sintesi."""
    import hashlib
    raw = json.dumps({k: v for k, v in summary_.items() if k != "firma"}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def refresh_page(state: Path, site: Path, url: str) -> bool:
    """Aggiorna solo il consiglio nella pagina pubblicata, senza rifare il ciclo.

    Scarica data.enc dalla pagina, lo decifra con FA_PAGE_KEY, sostituisce D.consiglio e ripubblica in site/.
    Restituisce False (e non scrive nulla) se il consiglio non è cambiato dall'ultima pubblicazione.
    """
    import gzip
    import os
    import time
    import urllib.request
    import fa_page
    req = urllib.request.Request(url.rstrip("/") + f"/data.enc?t={int(time.time())}",
                                 headers={"User-Agent": "fin-agent-consiglio", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=60) as r:
        blob = json.loads(r.read().decode("utf-8"))
    data = json.loads(gzip.decompress(fa_page.decrypt(blob, os.environ.get("FA_PAGE_KEY", ""))).decode("utf-8"))
    import fa_educazione
    new, edu = summary(state, os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")), fa_educazione.load(state)
    same_k = new is None or (data.get("consiglio") or {}).get("firma") == new["firma"]
    same_e = edu is None or json.dumps(edu, sort_keys=True) == json.dumps(data.get("educazione"), sort_keys=True)
    if same_k and same_e:
        return False
    if not same_k:
        new["aggiornato"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M+00:00")
        data["consiglio"] = new
    if not same_e:
        data["educazione"] = edu
    fa_page.publish(data, site)
    return True


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Aggiorna nella pagina pubblicata solo la sezione del consiglio")
    ap.add_argument("--state", type=Path, required=True)
    ap.add_argument("--site", type=Path, required=True)
    ap.add_argument("--url", required=True, help="indirizzo della pagina GitHub Pages")
    a = ap.parse_args()
    changed = refresh_page(a.state, a.site, a.url)
    print(json.dumps(dict(cambiato=changed)))
