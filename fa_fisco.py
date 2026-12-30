"""Scheda fiscale: plusvalenze e minusvalenze secondo il fisco italiano, per il tab «Scheda fiscale» e il consiglio.

Regole (persona fisica residente, regime amministrato o dichiarativo):
- azioni, ETC/ETN, certificati e titoli di Stato diretti: plusvalenze e minusvalenze sono **redditi diversi**;
  le plusvalenze si compensano con le minusvalenze dell'anno e dei quattro anni precedenti («zainetto»);
- ETF e fondi (OICR): le plusvalenze sono **redditi di capitale**, tassate per intero e non compensabili;
  le minusvalenze invece sono redditi diversi e vanno nello zainetto;
- aliquota 26%, 12,5% sui titoli di Stato (negli ETF di titoli di Stato la quota agevolata riduce la base imponibile:
  qui si usa il 12,5% come approssimazione per gli ETF governativi);
- imposta di bollo (o IVAFE se il conto è estero in regime dichiarativo): 0,2% l'anno sul valore dei titoli.
Fonti: TUIR art. 44 e 67; The Bull ep. 65 e 330 (vedi studi/approfondimento_the_bull.md, sezione 7).
"""
from __future__ import annotations

from datetime import date, timedelta

ALIQUOTA = 0.26
ALIQUOTA_STATO = 0.125
BOLLO = 0.002
ANNI_ZAINETTO = 4
PESO_STATO = 0.4808  # 12,5 / 26: plus e minus dei titoli di Stato entrano nella compensazione per il 48,08%
REGIME_AMMINISTRATO_DAL = "2025-04-15"  # Trade Republic Italia: migrazione al regime amministrato (MIGRATION nel CSV)


def natura(m: dict | None) -> dict:
    """Natura fiscale di uno strumento dai metadati dell'universo (classe, gruppo, nome, campo opzionale «fisco»)."""
    m = m or {}
    classe, gruppo, nome = m.get("classe") or "", m.get("gruppo") or "", (m.get("nome") or "").lower()
    f = (m.get("fisco") or "").lower()
    if f == "titolo_stato" or classe == "Titolo di Stato":
        return dict(codice="diversi", etichetta="Titolo di Stato: redditi diversi", aliquota=ALIQUOTA_STATO, compensabile=True)
    if f == "etc" or classe == "Azione" or (classe == "Materie prime" and (" etc" in f" {nome}" or "fisico" in nome or "physical" in nome)):
        lab = "Azione: redditi diversi" if classe == "Azione" else "ETC/ETN: redditi diversi"
        return dict(codice="diversi", etichetta=lab, aliquota=ALIQUOTA, compensabile=True)
    if classe == "Cripto":
        return dict(codice="diversi", etichetta="Cripto: redditi diversi (aliquota da verificare)", aliquota=ALIQUOTA, compensabile=True)
    if gruppo == "Obbligazioni governative":
        return dict(codice="capitale", etichetta="ETF di titoli di Stato: redditi di capitale (base ridotta)", aliquota=ALIQUOTA_STATO, compensabile=False)
    return dict(codice="capitale", etichetta="ETF/fondo: redditi di capitale", aliquota=ALIQUOTA, compensabile=False)


def natura_vendita(v: dict, meta_isin: dict) -> dict:
    """Natura fiscale di una vendita del CSV: prima i segnali dell'esportazione (classe del broker, «ETC» nella
    descrizione, emittenti di ETC/ETN britannici o di Jersey), poi i metadati dell'universo."""
    isin, classe, descr = v.get("isin") or "", v.get("classe") or "", (v.get("descrizione") or "").upper()
    if classe == "BOND":
        if isin.startswith("IT"):
            return dict(codice="diversi", etichetta="Titolo di Stato: redditi diversi", aliquota=ALIQUOTA_STATO, compensabile=True)
        return dict(codice="diversi", etichetta="Obbligazione: redditi diversi", aliquota=ALIQUOTA, compensabile=True)
    nome = (v.get("nome") or "").upper()
    if classe == "FUND" and (" ETC" in f" {descr}" or " ETN" in f" {descr}" or isin[:2] in ("GB", "JE")
                             or "PHYSICAL" in nome or "PHYSICAL" in descr):
        return dict(codice="diversi", etichetta="ETC/ETN: redditi diversi", aliquota=ALIQUOTA, compensabile=True)
    if isin in meta_isin:
        return natura(meta_isin[isin])
    if classe == "STOCK":
        return natura(dict(classe="Azione"))
    return natura({})


