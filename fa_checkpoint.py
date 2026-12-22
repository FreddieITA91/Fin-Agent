"""Checkpoint: revisione periodica di obiettivo, bisogno dei soldi e perdita sopportabile, con la simulazione di una
quota azionaria diversa.

- config/checkpoint.json nello stato: {"prossimo": "AAAA-MM-GG", "frequenza_mesi": 12, "simula_azioni": 70,
  "simula_profilo": {"esclusioni": [...], "parametri_attivi": {...}}, "storico": [{"data", "obiettivo", "quando_servono", "perdita_max_pct", "decisione"}]}. Senza file la scheda non compare.
- «simula_profilo» (facoltativo): modifiche al profilo valide solo dentro la simulazione, per provare per esempio altre
  obbligazioni insieme alla nuova quota. «simula_nota» le spiega nella pagina.
- La simulazione rifà il portafoglio modello con le stesse regole e gli stessi dati del ciclo, cambiando solo la quota di
  azioni (la differenza va alle obbligazioni). Non tocca il profilo, il modello in uso né il registro.
- fa_storia_lunga.json: cosa è successo dal 1993 con quote diverse di azioni (studio a parte, non ricalcolato qui).
"""
from __future__ import annotations

import copy
import json
from datetime import date
from pathlib import Path

import fa_fisco

ROOT = Path(__file__).resolve().parent
AZ, OB = "Azioni", "Obbligazioni"


def controlla(cfg) -> list:
    """Errori nel file scritto a mano (lista vuota = tutto a posto)."""
    if not isinstance(cfg, dict):
        return ["il file deve contenere un oggetto"]
    err = []
    try:
        date.fromisoformat(str(cfg.get("prossimo")))
    except ValueError:
        err.append("«prossimo» deve essere una data AAAA-MM-GG")
    q = cfg.get("simula_azioni")
    if q is not None and (isinstance(q, bool) or not isinstance(q, (int, float)) or not 0 <= q <= 100):
        err.append("«simula_azioni» deve essere un numero tra 0 e 100")
    sp = cfg.get("simula_profilo")
    if sp is not None and not isinstance(sp, dict):
        err.append("«simula_profilo» deve essere un oggetto")
    elif sp and set(sp) - {"esclusioni", "parametri_attivi"}:
        err.append("«simula_profilo» ammette solo «esclusioni» e «parametri_attivi»")
    elif sp and (not isinstance(sp.get("esclusioni", []), list) or not isinstance(sp.get("parametri_attivi", {}), dict)):
        err.append("in «simula_profilo», «esclusioni» deve essere un elenco e «parametri_attivi» un oggetto")
    st = cfg.get("storico", [])
    if not isinstance(st, list) or any(not isinstance(v, dict) or not v.get("data") for v in st):
        err.append("«storico» deve essere un elenco di voci con «data»")
    return err


def allocazione(target: dict, azioni: float):
    """Stessa allocazione con una quota di azioni diversa: la differenza va alle obbligazioni (o viene da lì).
    None se le obbligazioni non bastano a coprire l'aumento."""
    d = target.get(AZ, 0) - azioni
    if target.get(OB, 0) + d < -1e-9:
        return None
    return dict(target, **{AZ: round(float(azioni), 1), OB: round(target.get(OB, 0) + d, 1)})


def profilo_di_prova(profile: dict, modifiche: dict | None) -> dict:
    """Copia del profilo con le modifiche della simulazione: le esclusioni si aggiungono, i parametri si sovrappongono."""
    p, m = copy.deepcopy(profile), modifiche or {}
    if m.get("esclusioni"):
        p["esclusioni"] = list(dict.fromkeys(list(p.get("esclusioni") or []) + list(m["esclusioni"])))
    if m.get("parametri_attivi"):
        p["parametri_attivi"] = dict(p.get("parametri_attivi") or {}, **m["parametri_attivi"])
    return p


def _costi(advice):
    p = advice.get("piano") or {}
    ordini = [o for f in p.get("fasi", []) for o in f["ordini"]]
    tot = lambda tipo: round(sum(o["importo"] for o in ordini if o["tipo"] == tipo), 2)
    return dict(ordini=len(ordini), vendite=tot("vendita"), acquisti=tot("acquisto"), commissioni=p.get("commissioni"),
                imposte=p.get("imposte_stimate"), imposte_complete=p.get("imposte_complete", True))


def quote_effettive(advice, held: dict) -> dict:
    """Quota di azioni sul capitale: oggi, obiettivo e dopo gli ordini del piano. La banda di tolleranza lascia ferme le
    posizioni vicine al loro peso, quindi il risultato degli ordini può restare lontano dall'obiettivo."""
    cap = advice.get("capitale") or 0
    if not cap:
        return {}
    azione = {t for t, h in held.items() if h.get("macro") == AZ} | {p["t"] for p in advice["portafoglio"] if p.get("macro") == AZ}
    ora = sum((held[t].get("valore") or 0) for t in azione if t in held)
    dopo = ora + sum(o["importo"] * (1 if o["tipo"] == "acquisto" else -1)
                     for f in (advice.get("piano") or {}).get("fasi", []) for o in f["ordini"] if o["t"] in azione)
    ob = sum(p["importo"] for p in advice["portafoglio"] if p["t"] in azione) + sum(o["obiettivo_eur"] for o in advice["fuori_modello"] if o["t"] in azione)
    return dict(ora=round(ora / cap, 4), obiettivo=round(ob / cap, 4), dopo=round(dopo / cap, 4))


