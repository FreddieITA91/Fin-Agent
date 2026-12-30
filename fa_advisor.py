"""Motore consulente: dal profilo e dai giudizi a un portafoglio modello con un numero contenuto di strumenti.

Vedi build() per le regole. Gli strumenti non scelti restano in osservazione (watchlist) per ricerca e studio.
"""
from __future__ import annotations

import fa_fisco
import math

from fa_compare import MACRO
from fa_portfolio import FX

DEFAULT_PROFILE = {
    "obiettivo": "bilanciato",          # crescita | reddito | bilanciato | preservazione
    "orizzonte_anni": 5,
    "rischio": "medio",                 # basso | medio | alto
    "max_peso_posizione": 0.10,
    "max_peso_fondo_diversificato": 0.50,  # ETF ampi (mondo, S&P 500, aggregati obbligazionari, monetari)
    "soglia_due_basi_eur": 50000,       # sotto questo capitale (posizioni + liquidità) una sola base azionaria
    "valuta": "EUR",
    "esclusioni": [],                   # ticker o classi da non proporre
    "allocazione_obiettivo": None,      # es. {"Azioni":60,"Obbligazioni":30,...}; se assente si deriva
    "capitale_eur": None,               # capitale da investire; se assente: valore del portafoglio o 10.000 € di esempio
    "numero_strumenti_max": None,       # se assente dipende dal capitale (da 4 a 12)
    "importo_minimo_eur": 1000,         # sotto questo importo una posizione costa più di quanto diversifica
    "ordine_minimo_eur": 250,           # nessun ordine più piccolo: 1 € di commissione resta sotto lo 0,4%
    "quota_satellite": None,            # parte dell'azionario per satelliti (titoli, settori, temi); se assente dal rischio
    "tattica_regime": True,             # sposta alcuni punti tra azioni e liquidità secondo il regime di mercato
    # Parametri tarati dallo stress test a ritroso (fa_backtest.py -> fa_tuning.json); qui si possono forzare:
    "tattica_punti": None, "numero_satelliti": None, "forza_ingresso": None, "forza_uscita": None, "filtro_trend": None,
}

# Valori usati se manca fa_tuning.json (le regole della versione 4.2)
UNTUNED = dict(satelliti=0.2, n=5, ingresso=0, uscita=None, trend=False, ribilancia=21, tattica=5, obbligazioni=[2, "forza"], banda=0,
               relativo=False, protezione=0, difesa=0)
BONDS_FIXED = ["SEGA.MI", "IEAC.MI"]
TUNING_PATH = None  # impostato dal ciclo (fa_run.tuning_path); se assente, fa_tuning.json accanto al codice


def tuned_params(profile, path=None):
    """Parametri del consulente: taratura per il livello di rischio, con eventuali valori forzati dal profilo."""
    import json
    from pathlib import Path
    path = path or TUNING_PATH or Path(__file__).resolve().parent / "fa_tuning.json"
    src, out = "regole predefinite (taratura non disponibile)", dict(UNTUNED)
    tun = {}
    try:
        tun = json.loads(Path(path).read_text(encoding="utf-8"))
        prof = tun["profili"][profile.get("rischio", "medio")]
        out.update(prof["scelti"])
        src = f"stress test del {tun['generato']} ({tun['dati_dal'][:4]}-{tun['dati_al'][:4]})"
    except (FileNotFoundError, KeyError, ValueError):
        pass
    passive_pref = False
    try:
        passive_pref = tun["profili"][profile.get("rischio", "medio")].get("attivo_preferito") is False
    except (KeyError, TypeError, AttributeError):
        pass
    if profile.get("parametri_attivi"):  # impostazione attiva scelta e motivata nel profilo: prevale sulla taratura
        pa = dict(profile["parametri_attivi"])
        out.update(pa)
        out["fonte"] = ("impostazione attiva scelta nel profilo (studio delle impostazioni)"
                        + (f"; la taratura del {tun.get('generato', '?')} preferirebbe il passivo: margine stretto, da sorvegliare" if passive_pref else f"; taratura del {tun.get('generato', '?')}"))
        out["scelta_profilo"] = True
        if profile.get("scelta_automatica"):  # impostazione scelta ogni mese da fa_scelta (taratura/scelta.json)
            try:
                sc = json.loads((Path(path).parent / "scelta.json").read_text(encoding="utf-8"))
                uso = {k: sc["in_uso"][k] for k in ("satelliti", "n", "ribilancia")}
                if not (0 <= uso["satelliti"] <= 0.4 and 1 <= uso["n"] <= 10 and 21 <= uso["ribilancia"] <= 504):
                    raise ValueError("impostazione fuori dai limiti")
                out.update(uso)
                out["fonte"] = f"scelta automatica del {sc['generato']} tra {len(sc['classifica'])} impostazioni"
                q = lambda P: next((x["punteggio"] for x in sc["classifica"] if x["parametri"] == P), None)
                out["scelta"] = dict(generato=sc["generato"], punteggio=q(sc["in_uso"]), candidato=sc.get("candidato"), conferme=sc.get("conferme"),
                                     conferme_richieste=sc.get("conferme_richieste"), provate=len(sc["classifica"]), cambi=len(sc.get("storia") or []),
                                     sopra_margine=len(sc.get("porta_cambio") or []), porta_superata=sum(1 for x in sc.get("porta_cambio") or [] if x.get("passa")))
            except (OSError, KeyError, TypeError, ValueError):
                pass  # file assente o rovinato: valgono i parametri scritti nel profilo
        out["taratura_preferisce_passivo"] = passive_pref
        return out
    over = dict(satelliti=profile.get("quota_satellite"), tattica=profile.get("tattica_punti"), n=profile.get("numero_satelliti"),
                ingresso=profile.get("forza_ingresso"), uscita=profile.get("forza_uscita"), trend=profile.get("filtro_trend"))
    forced = {k: v for k, v in over.items() if v is not None}
    out.update(forced)
    if profile.get("tattica_regime") is False:
        out["tattica"] = 0
    out["fonte"] = src + (f"; forzati dal profilo: {', '.join(sorted(forced))}" if forced else "")
    return out



def riallineo_attivo(profile, today) -> bool:
    """Passaggio a una nuova allocazione: fino alla data «riallinea_base_fino_al» del profilo la base azionaria va portata
    al suo peso anche se è dentro la banda di tolleranza. Dopo la data (o senza) vale la regola normale."""
    from datetime import date
    try:
        return (today or date.today()) <= date.fromisoformat(str(profile.get("riallinea_base_fino_al")))
    except ValueError:
        return False


def target_allocation(profile):
    if profile.get("allocazione_obiettivo"):
        a = {k: float(v) for k, v in profile["allocazione_obiettivo"].items()}
    else:
        base = {"preservazione": (20, 60, 15, 5), "reddito": (40, 45, 10, 5),
                "bilanciato": (60, 30, 5, 5), "crescita": (80, 10, 5, 5)}[profile.get("obiettivo", "bilanciato")]
        a = dict(zip(["Azioni", "Obbligazioni", "Liquidità e monetario", "Materie prime e oro"], map(float, base)))
        shift = {"basso": -10, "medio": 0, "alto": 10}.get(profile.get("rischio"), 0)
        move = min(a["Obbligazioni"], shift) if shift > 0 else max(-a["Azioni"], shift)
        a["Azioni"] += move
        a["Obbligazioni"] -= move
        if profile.get("orizzonte_anni", 5) < 3:
            m = min(15, a["Azioni"])
            a["Azioni"] -= m
            a["Liquidità e monetario"] += m
    tot = sum(a.values()) or 1
    return {k: round(100 * v / tot, 1) for k, v in a.items()}




# ------------------------------------------------------------- motore consulente

# Crisi usate dallo stress test (fa_backtest) e per mettere alla prova i pesi di oggi
CRISES = [
    ("Svalutazione dello yuan 2015", "2015-08-10", "2015-09-29"),
    ("Inizio 2016: petrolio e Cina", "2015-12-29", "2016-02-11"),
    ("Volatilità di febbraio 2018", "2018-01-26", "2018-02-08"),
    ("Fine 2018: Fed e guerra commerciale", "2018-09-20", "2018-12-24"),
    ("Pandemia 2020", "2020-02-19", "2020-03-23"),
    ("Tassi e inflazione 2022", "2022-01-03", "2022-10-12"),
    ("Dazi aprile 2025", "2025-02-19", "2025-04-08"),
]


ROLES = ["Base azionaria", "Satellite", "Obbligazioni", "Oro e materie prime", "Liquidità"]
SAT_SHARE = {"basso": 0.10, "medio": 0.20, "alto": 0.30}


def auto_slots(capital):
    for limit, n in ((5000, 4), (15000, 6), (50000, 8), (150000, 10)):
        if capital < limit:
            return n
    return 12


def eur_prices(series, t, n=800):
    """Prezzi rettificati convertiti in euro (cambio dell'ultima seduta disponibile), ultime n sedute."""
    s = series[t]
    ccy = s.get("valuta") or "EUR"
    d, c = s["d"][-n:], s["c"][-n:]
    if ccy == "EUR":
        return dict(zip(d, c))
    fxs = series.get(FX.get(ccy, ""))
    if not fxs:
        return {}
    fx = dict(zip(fxs["d"], fxs["p"]))
    out, last = {}, None
    allfx = sorted(fx)
    j = 0
    for day, v in zip(d, c):
        while j < len(allfx) and allfx[j] <= day:
            last = fx[allfx[j]]
            j += 1
        if last:
            out[day] = v / (last * (100 if ccy == "GBp" else 1))
    return out