def zainetto_da_vendite(vendite, meta_isin: dict, today: date, dal: str = REGIME_AMMINISTRATO_DAL, ricalcoli: float = 0.0) -> dict:
    """Zainetto ricostruito dalle vendite del CSV come lo tiene il broker in regime amministrato: le minusvalenze
    (azioni, ETC, obbligazioni, ETF) si accumulano per anno di origine; le plusvalenze compensabili le consumano dalla
    più vecchia; le plusvalenze di ETF sono redditi di capitale e non le toccano; i titoli di Stato pesano il 48,08%.
    Restituisce anche l'imposta che il modello si aspetta, da confrontare con quella trattenuta dal broker."""
    pool, tax, withheld = {}, 0.0, 0.0
    for v in sorted(vendite or [], key=lambda v: v.get("d") or ""):
        if (v.get("d") or "") < dal:
            continue
        n, g, anno = natura_vendita(v, meta_isin), float(v.get("risultato") or 0), int(v["d"][:4])
        for a in [a for a in pool if a + ANNI_ZAINETTO < anno]:
            pool.pop(a)
        if n["compensabile"] and v.get("classe") != "BOND":  # sulle obbligazioni la ritenuta è sul rateo di interessi
            withheld += float(v.get("imposte") or 0)
        if not n["compensabile"] and g > 0:
            continue  # redditi di capitale
        w = PESO_STATO if n["etichetta"].startswith("Titolo di Stato") else 1.0  # non gli ETF governativi
        g *= w
        if g < 0:
            pool[anno] = pool.get(anno, 0.0) - g
            continue
        for a in sorted(pool):
            u = min(pool[a], g)
            pool[a] -= u
            g -= u
        tax += g * ALIQUOTA
    for a in [a for a in pool if a + ANNI_ZAINETTO < today.year]:
        pool.pop(a)
    return dict(minusvalenze=[dict(anno=a, importo=round(v, 2), fonte="operazioni") for a, v in sorted(pool.items()) if v >= 0.01],
                imposta_modello=round(tax, 2), imposta_trattenuta=round(withheld + ricalcoli, 2),
                scarto=round(withheld + ricalcoli - tax, 2), regime_amministrato_dal=dal,
                attendibile=abs(withheld + ricalcoli - tax) <= max(5.0, 0.05 * tax))


def realizzato_da_vendite(vendite, meta_isin: dict, dal: str = REGIME_AMMINISTRATO_DAL) -> list:
    """Realizzato per anno e regime con la natura fiscale di ogni vendita."""
    out = {}
    for v in vendite or []:
        n, g = natura_vendita(v, meta_isin), float(v.get("risultato") or 0)
        key = (int(v["d"][:4]), "amministrato" if v["d"] >= dal else "dichiarativo")
        r = out.setdefault(key, dict(anno=key[0], regime=key[1], plus_diversi=0.0, plus_capitale=0.0, minus=0.0, imposte=0.0, vendite=0))
        r["vendite"] += 1
        r["imposte"] += float(v.get("imposte") or 0)
        if g < 0:
            r["minus"] += -g
        elif n["compensabile"]:
            r["plus_diversi"] += g
        else:
            r["plus_capitale"] += g
    return [{k: round(x, 2) if isinstance(x, float) else x for k, x in r.items()} for _, r in sorted(out.items())]


