"""Motore decisionale: giudizio per singolo strumento.

Riceve solo le misure del motore di analisi (fa_analysis) e del motore di confronto (fa_compare) e le
combina con il profilo dell'investitore secondo regole fisse e dichiarate: punteggio, giudizio, motivazioni,
livelli di invalidazione e obiettivo, fascia di prezzo entro cui l'acquisto resta coerente.
Non sceglie quanti e quali strumenti tenere: quello spetta al consulente (fa_advisor).
Non è una consulenza finanziaria personalizzata.
"""
from __future__ import annotations

import math

from fa_analysis import clamp, label_health
from fa_compare import FAMILY, MACRO, BUCKETS, percentiles, calibrate, lookup, backtest, choose_strategy, regime, STRATEGIES  # noqa: F401
from fa_advisor import DEFAULT_PROFILE, target_allocation  # noqa: F401

POSITIVE = {"Compra", "Accumula"}
NEGATIVE = {"Evita", "Vendi", "Alleggerisci"}


# pesi del punteggio: questi sono i valori di partenza. La ricalibrazione della sera (fa_giornata) li sposta di poco,
# solo quando il registro dei fattori lo giustifica; fa_run li carica da storico/pesi_auto.json prima della decisione
PESI_BASE = dict(opportunita=0.42, salute=0.30, adeguatezza=0.28, forza=0.55, sentiment=0.15)
PESI = dict(PESI_BASE)

def regime_adjustment(label, family):
    table = {"Propenso al rischio": {"azionario": 5, "obbligazionario": -2, "monetario": -4, "altro": 1},
             "Neutrale": {},
             "Avverso al rischio": {"azionario": -7, "obbligazionario": 3, "monetario": 5, "altro": 1}}
    return table.get(label, {}).get(family, 0)



def profile_fit(profile, inst, tm, yld):
    """Adeguatezza 0-100 dello strumento a obiettivo, orizzonte e tolleranza al rischio, con motivazioni."""
    notes = []
    if inst["t"] in profile.get("esclusioni", []) or inst["classe"] in profile.get("esclusioni", []):
        return 0.0, ["escluso dal profilo"]
    limit = {"basso": 0.11, "medio": 0.24, "alto": 0.45}.get(profile.get("rischio"), 0.24)
    if inst["classe"] == "Azione":
        # un titolo singolo pesa poco nel portafoglio: la tolleranza vale per il totale, non per la singola riga
        limit *= 1.6
    v = tm["vol1a"]
    fit = 100.0 if v <= limit else max(0.0, 100 - (v - limit) / limit * 100)
    if v > limit:
        notes.append(f"volatilità {100 * v:.0f}% oltre il {100 * limit:.0f}% tollerato per questo tipo di strumento")
    fam = FAMILY.get(inst["classe"], "altro")
    h = profile.get("orizzonte_anni", 5)
    if h < 2 and fam in ("azionario", "altro"):
        fit -= 25
        notes.append("orizzonte breve per uno strumento rischioso")
    elif h >= 7 and fam == "azionario":
        fit += 8
        notes.append("orizzonte lungo adatto all'azionario")
    elif h >= 7 and fam == "monetario":
        fit -= 15
    obj = profile.get("obiettivo", "bilanciato")
    if obj == "reddito":
        if yld and yld >= 3:
            fit += 15
            notes.append(f"rendimento da cedole/dividendi {yld:.1f}%")
        elif fam == "azionario" and (not yld or yld < 1):
            fit -= 10
    elif obj == "crescita" and fam == "azionario":
        fit += 6
    elif obj == "preservazione":
        if fam in ("monetario", "obbligazionario") and v < 0.08:
            fit += 12
        if tm["dd_max_1a"] < -0.25:
            fit -= 15
            notes.append(f"ribasso massimo annuo {100 * tm['dd_max_1a']:.0f}%")
    if not inst.get("ue", True):
        notes.append("ETF USA non acquistabile da investitore retail UE (vedi equivalente UCITS)")
    return clamp(fit), notes