class Returns:
    def __init__(self, series):
        self.series, self.cache = series, {}

    def prices(self, t):
        if t not in self.cache:
            self.cache[t] = eur_prices(self.series, t)
        return self.cache[t]

    def corr(self, a, b, n=252):
        pa, pb = self.prices(a), self.prices(b)
        days = sorted(set(pa) & set(pb))[-(n + 1):]
        if len(days) < 60:
            return 0.0
        ra = [pa[y] / pa[x] - 1 for x, y in zip(days, days[1:])]
        rb = [pb[y] / pb[x] - 1 for x, y in zip(days, days[1:])]
        ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
        cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
        va = sum((x - ma) ** 2 for x in ra)
        vb = sum((y - mb) ** 2 for y in rb)
        return cov / math.sqrt(va * vb) if va > 0 and vb > 0 else 0.0


def simulate(rets, weights, n=756, rebalance=21):
    """Portafoglio a pesi fissi ribilanciato ogni mese sulle sedute comuni; restituisce statistiche ed equity."""
    ts = [t for t, w in weights.items() if w > 0]
    if not ts:
        return None
    prices = {t: rets.prices(t) for t in ts}
    days = sorted(set.intersection(*(set(p) for p in prices.values())))[-(n + 1):]
    if len(days) < 120:
        return None
    tot = sum(weights[t] for t in ts)
    hold = {t: weights[t] / tot for t in ts}
    eq, curve, daily = 1.0, [(days[0], 1.0)], []
    for i, (a, b) in enumerate(zip(days, days[1:])):
        vals = {t: hold[t] * prices[t][b] / prices[t][a] for t in ts}
        new = sum(vals.values())
        daily.append(new / sum(hold.values()) - 1)
        eq *= daily[-1] + 1
        hold = vals
        if (i + 1) % rebalance == 0:
            hold = {t: new * weights[t] / tot for t in ts}
        curve.append((b, eq))
    years = len(daily) / 252
    mu = sum(daily) / len(daily)
    sd = math.sqrt(sum((x - mu) ** 2 for x in daily) / len(daily)) * math.sqrt(252)
    peak, mdd = 1.0, 0.0
    for _, v in curve:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    last1 = curve[-1][1] / curve[max(0, len(curve) - 253)][1] - 1
    step = max(1, len(curve) // 150)
    return dict(dal=days[0], al=days[-1], anni=round(years, 2), cagr=round(eq ** (1 / years) - 1, 4) if years > 0.5 else None,
                volatilita=round(sd, 4), dd_max=round(mdd, 4), rendimento_1a=round(last1, 4), totale=round(eq - 1, 4),
                curva=[[d, round(v, 4)] for d, v in curve[::step]] + ([[curve[-1][0], round(curve[-1][1], 4)]] if (len(curve) - 1) % step else []))


def crisis_replay(rets, weights):
    """Rendimento dei pesi di oggi, tenuti fermi, nelle crisi coperte dallo storico giornaliero disponibile."""
    out = []
    for name, a, b in CRISES:
        tot, cover = 0.0, 0.0
        for t, w in weights.items():
            px = rets.prices(t)
            d0 = next((d for d in sorted(px) if d >= a), None)
            d1 = next((d for d in sorted(px) if d >= b), None)
            if d0 and d1 and d0 <= a[:8] + "31" and d0 < d1:
                tot += w * (px[d1] / px[d0] - 1)
                cover += w
        if cover >= 0.9:
            out.append(dict(nome=name, dal=a, al=b, rendimento=round(tot / cover, 4), copertura=round(cover, 2)))
    return out


CLOSED = {"01-01", "05-01", "08-15", "12-24", "12-25", "12-26", "12-31"}  # chiusure fisse di Borsa Italiana


def prossima_revisione(dal: str, ribilancia) -> str:
    """Data della revisione dei satelliti dopo quella fatta il giorno `dal`: una ogni `ribilancia` sedute (21 = un mese)."""
    from datetime import date
    d = date.fromisoformat(dal)
    m = d.month - 1 + max(1, round(float(ribilancia or 21) / 21))
    return date(d.year + m // 12, m % 12 + 1, min(d.day, 28)).isoformat()


def next_quarter(day, min_days=42):
    """Primo giorno di borsa del prossimo trimestre (gennaio, aprile, luglio, ottobre) ad almeno min_days di distanza,
    così la fase 3 viene sempre dopo la fase 2."""
    from datetime import date, timedelta
    m = ((day.month - 1) // 3 + 1) * 3 + 1
    y = day.year
    while True:
        if m > 12:
            m, y = m - 12, y + 1
        d = date(y, m, 1)
        while d.weekday() >= 5 or d.strftime("%m-%d") in CLOSED:
            d += timedelta(days=1)
        if (d - day).days >= min_days:
            return d
        m += 3


def tax_netting(orders, picks, held, meta, profile, fee, today):
    """Regole fiscali italiane (regime amministrato) applicate al piano:
    - plusvalenze di azioni, ETC e titoli di Stato = redditi diversi: si compensano con le minusvalenze (fa_fisco.natura);
    - plusvalenze di ETF/fondi = redditi di capitale: tassate per intero, non compensabili;
    - minusvalenze di azioni ed ETF = redditi diversi: compensano le plusvalenze di azioni, entro il quarto anno successivo;
    - il broker compensa in ordine di realizzo: una vendita in perdita fatta dopo una in guadagno non la compensa
      (la minusvalenza resta per il futuro). Perciò le vendite in perdita si anticipano alla fase della prima plusvalenza.
    Modifica gli ordini (fase e imposta) e restituisce il riepilogo, con la raccolta di minusvalenze sulle posizioni tenute."""
    sells = [o for o in orders if o["tipo"] == "vendita" and o.get("plusvalenza") is not None]
    gains = [o for o in sells if o["plusvalenza"] > 0 and o.get("compensabile")]
    moved = []
    if gains:
        first = min(o["fase"] for o in gains)
        for o in sells:
            if o["plusvalenza"] < 0 and o["fase"] > first:
                o["fase"] = first
                o["motivo"] += " (anticipata: la minusvalenza compensa le plusvalenze di azioni vendute nella stessa fase)"
                moved.append(o["t"])
    year = today.year
    zain = sorted([dict(importo=float(z.get("importo") or 0), anno=int(z.get("anno") or year)) for z in (profile.get("_minusvalenze") or [])
                   if float(z.get("importo") or 0) > 0 and int(z.get("anno") or year) + 4 >= year], key=lambda z: z["anno"])
    pool = [dict(z) for z in zain]  # le più vecchie si usano per prime

    def use(amount):
        used = 0.0
        for z in pool:
            u = min(z["importo"], amount - used)
            z["importo"] -= u
            used += u
            if used >= amount - 1e-9:
                break
        return used
    base_tax = 0.0
    for o in sorted(sells, key=lambda o: (o["fase"], o["plusvalenza"] >= 0)):
        g = o["plusvalenza"]
        rate = fa_fisco.natura(meta.get(o["t"]))["aliquota"]
        base_tax += max(0.0, g) * rate
        if g < 0:
            pool.append(dict(importo=-g, anno=year))
            o["minusvalenza"] = round(-g, 2)
            continue
        if o.get("compensabile"):
            c = use(g)
            o["compensata"] = round(c, 2)
            o["imposta"] = round((g - c) * rate, 2)
    uncovered = sum((o["plusvalenza"] - (o.get("compensata") or 0)) for o in gains)
    harvest = []
    model_ts = {p["t"] for p in picks}
    for t in sorted(model_ts, key=lambda t: ((held.get(t) or {}).get("valore", 0) or 0) - ((held.get(t) or {}).get("costo", 0) or 0)):
        h = held.get(t) or {}
        if not h.get("costo") or not h.get("valore") or h["valore"] >= h["costo"] or uncovered <= 0:
            continue
        loss = h["costo"] - h["valore"]
        saving = min(loss, uncovered) * 0.26
        cost = 2 * fee + 0.002 * h["valore"]
        if saving - cost >= 5:
            harvest.append(dict(t=t, nome=h.get("nome"), valore=round(h["valore"], 2), minusvalenza=round(loss, 2),
                                risparmio=round(saving - cost, 2), costo=round(cost, 2)))
            uncovered -= min(loss, uncovered)
    realizzo = realizza_plusvalenze(pool, held, meta, {o["t"] for o in sells}, fee)
    left = sum(z["importo"] for z in pool)
    expiring = [dict(anno=z["anno"], importo=round(z["importo"], 2), scade=f"{z['anno'] + 4}-12-31") for z in pool
                if z["importo"] > 1 and z["anno"] + 4 <= year + 1]
    tax_now = sum(o["imposta"] or 0 for o in sells)
    return dict(imposte_senza_compensazione=round(base_tax, 2), imposte_con_compensazione=round(tax_now, 2),
                risparmio=round(base_tax - tax_now, 2), anticipate=moved,
                minusvalenze_pregresse=round(sum(z["importo"] for z in zain), 2), minusvalenze_residue=round(left, 2),
                in_scadenza=expiring, raccolta=harvest, realizzo=realizzo, plusvalenze_azioni_scoperte=round(max(0.0, uncovered), 2))


def limita_tenuti(frozen, held, meta, profile, capital, spazio):
    """La parte attiva del portafoglio resta quella che lo stress test prova. I titoli tenuti fuori quota (validi ma
    senza posto) stanno nello spazio che i satelliti lasciano libero nella quota, con la stessa banda di tolleranza
    (`spazio` = quota satelliti × (1 + banda) − pesi dei satelliti, in frazione del capitale). Chi non ci sta si vende.
    Si tengono per primi quelli che costerebbe di più vendere (imposta non coperta dallo zainetto), poi chi ha il
    punteggio più alto: le plusvalenze di azioni ed ETC coperte dallo zainetto non costano imposta.
    Restituisce (tenuti, [(strumento, motivo), ...] da vendere)."""
    if not frozen or not capital:
        return frozen, []
    zain = sum(float(z.get("importo") or 0) for z in profile.get("_minusvalenze") or [])

    def imposta(x):
        h = held.get(x["t"]) or {}
        g = (h.get("valore") or 0) - (h.get("costo") or h.get("valore") or 0)
        n = fa_fisco.natura(meta.get(x["t"]) or h)
        if g <= 0 or (n["compensabile"] and g <= zain):
            return 0.0
        return g * n["aliquota"]
    ordine = sorted(frozen, key=lambda x: (-imposta(x), -(x.get("punteggio") or 0)))
    tenuti, fuori, usato, room = [], [], 0.0, max(0.0, spazio) * capital
    for x in ordine:
        v = (held.get(x["t"]) or {}).get("valore") or 0
        if usato + v <= room + 1:
            tenuti.append(x)
            usato += v
        else:
            fuori.append((x, f"quota satelliti piena: con i titoli tenuti fuori quota la parte attiva supererebbe quella provata nello "
                             f"stress test ({room:.0f} € di spazio, già {usato:.0f} € tenuti); si vende"
                             + (" e lo zainetto copre la plusvalenza" if imposta(x) == 0 and (held.get(x["t"]) or {}).get("valore", 0) > (held.get(x["t"]) or {}).get("costo", 1e18) else "")))
    return [x for x in frozen if x in tenuti], fuori


def realizza_plusvalenze(pool, held, meta, in_vendita, fee, margine=5.0):
    """Zainetto inutilizzato (ipotesi H7, consiglio 2026-12-14): invece di cambiare strumenti, si vendono e si ricomprano
    subito le posizioni a redditi diversi in guadagno (azioni, ETC), quanto basta a usare le minusvalenze. Il guadagno
    realizzato è compensato, quindi senza imposta, e il prezzo di carico sale: le plusvalenze future saranno più basse.
    In Italia non c'è una regola che vieti il riacquisto immediato. Si fa solo se il risparmio supera di almeno
    `margine` € i costi: due commissioni, lo spread su andata e ritorno (0,2%) e la Tobin sul riacquisto di azioni
    italiane e francesi (0,2% e 0,4%). Consuma `pool` dalla minusvalenza più vecchia, dopo le vendite del piano."""
    out = []
    cand = []
    for t, h in held.items():
        if t in in_vendita or not h.get("costo") or not h.get("valore") or h["valore"] <= h["costo"]:
            continue
        n = fa_fisco.natura(meta.get(t) or h)
        if not n["compensabile"] or n["aliquota"] < 0.26:  # i titoli di Stato pesano il 48%: non conviene
            continue
        cand.append((h["valore"] - h["costo"], t, h, n))
    for gain, t, h, n in sorted(cand, key=lambda c: -c[0]):
        avail = sum(z["importo"] for z in pool)
        if avail < 1:
            break
        use = min(gain, avail)
        quota = use / gain
        importo = h["valore"] * quota
        isin = (h.get("isin") or (meta.get(t) or {}).get("isin") or "")[:2]
        tobin = {"IT": 0.002, "FR": 0.004}.get(isin, 0.0) * importo
        costo = 2 * fee + 0.002 * importo + tobin
        risparmio = use * n["aliquota"]
        if risparmio - costo < margine:
            continue
        left = use
        anni = []
        for z in pool:
            u = min(z["importo"], left)
            if u > 0:
                z["importo"] -= u
                left -= u
                anni.append(z["anno"])
            if left <= 1e-9:
                break
        out.append(dict(t=t, nome=h.get("nome"), importo=round(importo, 2), quota=round(quota, 4),
                        plusvalenza=round(use, 2), risparmio=round(risparmio - costo, 2), costo=round(costo, 2),
                        minusvalenze_anni=sorted(set(anni))))
    return out


def final_decision(azione, in_model, order=None):
    """La decisione unica per uno strumento posseduto o nel modello: è l'unica indicazione operativa che pagina,
    novità e allerte mostrano. Il giudizio del motore decisionale (strumento da solo) resta una misura interna."""
    if not in_model:
        code, label = ("tieni", "Tieni, non aumentare") if azione.startswith("Tenere") else ("vendi", "Vendi tutto")
    elif azione.startswith("Acquistare"):
        code, label = "compra", "Compra"
    elif azione.startswith("Aumentare"):
        code, label = "compra", "Aumenta"
    elif azione.startswith("Ridurre"):
        code, label = "vendi", "Riduci"
    else:
        code, label = "tieni", "Tieni"
    return dict(codice=code, etichetta=label, fase=order["fase"] if order else None, quando=order["quando"] if order else None)


def ordine_minimo(profile) -> float:
    """Importo minimo di un ordine: il più alto tra `ordine_minimo_eur` (250 €) e un quarto dell'importo minimo di una
    posizione. Con 1 € a ordine, 250 € tengono la commissione sotto lo 0,4%."""
    return max(float(profile.get("ordine_minimo_eur") or DEFAULT_PROFILE["ordine_minimo_eur"]),
               0.25 * float(profile.get("importo_minimo_eur") or 1000))


def transition_plan(picks, out_model, held, meta, profile, par, cash, today):
    """Piano di passaggio dal portafoglio attuale al modello, come lo imposterebbe un consulente:
    - fase 1 (subito): si esce da ciò che il motore boccia o che ha perso la tendenza; si compra con la liquidità
      disponibile partendo dai ruoli che riducono il rischio e dalla prima tranche della base;
    - fase 2 (entro 4-6 settimane): si chiudono le posizioni deboli ma non negative e si compra la seconda tranche;
    - fase 3 (al ribilanciamento trimestrale): le posizioni con giudizio positivo fuori modello si rivalutano allora,
      invece di venderle subito (meno tasse e commissioni, e il loro giudizio può ancora confermarsi);
    - si stimano commissioni e imposte; nessun ordine sotto l'importo minimo di intervento."""
    fee = float(profile.get("commissione_eur", 1.0))
    floor = ordine_minimo(profile)
    q_date = next_quarter(today)
    orders = []

    def tax_of(t, amount):
        h = held.get(t) or {}
        if not h.get("costo") or not h.get("valore"):
            return None, None
        gain = amount * (1 - h["costo"] / h["valore"])
        rate = fa_fisco.natura(meta.get(t))["aliquota"]
        return round(gain, 2), round(max(0.0, gain) * rate, 2)

    for o in out_model:
        if o["azione"].startswith("Tenere"):
            continue
        g = o["giudizio"]
        if g in ("Vendi", "Evita", "Non adatto", "Alleggerisci") or "media a 200" in (o["motivo"] or ""):
            ph = 1
        elif g in ("Compra", "Accumula"):
            ph = 3
        else:
            ph = 2
        gain, tax = tax_of(o["t"], o["valore"])
        orders.append(dict(fase=ph, tipo="vendita", t=o["t"], nome=o["nome"], importo=round(o["valore"], 2),
                           motivo=o["azione"], plusvalenza=gain, imposta=tax,
                           compensabile=fa_fisco.natura(meta.get(o["t"]))["compensabile"]))
    for p in picks:
        d = p["differenza"]
        if abs(d) < floor or p["azione"] == "Mantenere":
            continue
        if d < 0:
            gain, tax = tax_of(p["t"], -d)
            orders.append(dict(fase=2, tipo="vendita", t=p["t"], nome=p["nome"], importo=round(-d, 2), motivo="riduzione al peso del modello",
                               plusvalenza=gain, imposta=tax, compensabile=fa_fisco.natura(meta.get(p["t"]))["compensabile"]))
            continue
        tranches = 3 if "tranche" in p["azione"] else 1
        wait = "attendere" in p["azione"]
        part = d / tranches
        for k in range(tranches):
            orders.append(dict(fase=min(3, k + 1) if tranches > 1 else (2 if wait else 1), tipo="acquisto", t=p["t"], nome=p["nome"],
                               importo=round(part, 2), motivo=("tranche %d di %d" % (k + 1, tranches)) if tranches > 1 else
                               ("solo con prezzo nella fascia di acquisto" if wait else p["ruolo"].lower()),
                               fascia=p.get("fascia"), ruolo=p["ruolo"]))
    fisco = tax_netting(orders, picks, held, meta, profile, fee, today)
    # finanziamento: in ogni fase gli acquisti non superano la liquidità disponibile (conto + vendite fino a quella fase)
    # la liquidità del conto è già «liquidità»: il monetario si compra per ultimo, con ciò che avanza
    prio = {"Obbligazioni": 0, "Base azionaria": 1, "Oro e materie prime": 2, "Satellite": 3, "Liquidità": 4}
    avail = float(cash or 0)
    for ph in (1, 2, 3):
        avail += sum(o["importo"] - (o["imposta"] or 0) - fee for o in orders if o["fase"] == ph and o["tipo"] == "vendita")
        buys = sorted([o for o in orders if o["fase"] == ph and o["tipo"] == "acquisto"], key=lambda o: prio.get(o.get("ruolo"), 9))
        for o in buys:
            if o["importo"] + fee <= avail + 1:
                avail -= o["importo"] + fee
            else:
                if ph < 3:
                    o["fase"] = ph + 1
                    if "dopo le vendite" not in o["motivo"]:
                        o["motivo"] += " (dopo le vendite che lo finanziano)"
                    continue
                avail -= o["importo"] + fee
    if avail < -1:  # le posizioni tenute fuori modello non liberano liquidità: si riduce l'ultimo acquisto sulla base
        short = -avail
        for o in sorted([o for o in orders if o["tipo"] == "acquisto"], key=lambda o: (-o["fase"], o.get("ruolo") != "Base azionaria")):
            cut = min(short, o["importo"])
            o["importo"] = round(o["importo"] - cut, 2)
            o["motivo"] += " (ridotto: restano in portafoglio posizioni da tenere)"
            short -= cut
            if short <= 1:
                break
        orders = [o for o in orders if o["importo"] >= 1]
        avail = -short
    orders.sort(key=lambda o: (o["fase"], o["tipo"] != "vendita", -o["importo"]))
    labels = {1: "Subito", 2: "Entro 4-6 settimane", 3: f"Al ribilanciamento del {q_date.strftime('%d/%m/%Y')}"}
    fasi = []
    for ph in (1, 2, 3):
        os_ = [o for o in orders if o["fase"] == ph]
        if os_:
            fasi.append(dict(fase=ph, quando=labels[ph], ordini=os_,
                             vendite=round(sum(o["importo"] for o in os_ if o["tipo"] == "vendita"), 2),
                             acquisti=round(sum(o["importo"] for o in os_ if o["tipo"] == "acquisto"), 2)))
    taxes = [o["imposta"] for o in orders if o["tipo"] == "vendita"]
    known = [t for t in taxes if t is not None]
    return dict(fasi=fasi, ordini=len(orders), commissioni=round(fee * len(orders), 2), commissione_ordine=fee, fisco=fisco,
                imposte_stimate=round(sum(known), 2) if known else None,
                imposte_complete=len(known) == len(taxes), soglia_intervento=round(floor, 2),
                prossimo_ribilanciamento=q_date.isoformat(), liquidita_residua=round(avail, 2))


def transition_compare(rets, cur_w, model_w, horizon=126, steps=(0, 30, 63), n=1000):
    """Su tutte le date di partenza degli ultimi anni: passare al modello subito, in tre passi (oggi, dopo
    30 e 63 sedute, come il piano) o restare fermi. Pesi tenuti fermi, prezzi in euro, liquidità a rendimento
    zero; senza costi e imposte, che sono uguali per «subito» e «in fasi». Dice quanto conta il momento
    del passaggio e quanto è valso, nel passato recente, il modello rispetto al portafoglio di oggi."""
    tick = [t for t in set(cur_w) | set(model_w) if t != "_cash"]
    pr = {t: rets.prices(t) if t in rets.series else {} for t in tick}
    short = [t for t in tick if len(pr[t]) < 400]
    tick = [t for t in tick if t not in short]
    if not tick:
        return None
    days = sorted(set.intersection(*(set(pr[t]) for t in tick)))[-n:]
    if len(days) < horizon + 120:
        return None

    def norm(w):
        w = {t: v for t, v in w.items() if t not in short}
        tot = sum(w.values())
        return {t: v / tot for t, v in w.items()} if tot else {}
    cw, mw = norm(cur_w), norm(model_w)
    mix = lambda a: {t: cw.get(t, 0) * (1 - a) + mw.get(t, 0) * a for t in set(cw) | set(mw)}
    sched = {"subito": [(0, mw)], "fasi": [(steps[k], mix((k + 1) / len(steps))) for k in range(len(steps))], "fermo": [(0, cw)]}

    def run(s, plan):
        v, hold = 1.0, None
        marks = dict(plan)
        for k in range(horizon + 1):
            if k in marks:
                if hold is not None:
                    v = sum(hold.values())
                hold = {t: v * w for t, w in marks[k].items()}
            if k == horizon:
                break
            a, b = days[s + k], days[s + k + 1]
            hold = {t: x * (pr[t][b] / pr[t][a] if t != "_cash" else 1.0) for t, x in hold.items()}
        return sum(hold.values()) - 1
    res = {k: [] for k in sched}
    for s in range(0, len(days) - horizon - 1, 5):
        for k, plan in sched.items():
            res[k].append(run(s, plan))
    import statistics as st
    diff = [a - b for a, b in zip(res["fasi"], res["subito"])]
    gain = [a - b for a, b in zip(res["subito"], res["fermo"])]
    q = lambda xs, p: sorted(xs)[int(p * (len(xs) - 1))]
    return dict(dal=days[0], al=days[-1], partenze=len(diff), orizzonte_sedute=horizon, esclusi=short,
                fasi_meglio=round(sum(d > 0 for d in diff) / len(diff), 3), fasi_media=round(st.mean(diff), 4),
                fasi_peggiore=round(min(diff), 4), fasi_migliore=round(max(diff), 4),
                modello_meglio=round(sum(g > 0 for g in gain) / len(gain), 3), modello_media=round(st.mean(gain), 4),
                modello_p10=round(q(gain, 0.1), 4), modello_p90=round(q(gain, 0.9), 4))


def risk_check(stats, port, limits, passivo=None):
    """Il modello rispetta i limiti di rischio del profilo usati nella taratura? E il portafoglio attuale?

    Due controlli separati (chatgpt-1-3): `storico` = il modello sulla storia (volatilità e ribasso massimo dei
    3 anni di dati), `corrente` = il portafoglio di oggi sull'ultimo anno. Con `passivo` (stessa allocazione,
    satelliti sostituiti dalla base) si segnala quando anche il passivo supera le soglie: in quel caso il
    superamento non dipende dalle scelte attive e ridurre i satelliti non lo risolve."""
    if not stats or not limits:
        return None
    cur = (port or {}).get("rischio") or {}
    out = dict(limite_vol=limits["vol"], limite_dd=limits["dd"], modello_vol=stats.get("volatilita"), modello_dd=stats.get("dd_max"),
               attuale_vol=cur.get("volatilita"), attuale_dd=cur.get("dd_max_1a"))
    ok = (out["modello_vol"] or 0) <= limits["vol"] * 1.1 and abs(out["modello_dd"] or 0) <= limits["dd"]
    out["esito"] = "entro i limiti del profilo" if ok else "oltre i limiti del profilo: ridurre la quota satellite o la tattica"
    out["storico"] = dict(ok=ok, vol_ok=(out["modello_vol"] or 0) <= limits["vol"] * 1.1, dd_ok=abs(out["modello_dd"] or 0) <= limits["dd"])
    if out["attuale_vol"] is not None or out["attuale_dd"] is not None:
        out["corrente"] = dict(ok=(out["attuale_vol"] or 0) <= limits["vol"] * 1.1 and abs(out["attuale_dd"] or 0) <= limits["dd"],
                               vol_ok=(out["attuale_vol"] or 0) <= limits["vol"] * 1.1, dd_ok=abs(out["attuale_dd"] or 0) <= limits["dd"])
    if passivo:
        out["passivo_vol"], out["passivo_dd"] = passivo.get("volatilita"), passivo.get("dd_max")
        pv = (out["passivo_vol"] or 0) > limits["vol"] * 1.1
        pd = abs(out["passivo_dd"] or 0) > limits["dd"]
        out["passivo_oltre"] = dict(vol=pv, dd=pd, qualsiasi=pv or pd)
        if not ok and (pv or pd):
            out["esito"] += "; anche il passivo supera le soglie: il superamento non dipende dalle scelte attive"
    return out


def build(results, series, meta, profile, target, regime, port=None, today=None, uscenti=(), revisione=None):
    """Portafoglio modello: pochi strumenti, ciascuno con un ruolo, pesi coerenti con l'allocazione del profilo.

    Regole (dichiarate anche nella pagina):
    1. allocazione strategica dal profilo; con la tattica attiva, 5 punti si spostano tra azioni e liquidità
       secondo il regime di mercato;
    2. numero di strumenti limitato dal capitale (importo minimo per posizione) e dal profilo;
    3. ogni classe ha un ruolo: un ETF monetario per la liquidità, un ETC sull'oro o un paniere di materie prime,
       uno o due ETF obbligazionari poco correlati tra loro, una base azionaria globale scelta per costo e
       dimensione, e una quota satellite (10-30% dell'azionario secondo il rischio) affidata ai migliori giudizi
       «Compra» del motore decisionale, con prezzo nella fascia di acquisto, al massimo due per settore (entro il 10% del portafoglio) e poco
       correlati tra loro e con la base;
    4. gli strumenti già in portafoglio hanno la precedenza a parità di merito (meno costi e meno tasse);
    5. ciò che il broker non offre (config/non_disponibili.json) non si compra: al suo posto va un ETF sullo stesso
       indice, meglio se già in portafoglio, altrimenti il migliore disponibile per quel ruolo;
    6. un ETF in portafoglio con giudizio non negativo non si cambia con un altro sullo stesso indice;
    7. satelliti e loro pesi si scelgono solo alla revisione (ogni `ribilancia` sedute) e restano fermi fino alla successiva,
       come nello stress test; prima esce solo chi ha un giudizio negativo, e la sua quota va alla base. `revisione` è quella
       salvata dal ciclo precedente: dict(data, quota, n, satelliti={ticker: parte della quota}, tenuti=[ticker]);
    8. tutto il resto rimane in osservazione: serve per ricerca, confronto e verifica storica.
    """
    held = {p["t"]: p for p in (port or {}).get("posizioni", [])}
    capital = profile.get("capitale_eur") or (port or {}).get("totale") or 10000.0
    source = "profilo" if profile.get("capitale_eur") else "portafoglio attuale" if (port or {}).get("totale") else "esempio"
    min_amt = float(profile.get("importo_minimo_eur") or 1000)
    n_max = int(profile.get("numero_strumenti_max") or auto_slots(capital))
    n_max = max(3, min(n_max, int(capital // min_amt) or 3))
    excl = set(profile.get("esclusioni") or [])

    # 1. allocazione tattica
    tgt = {k: v for k, v in target.items()}
    tattica = None
    par = tuned_params(profile)
    pts = par["tattica"]
    if pts:
        lab = regime["etichetta"]
        liq = "Liquidità e monetario"
        if lab.startswith("Avverso") and tgt.get("Azioni", 0) > pts:
            tgt["Azioni"] -= pts
            tgt[liq] = tgt.get(liq, 0) + pts
            tattica = f"regime avverso al rischio: {pts} punti dalle azioni alla liquidità"
        elif lab.startswith("Propenso"):
            src = liq if tgt.get(liq, 0) >= pts else "Obbligazioni" if tgt.get("Obbligazioni", 0) >= pts else None
            if src:
                tgt[src] -= pts
                tgt["Azioni"] = tgt.get("Azioni", 0) + pts
                tattica = f"regime propenso al rischio: {pts} punti da {src.lower()} alle azioni"

    rets = Returns(series)

    def r12(t):
        """Rendimento in euro da 12 a 1 mese fa (come nello stress test)."""
        pr = rets.prices(t)
        v = [pr[d] for d in sorted(pr)]
        return v[-22] / v[-253] - 1 if len(v) >= 253 else None
    sw = [rets.prices("SWDA.MI")[d] for d in sorted(rets.prices("SWDA.MI"))] if "SWDA.MI" in series else []
    protezione = None
    if par.get("protezione") and len(sw) >= 200 and sw[-1] < sum(sw[-200:]) / 200:
        pts = round(tgt.get("Azioni", 0) * par["protezione"])
        tgt["Azioni"] -= pts
        tgt["Liquidità e monetario"] = tgt.get("Liquidità e monetario", 0) + pts
        protezione = f"azionario mondiale sotto la media a 200 sedute: {pts} punti dalle azioni alla liquidità"
    if par.get("difesa"):
        pts = min(round(par["difesa"] * 100), tgt.get("Azioni", 0))
        tgt["Azioni"] -= pts
        tgt["Liquidità e monetario"] = tgt.get("Liquidità e monetario", 0) + pts
        tattica = (tattica + "; " if tattica else "") + f"difesa: {pts} punti di azioni in meno rispetto al passivo, per avere meno ribasso a parità di rendimento"
    if protezione:
        tattica = (tattica + "; " if tattica else "") + protezione
    cands = [x for x in results if x["ue"] and x["adeguatezza"] >= 35 and x["t"] not in excl and x["classe"] not in excl]
    by_macro = {}
    for x in cands:
        by_macro.setdefault(MACRO.get(x["classe"], "Alternativi"), []).append(x)
    def rank(x):
        """Merito per la scelta: punteggio, con una precedenza per ciò che è già in portafoglio e non ha giudizio
        negativo (cambiare strumento costa commissioni e tasse sulle plusvalenze)."""
        bonus = 0
        if x["t"] in held:
            bonus = 12 if x["giudizio"] in ("Accumula", "Mantieni", "Alleggerisci") else 0
        return x["punteggio"] + bonus
    picks, discarded = [], []
    sostituzioni = {}  # {ticker scelto: perché è stato scelto al posto di un altro}
    comprabile = lambda x: x.get("disponibile", True)

    def risolvi(ordered):
        """Applica disponibilità e gemelli a una lista già ordinata per merito: toglie ciò che il broker non offre
        (salvo ciò che si possiede già) e mette al suo posto, nella stessa posizione, un ETF sullo stesso indice."""
        out = []
        for x in ordered:
            y = x
            if x["t"] not in held:
                gem = [g for g in ordered if x.get("indice") and g is not x and g.get("indice") == x["indice"]]
                y = next((g for g in gem if g["t"] in held and g["giudizio"] in ("Compra", "Accumula", "Mantieni")), None)
                if y is None and comprabile(x):
                    y = x
                elif y is None:
                    y = next((g for g in gem if comprabile(g) and g["giudizio"] not in ("Vendi", "Evita", "Non adatto", "Alleggerisci")), None)
                if y is not x:
                    why = f"stesso indice di {y['t']}, già in portafoglio: cambiarlo costerebbe senza vantaggio" if y and comprabile(x) else (
                        "non disponibile su Trade Republic" + (f"; al suo posto {y['t']}, sullo stesso indice" if y else ""))
                    discarded.append(dict(t=x["t"], nome=x["nome"], punteggio=x["punteggio"], giudizio=x["giudizio"], motivo=why))
                    if y and y not in out:
                        sostituzioni.setdefault(y["t"], f"scelto al posto di {x['t']} (stesso indice, " + (
                            "già in portafoglio)" if comprabile(x) else "non disponibile su Trade Republic)"))
            if y is not None and y not in out:
                out.append(y)
        return out

    def pick(x, role, weight, why):
        if x["t"] in sostituzioni:
            why += "; " + sostituzioni[x["t"]]
        picks.append(dict(t=x["t"], nome=x["nome"], ruolo=role, macro=MACRO.get(x["classe"]), peso=weight, motivo=why,
                          giudizio=x["giudizio"], punteggio=x["punteggio"], classe=x["classe"], area=x["area"],
                          settore=x["settore"], valuta=x["valuta"], prezzo=x["prezzo"], fascia=x.get("fascia_acquisto"),
                          ter=(x["fondamentali"] or {}).get("costo_annuo"), volatilita=x["tecnico"]["vol1a"],
                          in_portafoglio=x["t"] in held))

    def drop_held(group, chosen, why):
        for y in group:
            if y["t"] in held and y is not chosen:
                discarded.append(dict(t=y["t"], nome=y["nome"], punteggio=y["punteggio"], giudizio=y["giudizio"],
                                      motivo=f"{why}: {chosen['t']} ha merito maggiore ({chosen['punteggio']:.0f} contro {y['punteggio']:.0f})"))

    used = 0
    liq_w = tgt.get("Liquidità e monetario", 0) / 100
    gold_w = tgt.get("Materie prime e oro", 0) / 100
    bond_w = tgt.get("Obbligazioni", 0) / 100
    eq_w = tgt.get("Azioni", 0) / 100
    cash_left = 0.0
    for k in ("Liquidità e monetario", "Materie prime e oro"):
        by_macro[k] = risolvi(sorted(by_macro.get(k, []), key=lambda x: -rank(x)))
    # liquidità
    if liq_w >= 0.03 and by_macro.get("Liquidità e monetario"):
        x = by_macro["Liquidità e monetario"][0]
        pick(x, "Liquidità", liq_w, "rende il tasso a breve dell'euro con rischio minimo; riserva per gli acquisti a rate")
        used += 1
        drop_held(by_macro["Liquidità e monetario"], x, "per la liquidità basta un solo strumento")
    else:
        cash_left += liq_w
    # oro e materie prime
    if gold_w >= 0.03 and by_macro.get("Materie prime e oro") and used < n_max - 2:
        x = by_macro["Materie prime e oro"][0]
        pick(x, "Oro e materie prime", gold_w, "diversifica rispetto ad azioni e obbligazioni nelle fasi di stress")
        used += 1
        drop_held(by_macro["Materie prime e oro"], x, "per oro e materie prime il modello tiene un solo strumento")
    else:
        eq_w += gold_w if gold_w and not by_macro.get("Materie prime e oro") else 0
        cash_left += gold_w if by_macro.get("Materie prime e oro") else 0
    # obbligazioni
    if bond_w > 0 and any(comprabile(x) or x["t"] in held for x in by_macro.get("Obbligazioni", [])):
        k_t, mode = par["obbligazioni"]
        bs = sorted(by_macro["Obbligazioni"], key=lambda x: -(rank(x) + (5 if x["giudizio"] in ("Compra", "Accumula") else 0)))
        if mode == "fisso":  # la taratura preferisce obbligazioni ampie e stabili alla scelta per forza
            fixed = [x for t in BONDS_FIXED for x in bs if x["t"] == t]
            groups = {x["gruppo"] for x in fixed}
            # un ETF obbligazionario già in portafoglio dello stesso tipo e con giudizio non negativo resta al suo posto:
            # cambiarlo con uno simile costerebbe commissioni e imposte senza un vantaggio chiaro
            kept = [x for x in bs if x["t"] in held and x["gruppo"] in groups and x["giudizio"] in ("Compra", "Accumula", "Mantieni")]
            fixed = kept + [x for x in fixed if x["gruppo"] not in {k["gruppo"] for k in kept}]
            bs = fixed + [x for x in bs if x not in fixed] if fixed else bs
        bs = risolvi(bs)
        k = 2 if k_t == 2 and bond_w >= 0.15 and n_max - used >= 4 else 1
        first = bs[0]
        chosen = [first]
        if k == 2:
            second = (bs[1] if mode == "fisso" and len(bs) > 1 and bs[1]["t"] in BONDS_FIXED else
                      next((y for y in bs[1:] if y["gruppo"] != first["gruppo"] and y["giudizio"] not in ("Evita", "Vendi")
                            and rets.corr(first["t"], y["t"]) < 0.8), None))
            if second:
                chosen.append(second)
        for x in chosen:
            pick(x, "Obbligazioni", bond_w / len(chosen),
                 (f"già in portafoglio e del tipo previsto dalle regole ({x['gruppo'].lower()})" if mode == "fisso" and x["t"] in held and x["gruppo"] in groups else
                  f"obbligazioni ampie e stabili, come nel collaudo ({x['gruppo'].lower()})" if mode == "fisso" and x["t"] in BONDS_FIXED else
                  f"miglior punteggio tra le obbligazioni acquistabili ({x['gruppo'].lower()})") if x is first else
                 f"seconda componente poco correlata con {first['t']} ({x['gruppo'].lower()})")
        used += len(chosen)
        for y in [y for y in bs if y not in chosen][:3]:
            discarded.append(dict(t=y["t"], nome=y["nome"], punteggio=y["punteggio"], giudizio=y["giudizio"], motivo="una o due obbligazioni bastano alla quota del profilo"))
    else:
        cash_left += bond_w
    # azioni: base + satelliti
    eq_slots = max(1, n_max - used)
    eq = by_macro.get("Azioni", [])
    core_c = [x for x in eq if x["diversificato"] and x["area"] == "Mondo"]
    sat_share = par["satelliti"]
    sats = []
    sat_pool = []
    sat_vs = []
    frozen = []
    from datetime import date as _date
    oggi = (today or _date.today()).isoformat()
    negativo = ("Vendi", "Evita", "Non adatto")
    rev = revisione if (revisione and revisione.get("data") and revisione.get("quota") == sat_share and revisione.get("n") == par["n"]
                        and oggi < prossima_revisione(revisione["data"], par.get("ribilancia"))) else None
    if any(comprabile(x) or x["t"] in held for x in core_c) and eq_w > 0:
        best = max(x["punteggio"] for x in core_c)
        cost = lambda x: ((x["fondamentali"] or {}).get("costo_annuo") or 0.5, -((x["fondamentali"] or {}).get("patrimonio") or 0))
        pool = sorted([x for x in core_c if x["punteggio"] >= best - 8], key=lambda x: (x["t"] not in held, cost(x)))
        # la base del modello resta la stessa (nello stress test è fissa): cambiarla per pochi punti di punteggio
        # vorrebbe dire vendere la posizione più grande. Si cambia solo con giudizio negativo.
        kept = sorted([x for x in core_c if x["t"] in uscenti and x["giudizio"] not in ("Vendi", "Evita", "Non adatto")],
                      key=lambda x: (x["t"] not in held, cost(x)))
        pool = kept + [x for x in pool if x not in kept]
        pool = risolvi(pool + sorted([x for x in core_c if x not in pool], key=cost))
        core = [pool[0]]
        max_div = profile.get("max_peso_fondo_diversificato", 0.5)
        # satelliti
        sleeve = eq_w * sat_share
        n_sat = min(eq_slots - 1, int(par["n"]), int(sleeve * capital // min_amt))
        exit_at = par["ingresso"] if par["uscita"] is None else par["uscita"]
        base_r = r12(core[0]["t"])

        def rel_ok(x):
            if not par.get("relativo") or base_r is None:
                return True
            r = r12(x["t"])
            return r is not None and r > base_r

        def trend_ok(x):
            tm = x["tecnico"]
            return not par["trend"] or (tm.get("sma200") and tm["prezzo"] > tm["sma200"])

        def eligible(x):
            if x in core_c or not trend_ok(x) or not rel_ok(x):
                return False
            if x["t"] in held:  # isteresi: chi è già dentro resta finché la forza non scende sotto la soglia d'uscita
                return x["giudizio"] not in ("Vendi", "Evita", "Non adatto") and (x.get("forza_relativa") or 0) >= exit_at and x["punteggio"] >= 54
            return x["giudizio"] in ("Compra", "Accumula") and (x.get("forza_relativa") or 0) >= par["ingresso"]
        # conferma: un satellite già nel modello resta finché supera le soglie, come nello stress test (weights_at), e non
        # viene scalzato da uno sfidante pari o appena migliore. `margine_conferma` (punti di merito) allenta la regola.
        margin = profile.get("margine_conferma")
        margin = math.inf if margin is None else float(margin)
        merit = lambda x: rank(x) + (margin if x["t"] in uscenti else 0)
        sat_pool = risolvi(sorted([x for x in eq if eligible(x)], key=lambda x: (-merit(x), -rank(x))))
        for x in eq:  # per le posizioni attuali escluse, il motivo esplicito
            if x["t"] not in held or x in sat_pool or x in core_c:
                continue
            if rev and x["giudizio"] not in negativo and (x["t"] in rev["satelliti"] or x["t"] in rev.get("tenuti", [])):
                continue
            fr = x.get("forza_relativa") or 0
            if not trend_ok(x):
                why = "prezzo sotto la media a 200 sedute: il modello tiene satelliti solo in tendenza positiva"
            elif not rel_ok(x):
                why = f"negli ultimi 12 mesi ha reso {(r12(x['t']) or 0) * 100:+.1f}% contro {base_r * 100:+.1f}% della base {core[0]['t']}: un satellite deve battere la base".replace(".", ",")
            elif x["giudizio"] in ("Vendi", "Evita", "Non adatto"):
                why = f"giudizio {x['giudizio']}"
            elif fr < exit_at:
                why = f"forza relativa al {fr:.0f}° percentile, sotto la soglia di permanenza ({exit_at}°)"
            else:
                why = f"punteggio {x['punteggio']:.0f}, sotto il minimo di 54 per restare satellite"
            discarded.append(dict(t=x["t"], nome=x["nome"], punteggio=x["punteggio"], giudizio=x["giudizio"], motivo=why))
        # settori: fino a `per_settore` satelliti nello stesso settore, entro `max_settore` del portafoglio (pesi sotto)
        per_sec = int(par.get("per_settore") or profile.get("satelliti_per_settore") or 2)
        max_sec = float(par.get("max_settore") or profile.get("max_peso_settore") or 0.10)
        sectors = {}
        if rev:  # tra una revisione e l'altra: stessi satelliti, tranne chi ha un giudizio negativo
            sats = [x for t in rev["satelliti"] for x in eq if x["t"] == t and x["giudizio"] not in negativo]
            n_sat = 0
            for x in sat_pool:
                if x not in sats and x["t"] not in rev.get("tenuti", []):
                    discarded.append(dict(t=x["t"], nome=x["nome"], punteggio=x["punteggio"], giudizio=x["giudizio"],
                                          motivo=f"i satelliti si scelgono alla revisione del {prossima_revisione(rev['data'], par.get('ribilancia'))}"))
        for x in ([] if rev else sat_pool):
            if len(sats) >= n_sat:
                discarded.append(dict(t=x["t"], nome=x["nome"], punteggio=x["punteggio"], giudizio=x["giudizio"], motivo=f"posti satellite esauriti: {', '.join(y['t'] for y in sats)} " + ("sono già nel modello o hanno merito maggiore" if any(y['t'] in uscenti for y in sats) else "hanno merito maggiore")))
                continue
            if x["settore"] and sectors.get(x["settore"], 0) >= per_sec:
                holders = [y for y in sats if y["settore"] == x["settore"]]
                discarded.append(dict(t=x["t"], nome=x["nome"], punteggio=x["punteggio"], giudizio=x["giudizio"],
                                      motivo=f"settore {x['settore'].lower()} già rappresentato da {', '.join(y['t'] for y in holders)} (il modello tiene al massimo {per_sec} satelliti per settore; merito {rank(x):.0f} contro {min(rank(y) for y in holders):.0f})"))
                continue
            rc = rets.corr(core[0]["t"], x["t"])
            if rc > 0.92:
                discarded.append(dict(t=x["t"], nome=x["nome"], punteggio=x["punteggio"], giudizio=x["giudizio"], motivo=f"quasi identico alla base azionaria (correlazione {rc:.2f})".replace(".", ",")))
                continue
            twin = next((s for s in sats if rets.corr(s["t"], x["t"]) > 0.8), None)
            if twin:
                discarded.append(dict(t=x["t"], nome=x["nome"], punteggio=x["punteggio"], giudizio=x["giudizio"], motivo=f"troppo correlato con {twin['t']}"))
                continue
            sats.append(x)
            if x["settore"]:
                sectors[x["settore"]] = sectors.get(x["settore"], 0) + 1
        sat_w = {}
        if rev:
            sat_w = {x["t"]: sleeve * rev["satelliti"][x["t"]] for x in sats}
        elif sats:
            raw = {x["t"]: max(1.0, x["punteggio"] - 50) for x in sats}
            tot = sum(raw.values())
            for x in sats:
                cap = profile.get("max_peso_posizione", 0.1) * (1.5 if x["classe"] != "Azione" else 1)
                sat_w[x["t"]] = min(cap, sleeve * raw[x["t"]] / tot)
            for sec in {x["settore"] for x in sats if x["settore"]}:  # tetto di settore: l'eccesso torna alla base
                ts = [x["t"] for x in sats if x["settore"] == sec]
                tw = sum(sat_w[t] for t in ts)
                if tw > max_sec:
                    for t in ts:
                        sat_w[t] *= max_sec / tw
        # A. posizioni già in portafoglio che passano ancora le soglie da satellite ma sono rimaste senza posto
        # (posti esauriti, settore pieno, correlazione): si tengono senza aumentarle, fuori quota. Venderle per fare
        # spazio costerebbe imposte e commissioni senza che il loro giudizio sia peggiorato. Il loro peso si toglie
        # alla base azionaria, così gli obiettivi del modello restano coerenti con il capitale.
        # Anche questo elenco si decide alla revisione: prima di allora esce solo chi ha un giudizio negativo.
        if rev:
            frozen = [x for x in eq if x["t"] in held and x["t"] in rev.get("tenuti", []) and x not in sats and x["giudizio"] not in negativo]
        else:
            frozen = [x for x in sat_pool if x["t"] in held and x not in sats and x["giudizio"] != "Alleggerisci"]
        frozen, esuberi = limita_tenuti(frozen, held, meta, profile, capital, sleeve * (1 + float(par.get("banda") or 0)) - sum(sat_w.values()))
        for x, motivo in esuberi:
            discarded.insert(0, dict(t=x["t"], nome=x["nome"], punteggio=x["punteggio"], giudizio=x["giudizio"], motivo=motivo))
        if rev and esuberi:
            rev["tenuti"] = [x["t"] for x in frozen]
        rev = rev or (dict(data=oggi, quota=sat_share, n=par["n"], satelliti={t: round(w / sleeve, 6) for t, w in sat_w.items()},
                           tenuti=[x["t"] for x in frozen]) if sleeve > 0 else None)
        frozen_w = sum((held[x["t"]].get("valore") or 0) / capital for x in frozen) if capital else 0
        core_w = max(eq_w * 0.3, eq_w - sum(sat_w.values()) - frozen_w)
        split_min = float(profile.get("soglia_due_basi_eur") or 0)
        if core_w > max_div and eq_slots - len(sats) >= 2 and capital >= split_min:
            issuer = core[0]["nome"].split()[0]
            other = next((x for x in pool[1:] if x["nome"].split()[0] != issuer), None)
            if other:
                core.append(other)
        for i, x in enumerate(core):
            why = ("ETF azionario mondiale a costo più basso tra quelli con punteggio vicino al migliore" + (
                       f"; unica base: sotto {split_min:,.0f} € di capitale (posizioni più liquidità) una seconda base di un altro emittente costerebbe più di quanto protegge".replace(",", ".")
                       if core_w > max_div and capital < split_min else "") if i == 0 else
                   f"seconda base di un altro emittente: nessun fondo oltre il {max_div * 100:.0f}% del portafoglio")
            if (x["t"] in held or x["t"] in uscenti) and i == 0:
                why = f"ETF azionario mondiale già {'in portafoglio' if x['t'] in held else 'base del modello'}: resta la base" + (
                    f"; unica base sotto {split_min:,.0f} € di capitale (posizioni più liquidità)".replace(",", ".") if core_w > max_div and capital < split_min else "")
            pick(x, "Base azionaria", core_w / len(core), why)
        sat_vs = []
        for x in sats:
            rx = r12(x["t"])
            sat_vs.append(dict(t=x["t"], nome=x["nome"], r12=rx, base=core[0]["t"], base_r12=base_r,
                               batte=None if rx is None or base_r is None else rx > base_r))
        for x in sats:
            pick(x, "Satellite", sat_w[x["t"]], f"tra gli strumenti più forti fuori dalla base: punteggio {x['punteggio']:.0f}, {x['gruppo'].lower()}")
    elif eq_w > 0:
        cash_left += eq_w

    # in breve: perché questo strumento e non l'alternativa più vicina (solo fatti che la scelta ha usato davvero)
    byt = {x["t"]: x for x in results}
    giorno = lambda d: f"{d[8:10]}/{d[5:7]}/{d[:4]}"

    def contro(x, y):
        """Motivo, in poche parole, per cui y non è al posto di x."""
        if x.get("indice") and y.get("indice") == x["indice"]:
            return f"{y['t']} segue lo stesso indice" + (": cambiare costerebbe commissioni e tasse senza vantaggio" if x["t"] in held else "")
        if y["punteggio"] < x["punteggio"]:
            return f"{y['t']} ha un punteggio più basso ({y['punteggio']:.0f} contro {x['punteggio']:.0f})"
        if x["t"] in held:
            return f"{y['t']} ha un punteggio simile o migliore ({y['punteggio']:.0f} contro {x['punteggio']:.0f}), ma cambiare costerebbe commissioni e tasse"
        return ""

    def perche(p):
        x, ruolo = byt[p["t"]], p["ruolo"]
        scelti = {q["t"] for q in picks}
        altri = [y for y in cands if y["t"] not in scelti and comprabile(y) and y["giudizio"] not in ("Vendi", "Evita", "Non adatto")]
        ordina = lambda ys: sorted(ys, key=lambda y: (not (x.get("indice") and y.get("indice") == x["indice"]), -y["punteggio"]))
        if ruolo == "Base azionaria":
            testo = "È la base: azioni mondiali in un solo ETF. Ciò che oggi corre di più sta nei satelliti, con un peso piccolo"
            alt = ordina([y for y in altri if y in core_c])
            if alt and rets.corr(x["t"], alt[0]["t"]) > 0.95 and x["t"] in held:
                return f"{testo}. {alt[0]['t']} si muove quasi allo stesso modo: cambiare costerebbe commissioni e tasse senza un vantaggio chiaro."
        elif ruolo == "Satellite":
            testo = f"Scelto alla revisione del {giorno(rev['data'])} tra i più forti fuori dalla base" + (
                f" (oggi forza {x['forza_relativa']:.0f} su 100)" if x.get("forza_relativa") is not None else "")
            alt = [y for y in altri if y in sat_pool or (x.get("indice") and y.get("indice") == x["indice"])]
            alt = ordina([y for y in alt if y["gruppo"] == x["gruppo"]] or alt)
            y = alt[0] if alt else None
            if y and not (x.get("indice") and y.get("indice") == x["indice"]):
                gem = next((s["t"] for s in sats if rets.corr(s["t"], y["t"]) > 0.8), None)
                if rets.corr(core[0]["t"], y["t"]) > 0.92:
                    return f"{testo}. {y['t']} è troppo simile alla base {core[0]['t']}."
                if gem:
                    return f"{testo}. {y['t']} si muove quasi come {gem}: sarebbe un doppione."
                if y["punteggio"] >= x["punteggio"]:
                    return f"{testo}. {y['t']} oggi ha un punteggio più alto, ma i satelliti si cambiano solo alla revisione del {giorno(prossima_revisione(rev['data'], par.get('ribilancia')))}."
        else:
            testo = {"Obbligazioni": "Riduce le oscillazioni; " + p["motivo"].split(";")[0], "Oro e materie prime": "Bilancia azioni e obbligazioni nelle crisi",
                     "Liquidità": "Rende il tasso a breve dell'euro con rischio minimo"}[ruolo]
            alt = ordina([y for y in altri if MACRO.get(y["classe"]) == p["macro"]])
        c = contro(x, alt[0]) if alt else ""
        return f"{testo}. {c}." if c else f"{testo}."
    for p in picks:
        p["perche"] = perche(p) + (f" {sostituzioni[p['t']][0].upper()}{sostituzioni[p['t']][1:]}." if "non disponibile" in sostituzioni.get(p["t"], "") else "")

    # importi, quantità e azioni rispetto al portafoglio attuale
    frozen_w = sum((held[x["t"]].get("valore") or 0) / capital for x in frozen) if capital else 0
    total_w = sum(p["peso"] for p in picks) + cash_left + frozen_w  # le posizioni tenute fuori quota restano fuori dai pesi
    for p in picks:
        p["peso"] = round(p["peso"] / total_w, 4) if total_w else 0
        p["importo"] = round(p["peso"] * capital, 2)
        eur_px = next(iter(eur_prices(series, p["t"], 1).values()), None)
        p["prezzo_eur"] = eur_px
        p["quote"] = math.floor(p["importo"] / eur_px) if eur_px else None
        cur = held.get(p["t"], {}).get("valore", 0.0)
        p["attuale"] = round(cur, 2)
        diff = p["importo"] - cur
        p["differenza"] = round(diff, 2)
        banda = 0 if p["ruolo"] == "Base azionaria" and riallineo_attivo(profile, today) else par.get("banda", 0)
        if abs(diff) < max(ordine_minimo(profile), 0.02 * p["importo"]) or (cur and abs(diff) <= banda * p["importo"]):
            p["azione"] = "Mantenere"
        elif diff > 0:
            f = p["fascia"]
            p["azione"] = "Acquistare" if not cur else "Aumentare"
            if f and not f["dentro"] and p["ruolo"] == "Satellite":
                p["azione"] += " (attendere la fascia)"
            elif p["ruolo"] in ("Base azionaria", "Obbligazioni") and diff > 0.1 * capital:
                p["azione"] += " in 3 tranche mensili"
        else:
            p["azione"] = "Ridurre"
        if diff > 0 and not (meta.get(p["t"]) or {}).get("disponibile", True):  # si possiede ma il broker non lo vende più
            p["azione"] = "Mantenere"
            p["motivo"] += "; non più acquistabile su Trade Republic: si tiene senza aumentarlo"
    out_model = []
    frozen_ts = {x["t"] for x in frozen}
    for t, h in held.items():
        if any(p["t"] == t for p in picks):
            continue
        x = next((r for r in results if r["t"] == t), None)
        g = (x or {}).get("giudizio")
        # sostituto: stesso settore tra i satelliti, altrimenti lo strumento del modello con lo stesso ruolo
        # (per le azioni la base azionaria, che assorbe il peso liberato)
        same = (next((p for p in picks if p["ruolo"] == "Satellite" and h.get("settore") and p["settore"] == h.get("settore")), None)
                or next((p for p in picks if p["macro"] == h.get("macro") and p["ruolo"] != "Satellite"), None)
                or next((p for p in picks if p["macro"] == h.get("macro")), None))
        why = next((d["motivo"] for d in discarded if d["t"] == t), None)
        if why is None and t in frozen_ts:
            why = ""
        elif why is None:
            why = ("storico troppo breve per l'analisi: decidere quando avrà almeno qualche mese di quotazioni" if x is None
                   else (x.get("motivo") or "non adatto al profilo") if (not x["ue"] or x["adeguatezza"] < 35) else "escluso dal profilo")
        nb = ((x or {}).get("tecnico") or {}).get("storico_breve")
        if nb and (nb < 60 or g not in ("Vendi", "Alleggerisci", "Evita", "Non adatto")):
            # quotato da poco: sotto 60 sedute anche la volatilità è una stima incerta, quindi non si vende;
            # fino a 130 sedute si vende solo se il giudizio è negativo (per esempio troppo rischioso per il profilo)
            act = "Tenere senza aumentare"
            why = f"quotato da {nb} sedute: analisi parziale, si tiene senza aumentare" + (" fino a 60 sedute" if nb < 60 else " fino a 130 sedute")
        elif g == "Vendi":
            act = "Vendere"
        elif t in frozen_ts:
            act = "Tenere senza aumentare"
            why = (why + "; " if why else "") + (("scelta alla revisione, resta fino alla prossima: " if revisione and rev is revisione else
                                                  "passa ancora le soglie da satellite (giudizio, forza, punteggio, tendenza): ") +
                                                 "si tiene fuori quota senza aumentarla e si vende solo quando peggiora")
        elif x is None:
            act = "Tenere senza aumentare"
        elif same:
            act = f"Spostare su {same['t']}"
        elif g in ("Alleggerisci", "Evita", "Non adatto"):
            act = "Vendere"
        else:
            act = "Tenere senza aumentare"
        spiegazione = f"{why[0].upper()}{why[1:]}." if why else ""
        cmp_t = same["t"] if same else next((p["t"] for p in picks if p["ruolo"] == "Base azionaria"), None)

        def ret12(tt):
            if not tt or tt not in series:
                return None
            pr = rets.prices(tt)
            v = [pr[d] for d in sorted(pr)]
            return v[-1] / v[-253] - 1 if len(v) >= 253 else None
        keep = act.startswith("Tenere")
        out_model.append(dict(t=t, nome=h["nome"], valore=h["valore"], peso=h["peso"], giudizio=g, azione=act,
                              obiettivo_eur=round(h["valore"], 2) if keep else 0.0, obiettivo_peso=round(h["valore"] / capital, 4) if keep else 0.0,
                              r12=ret12(t), confronto=cmp_t, r12_confronto=ret12(cmp_t),
                              sostituto=same["t"] if same else None, punteggio=(x or {}).get("punteggio"),
                              punteggio_sostituto=same["punteggio"] if same else None,
                              ruolo_sostituto=same["ruolo"] if same else None, motivo=spiegazione,
                              motivo_strumento=(x or {}).get("motivo") or "strumento non analizzato"))
    buys = sum(p["differenza"] for p in picks if p["differenza"] > 0)
    sells = -sum(p["differenza"] for p in picks if p["differenza"] < 0) + sum(o["valore"] for o in out_model if not o["azione"].startswith("Tenere"))
    movimenti = dict(acquisti=round(buys, 2), vendite=round(sells, 2), liquidita=(port or {}).get("liquidita", 0.0),
                     operazioni=sum(1 for p in picks if p["azione"] != "Mantenere") + sum(1 for o in out_model if not o["azione"].startswith("Tenere")))
    model_w = {p["t"]: p["peso"] for p in picks}
    stats = simulate(rets, model_w)
    crisi = crisis_replay(rets, model_w)
    from datetime import date
    piano = transition_plan(picks, out_model, held, meta, profile, par, (port or {}).get("liquidita", 0.0) if port else capital,
                            today or date.today())
    first = {}
    for f in (piano or {}).get("fasi", []):
        for o in f["ordini"]:
            first.setdefault(o["t"], dict(fase=f["fase"], quando=f["quando"]))
    for coll, inside in ((picks, True), (out_model, False)):
        for o in coll:
            o["decisione"] = final_decision(o["azione"], inside, first.get(o["t"]))
    if piano and port and port.get("totale"):
        cur_w = {p["t"]: p["valore"] / port["totale"] for p in port.get("posizioni", [])}
        cur_w["_cash"] = (port.get("liquidita") or 0) / port["totale"]
        mod_w = dict(model_w, _cash=max(0.0, 1 - sum(model_w.values())))
        try:
            piano["confronto"] = transition_compare(rets, cur_w, mod_w)
        except (ValueError, ZeroDivisionError, KeyError):
            piano["confronto"] = None
    lim = None
    try:
        import json
        from pathlib import Path
        tun = json.loads(Path(TUNING_PATH or Path(__file__).resolve().parent / "fa_tuning.json").read_text(encoding="utf-8"))
        lim = tun["profili"][profile.get("rischio", "medio")]["limiti"]
    except (FileNotFoundError, KeyError, ValueError):
        pass
    ref = {}
    for p in picks:
        key = p["ruolo"] if p["ruolo"] != "Satellite" else "Base azionaria"
        first = next(q for q in picks if q["ruolo"] == key)
        ref[first["t"]] = ref.get(first["t"], 0) + p["peso"]
    ref_stats = simulate(rets, ref) if ref and ref != model_w else None
    ter = sum((p["ter"] or 0) * p["peso"] for p in picks if p["classe"] != "Azione")
    areas = {}
    for p in picks:
        areas[p["area"] or "n.d."] = round(areas.get(p["area"] or "n.d.", 0) + p["peso"], 4)
    return dict(capitale=round(capital, 2), fonte_capitale=source, numero_max=n_max, importo_minimo=min_amt,
                revisione=dict(rev, prossima=prossima_revisione(rev["data"], par.get("ribilancia"))) if rev else None,
                quota_satellite=round(sat_share, 3), parametri={k: v for k, v in par.items()}, allocazione_strategica=target, allocazione_tattica={k: round(v, 1) for k, v in tgt.items()},
                tattica=tattica, liquidita_conto=round(cash_left / total_w * capital, 2) if total_w else 0,
                portafoglio=sorted(picks, key=lambda p: (ROLES.index(p["ruolo"]), -p["peso"])), fuori_modello=out_model,
                scartati=discarded[:15], satelliti_vs_base=sat_vs, statistiche=stats, riferimento=ref_stats, costo_annuo_etf=round(ter, 3),
                per_area=dict(sorted(areas.items(), key=lambda kv: -kv[1])),
                osservati=len(results) - len(picks), movimenti=movimenti, crisi_oggi=crisi, piano=piano,
                controllo_rischio=risk_check(stats, port, lim, ref_stats))
