"""Registro dei giudizi: ogni giudizio è salvato prima dell'esito e verificato a 5, 20 e 60 sedute."""
from __future__ import annotations

import json
from bisect import bisect_right
from pathlib import Path

from fa_decision import NEGATIVE, POSITIVE

HORIZONS = (5, 20, 60)


def load(path: Path):
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def append(path: Path, records, rows):
    """Aggiunge i giudizi del giorno; uno solo per strumento e data di seduta base (idempotente)."""
    have = {(r["base"], r["t"]) for r in records}
    new = [r for r in rows if (r["base"], r["t"]) not in have]
    if new:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for r in new:
                fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
    return records + new, len(new)


def _close_on(series, day):
    i = bisect_right(series["d"], day) - 1
    return (series["c"][i], i) if i >= 0 else (None, None)


def verify(records, series, bench_of):
    """Esiti maturati: rendimento dello strumento e del benchmark dalla seduta base a base+h sedute."""
    out = []
    for r in records:
        s = series.get(r["t"])
        if not s:
            continue
        p0, i0 = _close_on(s, r["base"])
        if p0 is None or s["d"][i0] != r["base"]:
            continue
        b = series.get(r.get("bench") or bench_of(r["t"]))
        res = dict(r)
        for h in HORIZONS:
            if i0 + h >= len(s["c"]):
                continue
            day = s["d"][i0 + h]
            rr = s["c"][i0 + h] / p0 - 1
            res[f"r{h}"] = round(rr, 5)
            res[f"d{h}"] = day
            if b and b is not s:
                b0, _ = _close_on(b, r["base"])
                b1, _ = _close_on(b, day)
                if b0 and b1:
                    res[f"x{h}"] = round((1 + rr) / (b1 / b0) - 1, 5)
            dec = r["dec"]
            ex = res.get(f"x{h}", rr)
            if dec in POSITIVE:
                res[f"ok{h}"] = ex > 0
            elif dec in NEGATIVE:
                res[f"ok{h}"] = ex < 0
        out.append(res)
    return out


def summarize(verified):
    """Statistiche per giudizio e orizzonte, più affidabilità delle probabilità di battere il benchmark a 60 sedute."""
    stats = {}
    for h in HORIZONS:
        by = {}
        for r in verified:
            if f"r{h}" not in r:
                continue
            g = by.setdefault(r["dec"], {"n": 0, "ret": 0.0, "ex": 0.0, "nex": 0, "ok": 0, "nok": 0})
            g["n"] += 1
            g["ret"] += r[f"r{h}"]
            if f"x{h}" in r:
                g["ex"] += r[f"x{h}"]
                g["nex"] += 1
            if f"ok{h}" in r:
                g["nok"] += 1
                g["ok"] += bool(r[f"ok{h}"])
        stats[h] = {d: dict(n=g["n"], rendimento_medio=round(g["ret"] / g["n"], 5),
                            extra_medio=round(g["ex"] / g["nex"], 5) if g["nex"] else None,
                            centrati=round(g["ok"] / g["nok"], 4) if g["nok"] else None)
                    for d, g in by.items()}
    # affidabilità: probabilità dichiarata di battere il benchmark a 60 sedute contro l'esito
    pairs = [(r["pb"], 1 if r["x60"] > 0 else 0) for r in verified if "x60" in r and r.get("pb") is not None]
    rel = []
    for lo in (0.0, 0.4, 0.5, 0.6, 0.7):
        hi = {0.0: 0.4, 0.4: 0.5, 0.5: 0.6, 0.6: 0.7, 0.7: 1.01}[lo]
        sel = [(p, y) for p, y in pairs if lo <= p < hi]
        if sel:
            rel.append(dict(fascia=f"{int(lo * 100)}-{int(min(hi, 1) * 100)}%", n=len(sel),
                            prevista=round(sum(p for p, _ in sel) / len(sel), 4),
                            osservata=round(sum(y for _, y in sel) / len(sel), 4)))
    brier = round(sum((p - y) ** 2 for p, y in pairs) / len(pairs), 4) if pairs else None
    return dict(per_orizzonte=stats, affidabilita=rel, brier60=brier, verificati60=len(pairs))