def completamento(advice, held: dict, azioni: float, quote: dict, commissione=1.0) -> dict | None:
    """Vendita ulteriore della base azionaria per arrivare davvero alla quota voluta, quando gli ordini del piano non
    bastano. Imposta stimata sul prezzo medio di carico; None se lo scarto è entro 2 punti o la base non è in portafoglio."""
    cap = advice.get("capitale") or 0
    eccesso = quote.get("dopo", 0) - azioni / 100
    base = max((held[p["t"]] for p in advice["portafoglio"] if p["ruolo"] == "Base azionaria" and p["t"] in held),
               key=lambda h: h.get("valore") or 0, default=None)
    if eccesso <= 0.02 or not base or not base.get("valore"):
        return None
    venduto = sum(o["importo"] for f in (advice.get("piano") or {}).get("fasi", []) for o in f["ordini"]
                  if o["t"] == base["t"] and o["tipo"] == "vendita")
    importo = round(min(eccesso * cap, max(0.0, base["valore"] - venduto)), 2)
    gain = importo * (1 - base["costo"] / base["valore"]) if base.get("costo") else None
    return dict(t=base["t"], nome=base.get("nome"), importo=importo, plusvalenza=None if gain is None else round(gain, 2),
                imposta=None if gain is None else round(max(0.0, gain) * fa_fisco.natura(base.get("meta"))["aliquota"], 2),
                commissione=commissione, azioni_finali=round(quote["dopo"] - importo / cap, 4))


def _statistiche(advice):
    s = advice.get("statistiche") or {}
    return {k: v for k, v in s.items() if isinstance(v, (int, float, str)) or v is None}


def simula(costruisci, target: dict, azioni: float, attuale: dict, port=None, meta=None) -> dict | None:
    """`costruisci(allocazione)` restituisce il consiglio completo (fa_advisor.build) per quell'allocazione; `attuale` è
    quello del ciclo. Il confronto è fra i due piani: solo la differenza è dovuta al cambio di quota."""
    alt = allocazione(target, azioni)
    if alt is None or alt == target:
        return None
    nuovo = costruisci(copy.deepcopy(alt))
    held = {p["t"]: dict(p, meta=(meta or {}).get(p["t"])) for p in (port or {}).get("posizioni", [])}

    def obiettivi(a):
        out = {p["t"]: dict(nome=p["nome"], ruolo=p["ruolo"], eur=p["importo"]) for p in a["portafoglio"]}
        for o in a["fuori_modello"]:
            out[o["t"]] = dict(nome=o["nome"], ruolo="Fuori modello", eur=o["obiettivo_eur"])
        return out
    a, b = obiettivi(attuale), obiettivi(nuovo)
    righe = []
    for t in list(dict.fromkeys(list(a) + list(b))):
        x, y = a.get(t), b.get(t)
        righe.append(dict(t=t, nome=(y or x)["nome"], ruolo=(y or x)["ruolo"], ora=round((held.get(t) or {}).get("valore") or 0, 2),
                          oggi=(x or {}).get("eur", 0.0), nuovo=(y or {}).get("eur", 0.0),
                          differenza=round((y or {}).get("eur", 0.0) - (x or {}).get("eur", 0.0), 2)))
    righe.sort(key=lambda r: -abs(r["differenza"]))
    cap = attuale.get("capitale") or 0
    quote = quote_effettive(nuovo, held)
    return dict(azioni_da=target.get(AZ, 0), azioni_a=alt[AZ], allocazione=alt, capitale=cap, righe=righe,
                fasi=(nuovo.get("piano") or {}).get("fasi", []), costi_oggi=_costi(attuale), costi_nuovo=_costi(nuovo),
                quote_oggi=quote_effettive(attuale, held), quote_nuovo=quote,
                completamento=completamento(nuovo, held, alt[AZ], quote, (nuovo.get("piano") or {}).get("commissione_ordine", 1.0)),
                statistiche_oggi=_statistiche(attuale), statistiche_nuovo=_statistiche(nuovo))


def scheda(cfg, oggi: date, target: dict, simulazione=None, storia=None) -> dict | None:
    if not cfg:
        return None
    err = controlla(cfg)
    if err:
        return dict(errori=err)
    pros = date.fromisoformat(cfg["prossimo"])
    return dict(prossimo=cfg["prossimo"], giorni=(pros - oggi).days, frequenza_mesi=cfg.get("frequenza_mesi") or 12,
                azioni=target.get(AZ), storico=sorted(cfg.get("storico") or [], key=lambda v: v["data"], reverse=True),
                simulazione=simulazione, storia=storia)


def build(cfg, oggi, target, costruisci, attuale, port=None, meta=None):
    """Tutto ciò che serve alla scheda. Un errore nella simulazione non nasconde la data e le domande."""
    if not cfg or controlla(cfg):
        return scheda(cfg, oggi, target)
    try:
        storia = json.loads((ROOT / "fa_storia_lunga.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        storia = None
    sim, guasto = None, None
    if cfg.get("simula_azioni") is not None:
        try:
            sim = simula(costruisci, target, cfg["simula_azioni"], attuale, port, meta)
            if sim and cfg.get("simula_nota"):
                sim["nota"] = str(cfg["simula_nota"])
        except Exception as exc:  # noqa: BLE001
            guasto = f"{type(exc).__name__}: {exc}"[:200]
    out = scheda(cfg, oggi, target, sim, storia)
    if guasto:
        out["simulazione_errore"] = guasto
    return out
