"""Verifica di una configurazione nelle quattro prove, con porta statistica di adozione.

Nasce dalla sessione 2026-12-14 del consiglio delle AI (proposte claude-1-1, claude-1-2/chatgpt-1-1, claude-1-3).

1. Identità (claude-1-2, chatgpt-1-1): ogni risultato porta con sé parametri completi, obiettivo, universo,
   date, versione del codice e data dei dati, così studio, taratura e pagina parlano della stessa cosa.
2. Quattro prove: intero periodo e dal 2019, con azioni singole (correzione di sopravvivenza 3% l'anno) e con
   soli ETF come satelliti, sempre contro il passivo con la stessa allocazione.
3. Porta statistica (claude-1-1): bootstrap a blocchi circolari, in coppia sulle stesse sedute, dei differenziali
   giornalieri attivo meno passivo. Il livello è corretto per il numero di varianti provate (Bonferroni).
   Una variante passa solo se in TUTTE e quattro le prove:
     - «più rendimento»: estremo inferiore del differenziale annuo > 0, oppure
     - «stesso rendimento, meno ribasso»: estremo inferiore > -MARGINE e ribasso massimo minore di almeno 3 punti.
   Criteri, blocchi e repliche sono fissati qui, prima di vedere i risultati.
4. Attrito (chatgpt-1-2): la porta si ripete (a) con costo per operazione triplicato (0,3%) e (b) con esecuzione ritardata
   di una seduta (segnale alla data di ribilancio, ordine il giorno dopo, passivo con lo stesso ritardo; nessun dato futuro).
   Resta fuori la transizione dal portafoglio attuale (dipende da dati personali: si misura nello stato privato).

Uso:
  python fa_verifica.py --cache bt_cache.json.gz --profile ../stato/config/profilo.json --out verifica.json
"""
from __future__ import annotations

import argparse
import itertools
import json
import subprocess
import time
from datetime import date
from pathlib import Path

import numpy as np

import fa_backtest as B

ROOT = Path(__file__).resolve().parent

# Criteri fissati prima del collaudo (non si cambiano dopo aver visto i risultati)
ALPHA = 0.10            # livello unilaterale complessivo
BLOCCO = 126            # sedute per blocco (circa 6 mesi): conserva la dipendenza temporale
REPLICHE = 5000
MARGINE = 0.005         # non inferiorità del rendimento per il ramo «meno ribasso»: -0,5 punti l'anno
DD_MIGLIORE = 0.03      # ribasso massimo minore di almeno 3 punti (come beats() della taratura)
COSTO_BASE, COSTO_ATTRITO = 0.001, 0.003
SENSIBILITA_BLOCCHI = (63, 126, 252)

# Le 32 varianti dello studio delle impostazioni (fa_studio_attivo.json)
VARIANTI = dict(satelliti=[0.1, 0.2, 0.3, 0.4], n=[5, 8], ribilancia=[21, 63], relativo=[False, True])