# ------------------------------------------------------------- giudizio

def decide(score, held, weight, max_w, fit, signal_out, eu=True, eu_alt=None, disponibile=True):
    """Restituisce (giudizio, motivo). Le soglie sono fisse e dichiarate nella pagina."""
    if held:
        if fit < 25:
            return ("Vendi" if score < 45 else "Alleggerisci"), "strumento fuori dal profilo di rischio"
        d = "Accumula" if score >= 64 else "Mantieni" if score >= 50 else "Alleggerisci" if score >= 40 else "Vendi"
        why = f"punteggio {score:.0f}"
        if weight is not None and weight > max_w and d in ("Accumula", "Mantieni"):
            if weight > max_w * 1.3:
                d, why = "Alleggerisci", f"peso {weight * 100:.0f}% oltre il limite del {max_w * 100:.0f}% (punteggio {score:.0f})"
            else:
                d, why = "Mantieni", f"peso {weight * 100:.0f}% vicino al limite del {max_w * 100:.0f}%"
        return d, why
    if fit < 35:
        return "Non adatto", "non coerente con obiettivo, orizzonte o rischio del profilo"
    if score >= 66 and signal_out:
        return "Osserva", f"punteggio {score:.0f} ma la strategia scelta è fuori dal mercato"
    if score >= 66:
        if not eu:
            alt = f"; equivalente acquistabile: {eu_alt}" if eu_alt else ""
            return "Osserva", f"punteggio {score:.0f}, ETF USA non acquistabile da investitore retail UE{alt}"
        if not disponibile:
            return "Osserva", f"punteggio {score:.0f}, ma non disponibile su Trade Republic"
        return "Compra", f"punteggio {score:.0f}"
    if score >= 54:
        return "Osserva", f"punteggio {score:.0f}: interessante ma sotto la soglia di acquisto (66)"
    return "Evita", f"punteggio {score:.0f} sotto 54"


def entry_plan(decision, tm, strat):
    if decision not in POSITIVE:
        return None
    if strat and not strat["investita_ora"]:
        return "attendere il segnale della strategia scelta"
    if (tm.get("rsi14") or 50) > 72 or tm["dal_massimo"] > -0.01:
        return "ingresso graduale in 3-4 tranche (prezzo vicino ai massimi)"
    if tm["vol1a"] > 0.35:
        return "ingresso graduale (volatilità elevata)"
    return "ingresso ora o in 2 tranche"


def levels(tm, analyst_target, cal):
    px = tm["prezzo"]
    sigma20 = tm["vol60"] * math.sqrt(20 / 252)
    stop = px * (1 - 2.2 * sigma20)
    if tm["sma200"] and tm["sma200"] < px and tm["sma200"] > stop:
        stop = tm["sma200"] * 0.99
    target = analyst_target
    if not target and cal and cal.get("p90_r60") is not None:
        target = px * (1 + max(cal["p90_r60"] * 0.8, sigma20))
    return dict(invalidazione=round(stop, 4), obiettivo=round(target, 4) if target else None,
                rischio_pct=round(stop / px - 1, 4), potenziale_pct=round(target / px - 1, 4) if target else None)