def dichiarativo(vendite, meta_isin: dict, today: date, dal: str = REGIME_AMMINISTRATO_DAL) -> list:
    """Vendite in regime dichiarativo (prima della migrazione al regime amministrato), anno per anno, come servono
    alla dichiarazione dei redditi.

    - quadro RT, sezione II (26%): tutte le vendite di azioni, ETC e obbligazioni, più le vendite di ETF in perdita
      (le minusvalenze degli ETF sono redditi diversi); corrispettivi, costi, plus e minus;
    - quadro RM: le plusvalenze degli ETF, redditi di capitale tassati per intero (26%), non compensabili;
    - le minusvalenze nette di un anno si portano avanti per quattro anni, solo se dichiarate nell'anno in cui nascono:
      per ogni anno si danno l'imponibile con e senza le perdite degli anni precedenti.
    Scadenza: dichiarazione dei redditi dell'anno dopo (31 ottobre); entro 90 giorni è «tardiva», con sanzione ridotta.
    """
    anni = {}
    for v in vendite or []:
        if (v.get("d") or "") >= dal:
            continue
        n = natura_vendita(v, meta_isin)
        g = float(v.get("risultato") or 0)
        a = anni.setdefault(int(v["d"][:4]), dict(rt=[], rm=[]))
        row = dict(d=v["d"], nome=v.get("nome"), isin=v.get("isin"), quote=v.get("quote"), corrispettivo=v.get("corrispettivo"),
                   costo=v.get("costo"), risultato=round(g, 2), natura=n["etichetta"], aliquota=n["aliquota"])
        (a["rt"] if (n["compensabile"] or g < 0) else a["rm"]).append(row)
    out, riporto = [], []  # riporto: [anno, minusvalenza residua]
    for anno in sorted(anni):
        rt, rm = anni[anno]["rt"], anni[anno]["rm"]
        corr = sum(x["corrispettivo"] or 0 for x in rt) if all(x["corrispettivo"] is not None for x in rt) else None
        costi = sum(x["costo"] or 0 for x in rt) if all(x["costo"] is not None for x in rt) else None
        plus = sum(x["risultato"] for x in rt if x["risultato"] > 0)
        minus = sum(-x["risultato"] for x in rt if x["risultato"] < 0)
        netto = plus - minus
        riporto = [r for r in riporto if r[0] + ANNI_ZAINETTO >= anno]
        pregresse = sum(r[1] for r in riporto)
        usate = min(max(0.0, netto), pregresse)
        if netto > 0:  # si consumano le perdite più vecchie
            resto = usate
            for r in riporto:
                x = min(r[1], resto); r[1] -= x; resto -= x
            riporto = [r for r in riporto if r[1] > 0.005]
        elif netto < 0:
            riporto.append([anno, -netto])
        imp_con = max(0.0, netto - usate)
        rm_plus = sum(x["risultato"] for x in rm)
        scad = date(anno + 1, 10, 31)
        out.append(dict(
            anno=anno, vendite=len(rt) + len(rm), rt=sorted(rt, key=lambda x: x["d"]), rm=sorted(rm, key=lambda x: x["d"]),
            corrispettivi=round(corr, 2) if corr is not None else None, costi=round(costi, 2) if costi is not None else None,
            plusvalenze=round(plus, 2), minusvalenze=round(minus, 2), netto=round(netto, 2),
            minus_pregresse_usate=round(usate, 2), imponibile_con_pregresse=round(imp_con, 2), imposta_con_pregresse=round(imp_con * ALIQUOTA, 2),
            imponibile_senza_pregresse=round(max(0.0, netto), 2), imposta_senza_pregresse=round(max(0.0, netto) * ALIQUOTA, 2),
            minus_da_riportare=round(-netto, 2) if netto < 0 else 0.0,
            rm_plusvalenze_etf=round(rm_plus, 2), rm_imposta=round(rm_plus * ALIQUOTA, 2),
            scadenza=scad.isoformat(), tardiva_entro=(scad + timedelta(days=90)).isoformat(),
            stato="da dichiarare" if today <= scad else "tardiva possibile" if today <= scad + timedelta(days=90) else "scaduta: integrativa o ravvedimento"))
    return out


def zainetto(minusvalenze, today: date):
    """Minusvalenze pregresse ancora utilizzabili, dalla più vecchia, con la scadenza (31/12 del quarto anno dopo)."""
    out = []
    for z in minusvalenze or []:
        imp, anno = float(z.get("importo") or 0), int(z.get("anno") or today.year)
        if imp > 0 and anno + ANNI_ZAINETTO >= today.year:
            out.append(dict(anno=anno, importo=round(imp, 2), scade=f"{anno + ANNI_ZAINETTO}-12-31",
                            giorni=(date(anno + ANNI_ZAINETTO, 12, 31) - today).days))
    return sorted(out, key=lambda z: z["anno"])