def bootstrap_lb(diff, q, blocco=BLOCCO, repliche=REPLICHE, seed=0):
    """Quantile q della media annualizzata di diff (differenziali giornalieri) con bootstrap a blocchi circolari."""
    diff = np.asarray(diff, dtype=float)
    n = len(diff)
    rng = np.random.default_rng(seed)
    k = -(-n // blocco)
    starts = rng.integers(0, n, size=(repliche, k))
    idx = (starts[:, :, None] + np.arange(blocco)[None, None, :]).reshape(repliche, -1)[:, :n] % n
    means = diff[idx].mean(axis=1) * 252
    return float(np.quantile(means, q)), float(diff.mean() * 252)


def differenziali(sim, ref):
    """Rendimenti logaritmici giornalieri attivo meno passivo, sulle stesse sedute."""
    if sim["i"][0] != ref["i"][0]:
        raise ValueError("attivo e passivo devono partire dalla stessa seduta")
    n = min(len(sim["v"]), len(ref["v"]))
    return np.diff(np.log(sim["v"][:n])) - np.diff(np.log(ref["v"][:n]))


def esito_prova(sim, ref, m, mref, q, blocco=BLOCCO, seed=0):
    lb, media = bootstrap_lb(differenziali(sim, ref), q, blocco, seed=seed)
    piu = lb > 0
    sicuro = lb > -MARGINE and abs(m["dd"]) <= abs(mref["dd"]) - DD_MIGLIORE
    return dict(diff_annuo=round(media * 100, 2), estremo_inf=round(lb * 100, 2), piu_rendimento=bool(piu),
                meno_ribasso=bool(sicuro), passa=bool(piu or sicuro))


def versione_codice():
    try:
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip() or None
    except OSError:
        return None


def prepara(cache: Path):
    data = B.load(cache)
    mk = B.Market(data)
    pp = B.Prepared(mk)
    pp.haircut = B.HAIRCUT
    pp_etf = B.Prepared.__new__(B.Prepared)
    pp_etf.__dict__.update(pp.__dict__)
    pp_etf.only_etf, pp_etf.eqrank, pp_etf.corr, pp_etf.haircut = True, {}, {}, 0.0
    for i in pp.dates:
        pp_etf._rank(i, pp.feats[i], pp.core)
    return data, mk, pp, pp_etf


PROVE = (("intero_azioni", False, None), ("intero_etf", True, None), ("2019_azioni", False, "2019-01-02"), ("2019_etf", True, "2019-01-02"))


def quattro_prove(mk, pp, pp_etf, P, tgt, m_test, costo=COSTO_BASE, blocchi=(BLOCCO,), cache_rif=None, ritardo=0):
    """Metriche e porta nelle quattro prove. m_test = numero di varianti provate (correzione per prove multiple)."""
    q = ALPHA / max(1, m_test)
    out, passa = {}, True
    cache_rif = {} if cache_rif is None else cache_rif
    for nome, etf, dal in PROVE:
        p = pp_etf if etf else pp
        start = next(i for i, d in enumerate(mk.days) if d >= dal) if dal else None
        rk = (nome, costo, ritardo)
        if rk not in cache_rif:
            ref = B.simulate(p, B.PASSIVE, tgt, start=start, cost=costo, ritardo=ritardo)
            cache_rif[rk] = (ref, B.metrics(ref, mk))
        ref, mref = cache_rif[rk]
        sim = B.simulate(p, P, tgt, start=start, cost=costo, ritardo=ritardo)
        m = B.metrics(sim, mk, ref)
        porte = {str(b): esito_prova(sim, ref, m, mref, q, b) for b in blocchi}
        principale = porte[str(blocchi[0])] if str(BLOCCO) not in porte else porte[str(BLOCCO)]
        passa = passa and principale["passa"]
        out[nome] = dict(cagr=round(m["cagr"] * 100, 2), dd=round(m["dd"] * 100, 1), vol=round(m["vol"] * 100, 2),
                         rotazione=round(m["rotazione"], 2), tasse_annue=round(m["tasse_annue"] * 100, 2),
                         batte_3a=round((m["batte_passivo_3a"] or 0) * 100, 1),
                         passivo=dict(cagr=round(mref["cagr"] * 100, 2), dd=round(mref["dd"] * 100, 1)),
                         porta=principale, sensibilita_blocchi=porte if len(blocchi) > 1 else None)
    return dict(prove=out, passa_porta=passa, prove_vinte_puntuali=sum(v["cagr"] > v["passivo"]["cagr"] for v in out.values()))


def run(cache: Path, profile: Path | None, out: Path):
    t0 = time.time()
    obiettivo, attivi, propria = "crescita", None, None
    if profile and profile.exists():
        prof = json.loads(profile.read_text(encoding="utf-8"))
        obiettivo = prof.get("obiettivo") or obiettivo
        attivi = prof.get("parametri_attivi")
        if attivi and prof.get("scelta_automatica"):
            try:
                attivi = dict(attivi, **json.loads((profile.parent.parent / "taratura" / "scelta.json").read_text(encoding="utf-8"))["in_uso"])
            except (OSError, KeyError, ValueError):
                pass
        propria = prof.get("allocazione_obiettivo")
    data, mk, pp, pp_etf = prepara(cache)
    tgt = B.target("medio", obiettivo, propria)
    base = dict(B.PASSIVE, satelliti=0.2, n=8, ingresso=60, uscita=None, trend=True, ribilancia=63, tattica=0,
                obbligazioni=(2, "forza"), banda=0.5, relativo=False)
    if attivi:
        attivi = dict(attivi, obbligazioni=tuple(attivi["obbligazioni"]))
    varianti = [dict(base, **dict(zip(VARIANTI, v))) for v in itertools.product(*VARIANTI.values())]
    m_test = len(varianti)
    rif = {}
    report = dict(generato=date.today().isoformat(), codice=versione_codice(), dati=data.get("scaricato"),
                  dati_dal=mk.days[mk.start], dati_al=mk.days[-1], strumenti_simulati=len(mk.tickers),
                  obiettivo=obiettivo, allocazione=tgt, correzione_sopravvivenza=B.HAIRCUT,
                  criteri=dict(alpha=ALPHA, prove_multiple=m_test, quantile=ALPHA / m_test, blocco=BLOCCO, repliche=REPLICHE,
                               margine_non_inferiorita=MARGINE, ribasso_migliore=DD_MIGLIORE,
                               costo_base=COSTO_BASE, costo_attrito=COSTO_ATTRITO, ritardo_attrito_sedute=1, regola="4 prove su 4"),
                  configurazioni={}, varianti=[])
    nominate = [("in_uso_profilo", attivi), ("studio_scelta_n8", base), ("candidato_satelliti_10", dict(base, satelliti=0.1)),
                ("taratura_attuali", dict(B.BASELINE)), ("taratura_tarati", None)]
    try:
        tun = json.loads((profile.parent.parent / "taratura" / "fa_tuning.json").read_text(encoding="utf-8"))
        tt = dict(tun["profili"]["medio"]["scelti"])
        tt["obbligazioni"] = tuple(tt["obbligazioni"])
        nominate[-1] = ("taratura_tarati", tt)
    except (OSError, KeyError, AttributeError, ValueError):
        pass
    for nome, P in nominate:
        if not P:
            continue
        r = quattro_prove(mk, pp, pp_etf, P, tgt, m_test, blocchi=SENSIBILITA_BLOCCHI, cache_rif=rif)
        r_att = quattro_prove(mk, pp, pp_etf, P, tgt, m_test, costo=COSTO_ATTRITO, cache_rif=rif)
        r_rit = quattro_prove(mk, pp, pp_etf, P, tgt, m_test, ritardo=1, cache_rif=rif)
        sintesi = lambda x: dict(passa_porta=x["passa_porta"], diff=[v["porta"]["diff_annuo"] for v in x["prove"].values()],
                                 estremi=[v["porta"]["estremo_inf"] for v in x["prove"].values()],
                                 cagr=[v["cagr"] for v in x["prove"].values()], passivo=[v["passivo"]["cagr"] for v in x["prove"].values()])
        report["configurazioni"][nome] = dict(parametri=B.canon(P), **r,
                                              attrito=dict(passa_porta=r_att["passa_porta"] and r_rit["passa_porta"],
                                                           diff=[v["porta"]["diff_annuo"] for v in r_att["prove"].values()],
                                                           costi_x3=sintesi(r_att), ritardo_1_seduta=sintesi(r_rit)))
        print(nome, r["passa_porta"], [(k, v["cagr"], v["passivo"]["cagr"], v["porta"]["estremo_inf"]) for k, v in r["prove"].items()], flush=True)
    for P in varianti:
        r = quattro_prove(mk, pp, pp_etf, P, tgt, m_test, cache_rif=rif)
        report["varianti"].append(dict(satelliti=P["satelliti"], n=P["n"], ribilancia=P["ribilancia"], relativo=P["relativo"],
                                       passa_porta=r["passa_porta"], prove_vinte_puntuali=r["prove_vinte_puntuali"],
                                       **{k: dict(cagr=v["cagr"], diff=v["porta"]["diff_annuo"], lb=v["porta"]["estremo_inf"], dd=v["dd"])
                                          for k, v in r["prove"].items()}))
    report["varianti_che_passano"] = sum(v["passa_porta"] for v in report["varianti"])
    report["varianti_4_su_4_puntuali"] = sum(v["prove_vinte_puntuali"] == 4 for v in report["varianti"])
    report["durata_s"] = round(time.time() - t0, 1)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=lambda o: list(o) if isinstance(o, tuple) else str(o)), encoding="utf-8")
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--profile", type=Path)
    ap.add_argument("--out", type=Path, default=ROOT / "fa_verifica.json")
    a = ap.parse_args()
    run(a.cache, a.profile, a.out)


if __name__ == "__main__":
    main()