def buy_range(tm, lv):
    """Fascia di prezzo entro cui l'acquisto resta coerente con il giudizio.

    - limite superiore: non inseguire il prezzo oltre mezza oscillazione mensile tipica sopra l'ultima chiusura,
      né oltre 1,5 oscillazioni mensili sopra la media a 50 sedute (prezzo troppo esteso); per i titoli con un
      prezzo obiettivo degli analisti, anche il prezzo oltre il quale il potenziale scende sotto il rischio
      fino al livello di invalidazione (rapporto 1:1);
    - limite inferiore: sotto, il prezzo si avvicina al livello di invalidazione e il quadro va rivisto.
    """
    px, stop = tm["prezzo"], lv["invalidazione"]
    s20 = tm["vol60"] * math.sqrt(20 / 252)
    hi = px * (1 + max(0.5 * s20, 0.003))
    vincolo = "mezza oscillazione mensile sopra l'ultima chiusura"
    if tm.get("sma50") and tm["vol1a"] > 0.08:  # per strumenti quasi privi di oscillazioni l'estensione non conta
        ext = tm["sma50"] * (1 + 1.5 * s20)
        if ext < hi:
            hi, vincolo = ext, "prezzo troppo esteso sopra la media a 50 sedute"
    if lv.get("obiettivo_analisti") and lv["obiettivo_analisti"] > stop:
        rr = (lv["obiettivo_analisti"] + stop) / 2
        if rr < hi:
            hi, vincolo = rr, "oltre, il potenziale fino al prezzo obiettivo degli analisti è inferiore al rischio"
    lo = min(max(stop + 0.35 * (px - stop), px * (1 - 1.5 * s20)), px * 0.995)
    return dict(da=round(lo, 4), a=round(hi, 4), prezzo=px, vincolo=vincolo, dentro=lo <= px <= hi * 1.002,
                invalidazione=stop)


def reasons(m, tm, r, fs, strat, reg, radj, lv):
    pro, contro = [], []

    def add(cond, good, bad):
        if cond is None:
            return
        (pro if cond else contro).append(good if cond else bad)
    dev = tm["prezzo"] / tm["sma200"] - 1 if tm["sma200"] else None
    if dev is not None:
        add(dev > 0, f"Trend positivo: {pct(dev)} sopra la media a 200 sedute",
            f"Trend negativo: {pct(dev)} rispetto alla media a 200 sedute")
    if tm["r12m"] is not None and abs(tm["r12m"]) > 0.03:
        add(tm["r12m"] > 0, f"Rendimento a 12 mesi {pct(tm['r12m'])}", f"Rendimento a 12 mesi {pct(tm['r12m'])}")
    if r["rel6"] is not None and abs(r["rel6"]) > 0.03:
        add(r["rel6"] > 0, f"Batte il suo benchmark di {pct(r['rel6'])} in 6 mesi",
            f"Resta indietro rispetto al benchmark di {pct(r['rel6'])} in 6 mesi")
    if fs.get("valutazione") is not None:
        v = fs["valutazione"]
        if v >= 65:
            pro.append(f"Multipli più bassi del {v:.0f}% dei confronti (settore o universo)")
        elif v <= 30:
            contro.append(f"Multipli più alti del {100 - v:.0f}% dei confronti: valutazione impegnativa")
    if fs.get("qualita") is not None:
        if fs["qualita"] >= 65:
            pro.append("Redditività e solidità di bilancio sopra la media")
        elif fs["qualita"] <= 30:
            contro.append("Redditività o solidità di bilancio sotto la media")
    if fs.get("crescita") is not None:
        if fs["crescita"] >= 65:
            pro.append("Ricavi e utili in crescita più della media")
        elif fs["crescita"] <= 30:
            contro.append("Crescita di ricavi e utili debole")
    up = fs.get("potenziale_analisti")
    if up is not None:
        add(up > 0.08, f"Prezzo obiettivo medio degli analisti {pct(up)} sopra il prezzo",
            f"Prezzo obiettivo medio degli analisti {pct(up)} rispetto al prezzo")
    if r["carry"] is not None and r["carry"] >= 65:
        pro.append(f"Rendimento distribuito tra i più alti della categoria ({r['q'].get('dividendYield', 0):.1f}%)")
    if len(r["news"]) >= 3 and abs(r["sent"] - 50) >= 10:
        add(r["sent"] > 50, f"Tono delle notizie recenti favorevole ({len(r['news'])} titoli)",
            f"Tono delle notizie recenti sfavorevole ({len(r['news'])} titoli)")
    if strat:
        add(strat["investita_ora"], f"La strategia più adatta ({strat['scelta']}) è investita",
            f"La strategia più adatta ({strat['scelta']}) è fuori dal mercato")
    if radj:
        add(radj > 0, f"Il regime di mercato ({reg['etichetta'].lower()}) favorisce questa classe",
            f"Il regime di mercato ({reg['etichetta'].lower()}) penalizza questa classe")
    return pro, contro