def scheda(port, meta, profile, carico=None, piano=None, today: date | None = None):
    """Riepilogo fiscale del portafoglio: latenti per posizione, zainetto, capacità di compensazione, realizzato, bollo."""
    today = today or date.today()
    pos, tot = [], dict(plus_compensabili=0.0, plus_non_compensabili=0.0, minus_latenti=0.0, imposta_latente=0.0)
    for p in (port or {}).get("posizioni", []):
        n = natura(meta.get(p["t"]))
        lat = p.get("risultato") if p.get("costo") else None
        imp = round(max(0.0, lat) * n["aliquota"], 2) if lat is not None else None
        if lat is not None:
            if lat < 0:
                tot["minus_latenti"] += -lat
            elif n["compensabile"]:
                tot["plus_compensabili"] += lat
            else:
                tot["plus_non_compensabili"] += lat
            tot["imposta_latente"] += imp or 0
        giorni = None
        if p.get("data_acquisto"):
            try:
                giorni = (today - date.fromisoformat(str(p["data_acquisto"])[:10])).days
            except ValueError:
                pass
        pos.append(dict(t=p["t"], nome=p.get("nome"), valore=p.get("valore"), costo=p.get("costo"), latente=lat,
                        latente_pct=p.get("risultato_pct"), natura=n["codice"], etichetta=n["etichetta"],
                        aliquota=n["aliquota"], compensabile=n["compensabile"], imposta_latente=imp,
                        dividendi=p.get("dividendi_eur"), giorni=giorni))
    z = zainetto(profile.get("_minusvalenze"), today)
    zt = sum(x["importo"] for x in z)
    usabili = zt + tot["minus_latenti"]
    assorbibili = min(usabili, tot["plus_compensabili"])
    inutilizzate = max(0.0, usabili - tot["plus_compensabili"])
    titoli = sum(p.get("valore") or 0 for p in (port or {}).get("posizioni", []))
    meta_isin = {m["isin"]: m for m in meta.values() if m.get("isin")}
    vendite = (carico or {}).get("vendite")
    if vendite:
        real = realizzato_da_vendite(vendite, meta_isin)
    else:  # carico.json precedente: solo il riepilogo per ISIN
        real = []
        for anno, per in sorted(((carico or {}).get("realizzato") or {}).items()):
            r = dict(anno=int(anno), plus_diversi=0.0, plus_capitale=0.0, minus=0.0, imposte=0.0)
            for isin, v in per.items():
                g = float(v.get("risultato") or 0)
                r["imposte"] += float(v.get("imposte") or 0)
                if g < 0:
                    r["minus"] += -g
                elif natura(meta_isin.get(isin))["compensabile"]:
                    r["plus_diversi"] += g
                else:
                    r["plus_capitale"] += g
            real.append({k: round(v, 2) if isinstance(v, float) else v for k, v in r.items()})
    avvisi = []
    for x in z:
        if x["giorni"] <= 400:
            avvisi.append(f"Minusvalenze del {x['anno']} ({x['importo']:.0f} €) scadono il {x['scade'][8:10]}/{x['scade'][5:7]}/{x['scade'][:4]}: "
                          "si usano solo con plusvalenze di azioni, ETC o titoli di Stato realizzate entro quella data.")
    if inutilizzate > 50 and tot["plus_compensabili"] < usabili:
        avvisi.append(f"{inutilizzate:.0f} € di minusvalenze (zainetto e perdite latenti) non trovano plusvalenze compensabili: "
                      "le plusvalenze degli ETF non le assorbono. Solo azioni, ETC e titoli di Stato diretti possono usarle.")
    if today.month == 12:
        avvisi.append("Fine anno: raccolte di minusvalenze o vendite in guadagno da compensare in quest'anno fiscale vanno fatte "
                      "con qualche seduta di margine: verifica con il broker quale data conta (contratto o regolamento, due giorni dopo).")
    return dict(
        posizioni=sorted(pos, key=lambda x: (x["latente"] is None, -(x["latente"] or 0))),
        totali={k: round(v, 2) for k, v in tot.items()},
        zainetto=z, zainetto_totale=round(zt, 2),
        compensazione=dict(usabili=round(usabili, 2), assorbibili=round(assorbibili, 2),
                           risparmio_potenziale=round(assorbibili * ALIQUOTA, 2), inutilizzate=round(inutilizzate, 2)),
        zainetto_fonte=profile.get("_minusvalenze_fonte") or ("manuale" if z else None),
        zainetto_verifica=profile.get("_zainetto_verifica"),
        bollo_annuo=round(titoli * BOLLO, 2), realizzato=real,
        dichiarativo=dichiarativo(vendite, meta_isin, today) if vendite else [],
        dividendi=round(sum(p.get("dividendi_eur") or 0 for p in (port or {}).get("posizioni", [])), 2),
        piano=piano, avvisi=avvisi, regole_versione="2026-12",
    )