def risk_flags(tm, r, fs, q):
    out = []
    if tm["vol1a"] > 0.35:
        out.append(f"Volatilità elevata: {tm['vol1a'] * 100:.0f}% annuo")
    if tm["dd_max_1a"] < -0.25:
        out.append(f"Ribasso massimo nell'ultimo anno {pct(tm['dd_max_1a'], 0)}")
    if tm["rsi14"] is not None and tm["rsi14"] > 75:
        out.append(f"Ipercomprato nel breve (RSI {tm['rsi14']:.0f})")
    if tm["rsi14"] is not None and tm["rsi14"] < 25:
        out.append(f"Ipervenduto nel breve (RSI {tm['rsi14']:.0f}): possibili movimenti bruschi")
    if r["earn"] is not None and 0 <= r["earn"] <= 10:
        out.append(f"Trimestrale tra {r['earn']:.0f} giorni")
    if (r["f"].get("debtToEquity") or 0) > 200:
        out.append(f"Debito elevato (debito/patrimonio {r['f']['debtToEquity']:.0f}%)")
    if r["nneg"] >= 3:
        out.append(f"{r['nneg']} segnali negativi nei titoli delle notizie recenti")
    return out




def pct(x, d=1):
    return f"{x * 100:+.{d}f}%".replace(".", ",") if x is not None else "n.d."


def run(rows, comp, meta, profile, held, port_weights):
    """Giudizio per strumento a partire dalle schede di analisi e dalle misure di confronto."""
    reg = comp["regime"]
    results = []
    for t, r in rows.items():
        m, tm, fs, q, f = meta[t], r["tm"], r["fs"], r["q"], r["f"]
        c = comp["strumenti"][t]
        fam, forza, strat, cal = c["famiglia"], c["forza"], c["strategia"], c["probabilita"]
        # opportunità
        W = PESI
        parts = [(forza, W["forza"])]
        if fs.get("fondamentale") is not None:
            parts.append((fs["fondamentale"], 0.30))
        elif r["carry"] is not None:
            parts.append((r["carry"], 0.25))
        if r["news"]:
            parts.append((r["sent"], W["sentiment"] if len(r["news"]) >= 3 else W["sentiment"] * 0.47))
        opp = sum(v * w for v, w in parts) / sum(w for _, w in parts)
        setup = 0
        if tm["rsi14"] is not None:
            if tm["rsi14"] < 40 and tm["prezzo"] > (tm["sma200"] or 1e18):
                setup = 6
            elif tm["rsi14"] > 76:
                setup = -6
        opp = clamp(opp + setup)
        # salute
        hp = [(tm["trend"], 0.35), (tm["stabilita"], 0.25), (tm["momentum"], 0.2)]
        if fs.get("qualita") is not None:
            hp.append((fs["qualita"], 0.2))
        health = sum(v * w for v, w in hp) / sum(w for _, w in hp)
        fit, fit_notes = profile_fit(profile, m, tm, r["yld"])
        radj = regime_adjustment(reg["etichetta"], fam)
        sadj = (5 if strat["investita_ora"] else -5) if strat else 0
        score = clamp(W["opportunita"] * opp + W["salute"] * health + W["adeguatezza"] * fit + radj + sadj)
        w = port_weights.get(t)
        max_w = profile.get("max_peso_fondo_diversificato", 0.5) if m.get("diversificato") else profile.get("max_peso_posizione", 0.1)
        dec, why = decide(score, t in held, w, max_w, fit, bool(strat and not strat["investita_ora"]),
                          m.get("ue", True), m.get("equivalente_ue"), m.get("disponibile", True))
        nb = tm.get("storico_breve")
        if nb and dec == "Compra":  # quotato da poco: si analizza, ma niente acquisti finché lo storico non è di 6 mesi
            dec, why = "Osserva", f"punteggio {score:.0f}, ma quotato da {nb} sedute: niente acquisti prima di {130} sedute"
        analyst = f.get("targetMeanPrice") if (f.get("numberOfAnalystOpinions") or 0) >= 3 else None
        lv = levels(tm, analyst, cal)
        lv["obiettivo_analisti"] = analyst
        fascia = buy_range(tm, lv) if score >= 54 and fit >= 35 and m["classe"] != "Monetario" else None
        if fascia and not fascia["dentro"] and tm["prezzo"] > fascia["a"]:
            if dec == "Compra":
                dec, why = "Osserva", f"punteggio {score:.0f}, ma il prezzo è sopra la fascia di acquisto: attendere un ritorno sotto {fascia['a']:.2f}".replace(".", ",")
            elif dec == "Accumula":
                dec, why = "Mantieni", f"punteggio {score:.0f}; aumentare solo sotto {fascia['a']:.2f}".replace(".", ",")
        comps = [forza, health, fit] + ([fs["fondamentale"]] if fs.get("fondamentale") is not None else [])
        spread = max(comps) - min(comps)
        completeness = (1 if fs.get("fondamentale") is not None or fam != "azionario" else 0.6) * (1 if cal else 0.7)
        conf = "alta" if spread < 30 and completeness >= 1 else "media" if spread < 50 and completeness >= 0.6 else "bassa"
        pro, contro = reasons(m, tm, r, fs, strat, reg, radj, lv)
        results.append(dict(
            t=t, nome=m["nome"], classe=m["classe"], gruppo=m["gruppo"], area=m.get("area", ""), settore=m.get("settore", ""),
            ue=m.get("ue", True), equivalente_ue=m.get("equivalente_ue"), diversificato=bool(m.get("diversificato")),
            disponibile=m.get("disponibile", True), indice=m.get("indice"),
            in_portafoglio=t in held, peso=w, valuta=r["valuta"], prezzo=r["prezzo"], seduta=r["seduta"],
            giudizio=dec, motivo=why, punteggio=round(score, 1), forza_relativa=round(forza, 1), rango_forza=c.get("rango_forza"),
            opportunita=round(opp, 1), salute=round(health, 1), salute_etichetta=label_health(health),
            adeguatezza=round(fit, 1), note_profilo=fit_notes, confidenza=conf, aggiustamento_regime=radj, aggiustamento_strategia=sadj,
            tecnico={k: (round(v, 5) if isinstance(v, float) else v) for k, v in tm.items()},
            relativo_3m=r["rel3"], relativo_6m=r["rel6"], beta=r["beta"], correlazione=r["corr"],
            fondamentali=r["fondamentali"], rendimento_cedola=r["yld"], carry=r["carry"],
            notizie=[dict(titolo=n["titolo"], url=n["url"], fonte=n["fonte"], data=n["data"]) for n in r["news"][:8]],
            sentiment=r["sent"], notizie_pos=r["npos"], notizie_neg=r["nneg"], giorni_trimestrale=r["earn"],
            strategia=strat, probabilita=cal, livelli=lv, fascia_acquisto=fascia, ingresso=entry_plan(dec, tm, strat),
            pro=pro, contro=contro, rischi=risk_flags(tm, r, fs, q), bench=r["bench"]))
    # posizione nel gruppo per punteggio e alternativa migliore acquistabile
    by_group = {}
    for x in results:
        by_group.setdefault(x["gruppo"], []).append(x)
    for xs in by_group.values():
        xs.sort(key=lambda x: -x["punteggio"])
        for i, x in enumerate(xs):
            x["rango_gruppo"] = f"{i + 1}/{len(xs)}"
            alt = next((y for y in xs if y["t"] != x["t"] and y["ue"] and y["disponibile"] and y["punteggio"] > x["punteggio"] + 5
                        and y["adeguatezza"] >= 50), None)
            x["alternativa"] = dict(t=alt["t"], nome=alt["nome"], punteggio=alt["punteggio"], giudizio=alt["giudizio"]) if alt else None
    results.sort(key=lambda x: -x["punteggio"])
    return results
