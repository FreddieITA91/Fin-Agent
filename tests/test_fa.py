"""Test offline dei motori FinAgent (nessuna chiamata di rete)."""
import gzip
import json
import math
import os
import random
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("FA_CONSIGLIO_PR", "0")  # nessuna chiamata a GitHub nei test
os.environ.setdefault("FA_NOTIFICHE", "0")  # nessuna notifica nei test del ciclo

import fa_advisor as Adv  # noqa: E402
import fa_analysis as A  # noqa: E402
import fa_decision as D  # noqa: E402
import fa_ledger as L  # noqa: E402
import fa_page  # noqa: E402
import fa_portfolio as P  # noqa: E402


def dates(n, start=date(2021, 1, 4)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def walk(n, drift, vol=0.01, seed=1, start=100.0):
    rnd = random.Random(seed)
    c = [start]
    for _ in range(n - 1):
        c.append(c[-1] * math.exp(drift + vol * rnd.gauss(0, 1)))
    return c


def series(c):
    d = dates(len(c))
    return {"d": d, "c": c, "p": c, "v": [0] * len(c), "valuta": "EUR"}


class Analysis(unittest.TestCase):
    def test_uptrend_scores_above_downtrend(self):
        up = A.tech_metrics(walk(400, 0.001, seed=2))
        down = A.tech_metrics(walk(400, -0.001, seed=2))
        self.assertGreater(up["trend"], 50)
        self.assertLess(down["trend"], 50)
        self.assertGreater(up["composito"], down["composito"])
        self.assertGreater(up["tecnico"], down["tecnico"])

    def test_metrics_use_only_past_prices(self):
        c = walk(500, 0.0005, seed=3)
        a = A.tech_metrics(c[:300])
        b = A.tech_metrics(c[:300] + [x * 3 for x in c[300:]][:0])
        self.assertEqual(a, b)
        changed = c[:300] + [1.0] * 200
        self.assertEqual(A.tech_metrics(changed[:300]), a)

    def test_rsi_bounds(self):
        self.assertEqual(A.rsi([float(i) for i in range(1, 100)]), 100.0)
        r = A.rsi(walk(200, 0, seed=4))
        self.assertTrue(0 <= r <= 100)

    def test_percentiles_and_fundamentals(self):
        p = D.percentiles({"a": 1, "b": 2, "c": 3, "d": 4})
        self.assertLess(p["a"], p["b"])
        self.assertLess(p["c"], p["d"])
        eq = {t: "Tecnologia" for t in "ABCDEF"}
        quotes = {t: {"forwardPE": 10 + i * 5, "regularMarketPrice": 100} for i, t in enumerate("ABCDEF")}
        funds = {t: {"returnOnEquity": 0.05 * i, "targetMeanPrice": 110, "numberOfAnalystOpinions": 5} for i, t in enumerate("ABCDEF")}
        fs = A.fundamental_scores(eq, quotes, funds)
        self.assertGreater(fs["A"]["valutazione"], fs["F"]["valutazione"])  # P/E più basso = migliore
        self.assertGreater(fs["F"]["qualita"], fs["A"]["qualita"])
        self.assertAlmostEqual(fs["A"]["potenziale_analisti"], 0.10)

    def test_sentiment(self):
        good = [{"titolo": "Shares surge after company beats estimates"}]
        bad = [{"titolo": "Stock plunges on fraud probe"}]
        self.assertGreater(A.sentiment(good)[0], 50)
        self.assertLess(A.sentiment(bad)[0], 50)


class Decision(unittest.TestCase):
    def test_calibration_detects_persistent_momentum(self):
        # strumenti con drift persistente: i più forti devono battere il benchmark più spesso
        sers, meta = {}, {}
        for i in range(12):
            drift = (i - 6) * 0.0004
            sers[f"T{i}"] = series(walk(900, drift, vol=0.008, seed=10 + i))
            meta[f"T{i}"] = {"classe": "Azione", "bench": "B"}
        sers["B"] = series(walk(900, 0.0, vol=0.006, seed=99))
        cal = D.calibrate(sers, meta, lambda t: "B", sers["B"]["d"], step=10)
        rows = cal["tabella"]["azionario"]
        self.assertGreater(rows["80-100"]["p_x60"], rows["0-20"]["p_x60"])
        hit = D.lookup(cal, "azionario", 90)
        self.assertEqual(hit["fascia"], "80-100")

    def test_decision_thresholds_and_weight_cap(self):
        self.assertEqual(D.decide(70, False, None, 0.1, 80, False)[0], "Compra")
        self.assertEqual(D.decide(70, False, None, 0.1, 80, True)[0], "Osserva")
        self.assertEqual(D.decide(70, False, None, 0.1, 80, False, eu=False)[0], "Osserva")
        self.assertEqual(D.decide(40, False, None, 0.1, 80, False)[0], "Evita")
        self.assertEqual(D.decide(70, False, None, 0.1, 20, False)[0], "Non adatto")
        self.assertEqual(D.decide(70, True, 0.05, 0.1, 80, False)[0], "Accumula")
        self.assertEqual(D.decide(70, True, 0.20, 0.1, 80, False)[0], "Alleggerisci")
        self.assertEqual(D.decide(35, True, 0.05, 0.1, 80, False)[0], "Vendi")

    def test_target_allocation_sums_to_100(self):
        for obj in ("crescita", "reddito", "bilanciato", "preservazione"):
            for risk in ("basso", "medio", "alto"):
                for h in (1, 5, 10):
                    a = D.target_allocation({"obiettivo": obj, "rischio": risk, "orizzonte_anni": h})
                    self.assertAlmostEqual(sum(a.values()), 100, delta=0.5)
                    self.assertTrue(all(v >= 0 for v in a.values()))

    def test_buy_and_hold_backtest_matches_price(self):
        c = walk(700, 0.0004, seed=5)
        stats, _ = D.backtest(c, "Acquista e mantieni", 1, len(c), cost=0)
        years = (len(c) - 1) / 252
        self.assertAlmostEqual(stats["cagr"], (c[-1] / c[0]) ** (1 / years) - 1, places=3)
        choice = D.choose_strategy(c, "medio")
        self.assertIn(choice["scelta"], D.STRATEGIES)

    def test_profile_fit_penalises_volatility(self):
        inst = {"t": "X", "classe": "ETF azionario"}
        calm = {"vol1a": 0.10, "dd_max_1a": -0.1}
        wild = {"vol1a": 0.60, "dd_max_1a": -0.5}
        prof = dict(D.DEFAULT_PROFILE, rischio="basso")
        self.assertGreater(D.profile_fit(prof, inst, calm, None)[0], D.profile_fit(prof, inst, wild, None)[0])
        self.assertEqual(D.profile_fit(dict(prof, esclusioni=["X"]), inst, calm, None)[0], 0)


class Ledger(unittest.TestCase):
    def test_append_is_idempotent_and_verifies(self):
        s = series(walk(120, 0.002, seed=7))
        b = series(walk(120, 0.0, seed=8))
        rows = [dict(base=s["d"][10], t="X", dec="Compra", s=70, pb=0.6, px=s["c"][10], bench="B", port=False)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "giudizi.jsonl"
            recs, n1 = L.append(path, [], rows)
            recs, n2 = L.append(path, L.load(path), rows)
            self.assertEqual((n1, n2, len(recs)), (1, 0, 1))
        v = L.verify(recs, {"X": s, "B": b}, lambda t: "B")
        self.assertAlmostEqual(v[0]["r20"], s["c"][30] / s["c"][10] - 1, places=4)
        self.assertIn("ok60", v[0])
        summ = L.summarize(v)
        self.assertEqual(summ["per_orizzonte"][5]["Compra"]["n"], 1)


class Portfolio(unittest.TestCase):
    def test_eur_conversion_and_weights(self):
        usd = series([100.0] * 300)
        usd["valuta"] = "USD"
        fx = series([1.25] * 300)
        sers = {"AAA": usd, "EURUSD=X": fx}
        meta = {"AAA": {"nome": "A", "classe": "Azione", "area": "USA", "settore": "Tecnologia"}}
        port = {"liquidita_eur": 200, "posizioni": [{"ticker": "AAA", "quantita": 10, "prezzo_medio": 80}]}
        out = P.analyze(port, sers, meta, {}, D.DEFAULT_PROFILE, D.target_allocation(D.DEFAULT_PROFILE))
        self.assertAlmostEqual(out["totale"], 1000.0)          # 10*100/1.25 + 200
        self.assertAlmostEqual(out["posizioni"][0]["peso"], 0.8)
        self.assertAlmostEqual(out["posizioni"][0]["risultato"], 160.0)


    def test_horizons_and_sparkline_in_eur(self):
        usd = series([100.0] * 299 + [110.0])
        usd["valuta"] = "USD"
        fx = series([1.25] * 299 + [1.375])
        sers = {"AAA": usd, "EURUSD=X": fx}
        perf = P.performance(usd, sers)
        self.assertEqual(list(perf), ["g", "s", "m", "t", "x", "a"])
        self.assertTrue(all(v == 0 for v in perf.values()))      # +10% in dollari, dollaro -10%: fermo in euro
        last = usd["d"][-1]
        sp = P.sparkline(usd, sers, {last: [101, 104, 107, 109]})
        self.assertEqual(len(sp["c"]), 253)
        self.assertEqual((sp["g"][0], sp["g"][-1], len(sp["g"])), (80.0, 80.0, 6))  # chiusura prima + 4 prezzi + chiusura
        self.assertNotIn("g", P.sparkline(usd, sers, {"2020-01-01": [101, 104, 107, 109]}))  # altra seduta: ignorata
        self.assertIsNone(P.sparkline({"p": [10, 11], "d": [None, None], "valuta": "EUR"}, sers))
        self.assertEqual(P.performance({"p": [10, 11], "d": [None, None], "valuta": "EUR"}, sers), {"g": 0.1})

    def test_intraday_groups_prices_by_session(self):
        import fa_research as R

        class Fake:
            def get(self, url):
                return json.dumps({"chart": {"result": [{"meta": {"gmtoffset": 3600}, "timestamp": [1765787400, 1765789200, 1765873800],
                                  "indicators": {"quote": [{"close": [10.0, None, 11.0]}]}}]}})
        self.assertEqual(R.intraday(Fake(), "AAA"), {"2025-12-15": [10.0], "2025-12-16": [11.0]})


class Page(unittest.TestCase):
    def test_encrypt_roundtrip_and_refusal(self):
        data = {"versione": "x", "strumenti": []}
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            os.environ.pop("FA_PAGE_KEY", None)
            with self.assertRaises(SystemExit):
                fa_page.publish(data, site)
            self.assertFalse((site / "data.json").exists())
            os.environ["FA_PAGE_KEY"] = "frase-di-prova-lunga"
            try:
                self.assertEqual(fa_page.publish(data, site), "encrypted")
            finally:
                os.environ.pop("FA_PAGE_KEY")
            blob = json.loads((site / "data.enc").read_text())
            self.assertEqual(json.loads(gzip.decompress(fa_page.decrypt(blob, "frase-di-prova-lunga"))), data)
            self.assertFalse((site / "data.json").exists())
            self.assertTrue((site / "index.html").exists())


class Scanner(unittest.TestCase):
    def test_acronyms_are_case_sensitive(self):
        import fa_scanner
        r = fa_scanner.words_re(["AI", "chip", "fed"])
        self.assertTrue(r.search("AI boom lifts chip makers"))
        self.assertFalse(r.search("Bonus ai giovani"))
        self.assertFalse(r.search("FedEx results"))

    def test_seasonality_detects_strong_month(self):
        import fa_scanner
        months, b, px, pb = [], [], 100.0, 100.0
        for y in range(2005, 2025):
            for m in range(1, 13):
                px *= 1.05 if m == 3 else 0.999
                pb *= 1.001
                months.append((f"{y}-{m:02d}", px)); b.append((f"{y}-{m:02d}", pb))
        st = fa_scanner.seasonality_table(months, b)
        self.assertGreater(st[3]["extra"], 0.04)
        self.assertEqual(st[3]["batte"], 1.0)
        self.assertLess(st[7]["extra"], 0)

    def test_ols_recovers_coefficients(self):
        import random
        import fa_scanner
        rnd = random.Random(3)
        x1 = [rnd.gauss(0, 1) for _ in range(300)]
        x2 = [rnd.gauss(0, 1) for _ in range(300)]
        y = [0.5 + 2 * a - 1 * b + rnd.gauss(0, 0.01) for a, b in zip(x1, x2)]
        beta, r2 = fa_scanner.ols(y, [x1, x2])
        self.assertAlmostEqual(beta[1], 2, places=2)
        self.assertAlmostEqual(beta[2], -1, places=2)
        self.assertGreater(r2, 0.99)


class Advisor(unittest.TestCase):
    def setUp(self):
        import fa_advisor
        self.adv = fa_advisor
        specs = [("CORE1", "ETF azionario", "Mondo", True, "", 80, "Compra"), ("CORE2", "ETF azionario", "Mondo", True, "", 78, "Compra"),
                 ("TECH1", "Azione", "USA", False, "Tecnologia", 90, "Compra"), ("TECH2", "Azione", "USA", False, "Tecnologia", 88, "Compra"),
                 ("HLTH", "Azione", "USA", False, "Salute", 85, "Compra"), ("FIN", "Azione", "Europa", False, "Finanza", 70, "Compra"),
                 ("WEAK", "Azione", "USA", False, "Energia", 40, "Evita"), ("BOND1", "ETF obbligazionario", "Eurozona", True, "", 75, "Compra"),
                 ("BOND2", "ETF obbligazionario", "Mondo", True, "", 70, "Compra"), ("MM", "Monetario", "Eurozona", True, "", 70, "Compra"),
                 ("GOLD", "Materie prime", "Globale", False, "", 70, "Compra")]
        self.series, self.results, self.meta = {}, [], {}
        for k, (t, cl, area, div, sett, sc, g) in enumerate(specs):
            c = walk(400, 0.0003, 0.01, seed=k + 10)
            self.series[t] = dict(series(c), valuta="EUR")
            self.meta[t] = dict(t=t, nome=t, classe=cl, gruppo=cl + area, area=area, settore=sett, ue=True, diversificato=div)
            tm = dict(prezzo=c[-1], vol1a=0.15 if cl != "Monetario" else 0.005, vol60=0.15, sma50=c[-1], sma200=c[-1] * 0.9)
            self.results.append(dict(t=t, nome=t, classe=cl, gruppo=cl + area, area=area, settore=sett, ue=True, diversificato=div,
                                     adeguatezza=90, punteggio=sc, giudizio=g, forza_relativa=sc, valuta="EUR", prezzo=c[-1], fondamentali={},
                                     tecnico=tm, fascia_acquisto=None))

    def build(self, **prof):
        profile = dict(self.adv.DEFAULT_PROFILE, **dict(dict(forza_ingresso=60, numero_satelliti=5, quota_satellite=0.3), **prof))
        target = self.adv.target_allocation(profile)
        return self.adv.build(self.results, self.series, self.meta, profile, target, dict(etichetta="Neutrale"))

    def test_few_instruments_weights_sum_to_one(self):
        out = self.build(capitale_eur=20000)
        ts = [p["t"] for p in out["portafoglio"]]
        self.assertLessEqual(len(ts), out["numero_max"])
        self.assertAlmostEqual(sum(p["peso"] for p in out["portafoglio"]), 1.0, places=2)
        self.assertNotIn("WEAK", ts)
        sats = [p for p in out["portafoglio"] if p["ruolo"] == "Satellite"]
        per = {}
        for p in sats:
            per.setdefault(p["settore"], []).append(p["peso"])
        self.assertTrue(all(len(v) <= 2 for v in per.values()), "al massimo due satelliti per settore")
        self.assertTrue(all(sum(v) <= 0.10 + 1e-3 for v in per.values()), "tetto del 10% per settore")
        self.assertTrue(any(p["ruolo"] == "Base azionaria" for p in out["portafoglio"]))
        self.assertGreater(out["osservati"], 0)

    def test_checkpoint_simula_senza_applicare(self):
        import copy
        import fa_checkpoint as K
        from datetime import date
        profile = dict(self.adv.DEFAULT_PROFILE, capitale_eur=20000, obiettivo="crescita", rischio="medio")
        target = self.adv.target_allocation(profile)
        port = dict(totale=20000, liquidita=2000, posizioni=[dict(t="CORE1", nome="CORE1", valore=18000, costo=12000, peso=0.9, macro="Azioni", settore="")])
        fa = lambda al: self.adv.build(self.results, self.series, self.meta, dict(profile), al, dict(etichetta="Neutrale"), port, date(2026, 12, 22))
        now = fa(target)
        prima = copy.deepcopy((now, target, self.results, port))
        cfg = dict(prossimo="2027-12-15", simula_azioni=70)
        out = K.build(cfg, date(2026, 12, 22), target, fa, now, port)
        self.assertEqual((now, target, self.results, port), prima, "la simulazione non modifica il ciclo")
        s = out["simulazione"]
        self.assertEqual((out["giorni"], s["azioni_da"], s["azioni_a"]), (358, 80, 70))
        self.assertAlmostEqual(sum(s["allocazione"].values()), 100)
        self.assertAlmostEqual(s["quote_nuovo"]["obiettivo"], 0.70, places=2)
        self.assertAlmostEqual(s["quote_oggi"]["ora"], 0.90, places=3)
        self.assertAlmostEqual(sum(r["differenza"] for r in s["righe"]), 0, delta=5)
        # quando gli ordini non bastano, la vendita ulteriore porta alla quota voluta e stima l'imposta (26% sugli ETF)
        z = K.completamento(dict(capitale=10000, portafoglio=[dict(t="B", ruolo="Base azionaria")], piano=None),
                            {"B": dict(t="B", valore=8000, costo=6000, meta=dict(classe="ETF azionario"))}, 70, dict(dopo=0.8))
        self.assertEqual((z["importo"], z["plusvalenza"], z["imposta"], z["azioni_finali"]), (1000, 250, 65, 0.7))
        self.assertIsNone(K.completamento(dict(capitale=10000, portafoglio=[], piano=None), {}, 70, dict(dopo=0.71)))
        # stessa quota: niente da simulare; aumento oltre le obbligazioni disponibili: niente simulazione
        self.assertIsNone(K.build(dict(cfg, simula_azioni=80), date(2026, 12, 22), target, fa, now, port)["simulazione"])
        self.assertIsNone(K.allocazione(target, 95))
        self.assertIsNone(K.build(None, date(2026, 12, 22), target, fa, now, port))
        self.assertTrue(K.build(dict(prossimo="domani"), date(2026, 12, 22), target, fa, now, port)["errori"])

        # modifiche di prova al profilo: valgono solo nella simulazione
        base = dict(profile, esclusioni=["A"], parametri_attivi=dict(n=4, obbligazioni=[2, "forza"]))
        copia = copy.deepcopy(base)
        p2 = K.profilo_di_prova(base, dict(esclusioni=["BOND1", "A"], parametri_attivi=dict(obbligazioni=[1, "forza"])))
        self.assertEqual(base, copia)
        self.assertEqual((p2["esclusioni"], p2["parametri_attivi"]), (["A", "BOND1"], dict(n=4, obbligazioni=[1, "forza"])))
        self.assertTrue(K.controlla(dict(cfg, simula_profilo=dict(rischio="alto"))))
        self.assertTrue(K.controlla(dict(cfg, simula_profilo=dict(esclusioni="BOND1"))))
        self.assertEqual(K.controlla(dict(cfg, simula_profilo=dict(esclusioni=["BOND1"]))), [])

        def rotto(al):
            raise ValueError("dati mancanti")
        out = K.build(cfg, date(2028, 1, 1), target, rotto, now, port)
        self.assertLess(out["giorni"], 0)
        self.assertIn("dati mancanti", out["simulazione_errore"])   # data e domande restano visibili

    def test_riallineo_base_a_scadenza(self):
        from datetime import date
        port = dict(totale=20000, liquidita=0, posizioni=[dict(t="CORE1", nome="CORE1", valore=14500, costo=12000, peso=0.72, macro="Azioni", settore="")])
        par = dict(satelliti=0.2, n=4, ingresso=60, uscita=None, trend=True, ribilancia=63, tattica=0, obbligazioni=[1, "forza"], banda=0.5)
        al = {"Azioni": 70, "Obbligazioni": 20, "Liquidità e monetario": 5, "Materie prime e oro": 5}

        def base(oggi, **k):
            prof = dict(self.adv.DEFAULT_PROFILE, capitale_eur=20000, parametri_attivi=par, allocazione_obiettivo=al, **k)
            out = self.adv.build(self.results, self.series, self.meta, prof, self.adv.target_allocation(prof), dict(etichetta="Neutrale"), port, oggi)
            return next(p for p in out["portafoglio"] if p["t"] == "CORE1"), out
        self.assertEqual(base(date(2027, 1, 10))[0]["azione"], "Mantenere")   # dentro la banda
        p, out = base(date(2027, 1, 10), riallinea_base_fino_al="2027-04-30")
        self.assertEqual(p["azione"], "Ridurre")
        self.assertTrue(any(o["t"] == "CORE1" and o["tipo"] == "vendita" for f in out["piano"]["fasi"] for o in f["ordini"]))
        self.assertEqual(base(date(2027, 5, 1), riallinea_base_fino_al="2027-04-30")[0]["azione"], "Mantenere")   # scaduto
        self.assertFalse(self.adv.riallineo_attivo(dict(riallinea_base_fino_al="presto"), date(2027, 1, 1)))

    def test_backtest_usa_allocazione_del_profilo(self):
        try:
            import fa_backtest as B
        except ImportError:
            self.skipTest("numpy non disponibile")
        al = {"Azioni": 70, "Obbligazioni": 20, "Liquidità e monetario": 5, "Materie prime e oro": 5}
        self.assertEqual(B.target("medio", "crescita", al), dict(az=0.7, ob=0.2, mm=0.05, oro=0.05))
        self.assertEqual(B.target("medio", "crescita")["az"], 0.8)

    def test_perche_questo_strumento(self):
        from datetime import date
        par = dict(satelliti=0.2, n=2, ingresso=60, uscita=None, trend=True, ribilancia=252, tattica=0, obbligazioni=[1, "fisso"], banda=0.5)
        prof = dict(self.adv.DEFAULT_PROFILE, capitale_eur=20000, parametri_attivi=par)
        for x in self.results:
            if x["t"] == "BOND1":
                x["gruppo"] = "Governative"
            if x["t"] == "BOND2":
                x.update(t="SEGA.MI", gruppo="Governative")
        self.series["SEGA.MI"], self.meta["SEGA.MI"] = self.series["BOND2"], self.meta["BOND2"]
        pos = [dict(t=t, nome=t, valore=v, costo=v, peso=v / 20000, macro=m, settore=s) for t, v, m, s in (
            ("CORE1", 12000, "Azioni", ""), ("BOND1", 1000, "Obbligazioni", ""), ("HLTH", 600, "Azioni", "Salute"))]
        out = self.adv.build(self.results, self.series, self.meta, prof, self.adv.target_allocation(prof), dict(etichetta="Neutrale"),
                             dict(totale=20000, liquidita=6400, posizioni=pos), date(2026, 12, 26),
                             revisione=dict(data="2026-12-25", quota=0.2, n=2, satelliti={"TECH1": 0.5, "FIN": 0.5}, tenuti=["HLTH"]))
        P = {p["t"]: p for p in out["portafoglio"]}
        self.assertTrue(all(p["perche"].endswith(".") and len(p["perche"]) < 330 for p in P.values()))
        self.assertIn("è la base", P["CORE1"]["perche"].lower())
        self.assertIn("TECH2", P["FIN"]["perche"])                                       # più forte, ma si aspetta la revisione
        self.assertIn("revisione del 25/12/2027", P["FIN"]["perche"])
        self.assertIn("già in portafoglio", P["BOND1"]["motivo"])                        # non «miglior punteggio»
        tenuto = next(o for o in out["fuori_modello"] if o["t"] == "HLTH")
        self.assertNotIn("escluso dal profilo", tenuto["motivo"].lower())

    def test_small_capital_means_fewer_instruments(self):
        small = self.build(capitale_eur=4000)
        big = self.build(capitale_eur=60000)
        self.assertLess(len(small["portafoglio"]), len(big["portafoglio"]))

    def test_tuned_params_and_profile_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "t.json"
            f.write_text(json.dumps(dict(generato="2026-12-11", dati_dal="2011-01-03", dati_al="2026-12-09", profili=dict(
                medio=dict(scelti=dict(satelliti=0.4, n=3, ingresso=90, uscita=60, trend=True, ribilancia=63, tattica=5,
                                       obbligazioni=[2, "forza"]))))), encoding="utf-8")
            par = self.adv.tuned_params(dict(rischio="medio"), f)
            self.assertEqual((par["satelliti"], par["n"], par["uscita"]), (0.4, 3, 60))
            par = self.adv.tuned_params(dict(rischio="medio", quota_satellite=0.1, tattica_regime=False), f)
            self.assertEqual((par["satelliti"], par["tattica"]), (0.1, 0))
            self.assertIn("forzati", par["fonte"])
            par = self.adv.tuned_params(dict(rischio="medio"), Path(tmp) / "manca.json")
            self.assertIn("predefinite", par["fonte"])

    def test_relative_filter_and_defense(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "t.json"
            f.write_text(json.dumps(dict(generato="2026-12-13", dati_dal="2011-01-03", dati_al="2026-12-09", profili=dict(
                medio=dict(scelti=dict(satelliti=0.3, n=5, ingresso=60, uscita=None, trend=False, ribilancia=63, tattica=0,
                                       obbligazioni=[2, "forza"], relativo=True, difesa=0.1))))), encoding="utf-8")
            old, self.adv.TUNING_PATH = self.adv.TUNING_PATH, f
            try:
                out = self.build(capitale_eur=60000)
            finally:
                self.adv.TUNING_PATH = old
        self.assertEqual(out["allocazione_tattica"]["Azioni"], out["allocazione_strategica"]["Azioni"] - 10)
        for v in out["satelliti_vs_base"]:
            self.assertTrue(v["batte"], v)
        self.assertTrue(all(not d["motivo"].startswith("negli ultimi 12 mesi") or "batte" not in d for d in out["scartati"]))

    def test_transition_plan_phases_and_funding(self):
        from datetime import date
        self.assertEqual(self.adv.next_quarter(date(2026, 12, 11)).isoformat(), "2027-04-01")
        self.assertEqual(self.adv.next_quarter(date(2026, 10, 2)).isoformat(), "2027-01-04")
        picks = [dict(t="CORE", nome="c", ruolo="Base azionaria", classe="ETF azionario", differenza=3000.0, azione="Aumentare in 3 tranche mensili", fascia=None),
                 dict(t="BOND", nome="b", ruolo="Obbligazioni", classe="ETF obbligazionario", differenza=1000.0, azione="Acquistare", fascia=None)]
        out = [dict(t="BAD", nome="x", valore=1500.0, giudizio="Vendi", azione="Vendere", motivo="giudizio Vendi"),
               dict(t="GOOD", nome="y", valore=1000.0, giudizio="Accumula", azione="Spostare su CORE", motivo="posti esauriti"),
               dict(t="NEW", nome="z", valore=300.0, giudizio=None, azione="Tenere senza aumentare", motivo="storico breve")]
        held = {"BAD": dict(valore=1500.0, costo=1000.0), "GOOD": dict(valore=1000.0)}
        plan = self.adv.transition_plan(picks, out, held, {"BAD": dict(classe="Azione")}, dict(importo_minimo_eur=1000), {}, 1500.0, date(2026, 12, 11))
        ph = {o["t"]: o["fase"] for f in plan["fasi"] for o in f["ordini"] if o["tipo"] == "vendita"}
        self.assertEqual(ph, {"BAD": 1, "GOOD": 3})                     # la posizione buona si rivaluta al trimestre
        bad = next(o for f in plan["fasi"] for o in f["ordini"] if o["t"] == "BAD")
        self.assertEqual(bad["imposta"], 130.0)                          # 26% di 500 di plusvalenza
        self.assertGreaterEqual(plan["liquidita_residua"], -1)          # gli acquisti non superano le risorse

    def test_final_decision_is_unique_and_drives_news(self):
        import fa_run as R
        held = [dict(t="FIN", nome="FIN", macro="Azioni", settore="Finanza", valore=600.0, peso=0.3, costo=650.0),
                dict(t="CORE1", nome="CORE1", macro="Azioni", settore="", valore=1400.0, peso=0.7, costo=1300.0)]
        fin = next(x for x in self.results if x["t"] == "FIN")
        fin["tecnico"]["sma200"] = fin["prezzo"] * 1.1   # sotto la media a 200: fuori dal modello qualunque sia il giudizio
        profile = dict(self.adv.DEFAULT_PROFILE, forza_ingresso=60, numero_satelliti=5, quota_satellite=0.3, capitale_eur=20000, filtro_trend=True)
        for x in self.results:
            x["in_portafoglio"] = x["t"] in ("FIN", "CORE1")

        def cycle(path, day, g, s):
            fin.update(giudizio=g, punteggio=s)
            adv = self.adv.build(self.results, self.series, self.meta, profile, self.adv.target_allocation(profile), dict(etichetta="Neutrale"),
                                 dict(posizioni=held, liquidita=18000.0, totale=20000.0), date(2026, 12, 14))
            return adv, R.novita(path, day, adv, self.results, dict(etichetta="Neutrale"))
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "c.json"
            cycle(f, "2026-12-14", "Alleggerisci", 49.0)
            adv, news = cycle(f, "2026-12-15", "Mantieni", 51.0)
            d = next(o for o in adv["fuori_modello"] if o["t"] == "FIN")
            self.assertEqual((d["decisione"]["etichetta"], d["decisione"]["fase"]), ("Vendi tutto", 1))
            self.assertNotIn("Mantieni", d["motivo"])
            self.assertEqual([v for v in news["voci"] if v["t"] == "FIN"], [])   # il giudizio cambia, la decisione no
            saved = json.loads(f.read_text(encoding="utf-8"))
            saved["attuale"]["decisioni"]["FIN"].update(etichetta="Tieni", codice="tieni", fase=None, quando=None)
            f.write_text(json.dumps(saved), encoding="utf-8")
            _, news = cycle(f, "2026-12-16", "Mantieni", 51.0)
            self.assertEqual([v["testo"] for v in news["voci"] if v["t"] == "FIN"], ["decisione «Tieni» → «Vendi tutto» (subito)"])
            # stato salvato dalla versione precedente, senza decisioni: nessun errore e nessun giudizio contrastante
            del saved["attuale"]["decisioni"]
            saved["attuale"]["giudizi"]["FIN"] = ["Alleggerisci", "FIN"]
            f.write_text(json.dumps(saved), encoding="utf-8")
            _, news = cycle(f, "2026-12-17", "Mantieni", 51.0)
            self.assertEqual([v for v in news["voci"] if v["t"] == "FIN"], [])

    def test_satellite_in_model_is_not_replaced_by_a_tie(self):
        prof = dict(self.adv.DEFAULT_PROFILE, forza_ingresso=60, numero_satelliti=5, quota_satellite=0.3, capitale_eur=60000,
                    satelliti_per_settore=1)
        tech = {x["t"]: x for x in self.results if x["settore"] == "Tecnologia"}

        def sats(a, b, uscenti, **extra):
            tech["TECH1"].update(punteggio=a, forza_relativa=90)
            tech["TECH2"].update(punteggio=b, forza_relativa=90)
            out = self.adv.build(self.results, self.series, self.meta, dict(prof, **extra), self.adv.target_allocation(prof),
                                 dict(etichetta="Neutrale"), uscenti=uscenti)
            return {p["t"] for p in out["portafoglio"]} & set(tech)
        self.assertEqual(sats(80.0, 80.1, set()), {"TECH2"})
        self.assertEqual(sats(80.0, 80.1, {"TECH1"}), {"TECH1"})                        # chi è nel modello resta
        self.assertEqual(sats(80.0, 88.0, {"TECH1"}, margine_conferma=5), {"TECH2"})    # con un margine, lo sfidante netto entra
        self.assertEqual(sats(80.0, 83.0, {"TECH1"}, margine_conferma=5), {"TECH1"})
        core = {x["t"]: x for x in self.results if x["diversificato"] and x["area"] == "Mondo" and x["classe"] == "ETF azionario"}
        core["CORE1"]["punteggio"], core["CORE2"]["punteggio"] = 60, 90                 # oltre gli 8 punti di distanza dal migliore

        def base(uscenti):
            out = self.adv.build(self.results, self.series, self.meta, prof, self.adv.target_allocation(prof), dict(etichetta="Neutrale"), uscenti=uscenti)
            return next(p["t"] for p in out["portafoglio"] if p["ruolo"] == "Base azionaria")
        self.assertEqual((base(set()), base({"CORE1"})), ("CORE2", "CORE1"))             # la base non si vende per un punteggio
        core["CORE1"]["giudizio"] = "Vendi"
        self.assertEqual(base({"CORE1"}), "CORE2")
        tech["TECH1"]["giudizio"] = "Osserva"                                           # soglie non più superate: esce
        self.assertEqual(sats(80.0, 80.1, {"TECH1"}), {"TECH2"})

    def test_satelliti_fermi_tra_le_revisioni(self):
        prof = dict(self.adv.DEFAULT_PROFILE, quota_satellite=0.3, capitale_eur=60000,
                    parametri_attivi=dict(satelliti=0.3, n=1, ingresso=60, uscita=None, trend=False, ribilancia=252, tattica=0, relativo=False))
        tech = {x["t"]: x for x in self.results if x["settore"] == "Tecnologia"}

        def ciclo(a, b, giorno, rev=None):
            tech["TECH1"].update(punteggio=a, forza_relativa=a)
            tech["TECH2"].update(punteggio=b, forza_relativa=b)
            out = self.adv.build(self.results, self.series, self.meta, prof, self.adv.target_allocation(prof), dict(etichetta="Neutrale"),
                                 today=giorno, revisione=rev)
            return {p["t"]: p["peso"] for p in out["portafoglio"] if p["ruolo"] == "Satellite"}, out["revisione"]
        for x in self.results:  # solo i due titoli tecnologici in gara
            if x["t"] not in tech and not x["diversificato"]:
                x["forza_relativa"] = 0
        s1, r1 = ciclo(95, 80, date(2026, 12, 28))
        self.assertEqual((set(s1), r1["data"], r1["prossima"]), ({"TECH1"}, "2026-12-28", "2027-12-28"))
        s2, r2 = ciclo(40, 95, date(2027, 6, 1), r1)            # il primo si indebolisce, l'altro lo supera: nulla cambia
        self.assertEqual((s2, r2["data"]), (s1, "2026-12-28"))
        s3, r3 = ciclo(40, 95, date(2027, 12, 28), r2)          # alla revisione si sceglie di nuovo
        self.assertEqual((set(s3), r3["data"]), ({"TECH2"}, "2027-12-28"))
        tech["TECH1"]["giudizio"] = "Vendi"                     # giudizio negativo: esce prima, senza sostituti
        self.assertEqual(ciclo(40, 95, date(2027, 6, 1), r1)[0], {})
        self.assertEqual(self.adv.prossima_revisione("2026-08-31", 126), "2027-02-28")

    def test_scelta_automatica(self):
        import fa_scelta as C, tempfile
        a, b = dict(satelliti=0.2, n=4, ribilancia=252), dict(satelliti=0.1, n=4, ribilancia=252)
        ris = lambda pa, pb, ok=True: {C.chiave(p): dict(parametri=p, punteggio=x, ammessa=m) for p, x, m in ((a, pa, True), (b, pb, ok))}
        r = C.decidi(ris(0.5, 0.9), None, a, "2027-01-04", porta=lambda p: dict(passa=False))
        self.assertEqual((r["in_uso"], r["candidato"]), (a, None))                        # sopra il margine ma non passa la porta
        self.assertEqual(r["porta_cambio"][0]["parametri"], b)
        self.assertIsNone(C.decidi(ris(0.5, 0.9), None, a, "2027-01-04")["candidato"])   # senza porta nessun cambio
        si = lambda p: dict(passa=True)
        r = C.decidi(ris(0.5, 0.6), None, a, "2027-01-04", porta=si)
        self.assertEqual((r["in_uso"], r["candidato"]), (a, None))                        # sotto il margine: non si cambia
        r = C.decidi(ris(0.5, 0.9, False), None, a, "2027-01-04", porta=si)
        self.assertIsNone(r["candidato"])                                                # troppo ribasso: escluso
        r = C.decidi(ris(0.5, 0.9), None, a, "2027-01-04", porta=si)
        r = C.decidi(ris(0.5, 0.9), r, a, "2027-01-20", porta=si)                                   # stesso mese: conta una volta
        self.assertEqual((r["in_uso"], r["conferme"]), (a, 1))
        r = C.decidi(ris(0.5, 0.9), r, a, "2027-02-01", porta=si)
        fermo = C.decidi(ris(0.5, 0.5), r, a, "2027-03-01", porta=si)
        self.assertEqual((fermo["in_uso"], fermo["conferme"]), (a, 0))                    # un mese senza vantaggio azzera
        r = C.decidi(ris(0.5, 0.9), r, a, "2027-03-01", porta=si)
        self.assertEqual((r["in_uso"], len(r["storia"])), (b, 1))
        self.assertEqual(C.norma(dict(satelliti=0, n=8, ribilancia=63))["n"], 4)
        with tempfile.TemporaryDirectory() as tmp:
            prof = dict(parametri_attivi=dict(a, trend=True), scelta_automatica=True)
            t = Path(tmp) / "fa_tuning.json"
            self.assertEqual(self.adv.tuned_params(prof, t)["satelliti"], 0.2)           # senza file valgono quelli del profilo
            (Path(tmp) / "scelta.json").write_text(json.dumps(r))
            self.assertEqual(self.adv.tuned_params(prof, t)["satelliti"], 0.1)
            self.assertEqual(self.adv.tuned_params(dict(prof, scelta_automatica=False), t)["satelliti"], 0.2)

    def test_mix_con_storia_del_profilo(self):
        import fa_andamento as A, tempfile
        px = {"SWDA.MI": {"2026-01-02": 10.0, "2026-01-05": 11.0, "2026-01-06": 11.0, "2026-01-07": 12.1},
              "SEGA.MI": {d: 5.0 for d in ("2026-01-02", "2026-01-05", "2026-01-06", "2026-01-07")}}
        with tempfile.TemporaryDirectory() as tmp:
            A.registra_allocazione(Path(tmp), "2026-01-03", {"Azioni": 100.0})
            A.registra_allocazione(Path(tmp), "2026-01-05", {"Azioni": 100.0})             # invariata: nessuna riga in più
            st = A.registra_allocazione(Path(tmp), "2026-01-06", {"Azioni": 50.0, "Obbligazioni": 50.0})
        self.assertEqual([r["d"] for r in st], ["2026-01-03", "2026-01-06"])
        nome, v = A.mix_index({"Azioni": 50.0, "Obbligazioni": 50.0}, px, storia=st)
        self.assertEqual((v["2026-01-06"], v["2026-01-07"]), (110.0, 115.5))               # il passato non cambia col profilo
        self.assertIn("fino al 06/01/2026 100% azioni mondo", nome)
        car = dict(storia=[["2026-01-02", {"X": [10.0, 100.0]}]], prezzi={"X": [["2026-01-02", 10.0]]},
                   conto=dict(giorni=[["2026-01-02", 100.0, 0.0]], flussi=[["2026-01-02", 100.0]], versamenti_netti=100.0))
        out = A.serie(car, {"X": "X.MI"}, {"X.MI": {"2026-01-02": 10.0, "2026-01-06": 10.0, "2026-01-07": 11.0}}, [], min_conto=0,
                      bench=("MIX", nome, v), dal_profilo="2026-01-07")
        self.assertEqual(out["conto"]["passivo_stessi_versamenti"], 115.5)
        self.assertEqual((out["da_profilo"]["conto"], out["da_profilo"]["confronto"]), (0.1, 0.05))

    def test_held_satellite_without_slot_is_kept(self):
        # due posti satellite (capitale piccolo): FIN, già in portafoglio e ancora sopra le soglie, resta senza posto
        held = [dict(t="FIN", nome="FIN", macro="Azioni", settore="Finanza", valore=1500.0, peso=0.15, costo=1200.0)]
        for x in self.results:
            x["in_portafoglio"] = x["t"] == "FIN"
        fin = next(x for x in self.results if x["t"] == "FIN")
        fin.update(giudizio="Accumula", punteggio=70, forza_relativa=70)
        profile = dict(self.adv.DEFAULT_PROFILE, forza_ingresso=60, numero_satelliti=2, quota_satellite=0.3, capitale_eur=10000,
                       importo_minimo_eur=500)
        out = self.adv.build(self.results, self.series, self.meta, profile, self.adv.target_allocation(profile), dict(etichetta="Neutrale"),
                             dict(posizioni=held, liquidita=8500.0, totale=10000.0), date(2026, 12, 16))
        self.assertNotIn("FIN", {p["t"] for p in out["portafoglio"]})
        d = next(o for o in out["fuori_modello"] if o["t"] == "FIN")
        self.assertEqual(d["azione"], "Tenere senza aumentare")
        self.assertAlmostEqual(d["obiettivo_eur"], 1500.0)
        self.assertIn("passa ancora le soglie", d["motivo"])
        tot = sum(p["importo"] for p in out["portafoglio"]) + d["obiettivo_eur"] + out["liquidita_conto"]
        self.assertLess(tot, 10000 * 1.02)            # il peso tenuto si toglie alla base: obiettivi coerenti con il capitale
        fin.update(giudizio="Alleggerisci")           # giudizio peggiorato: si vende
        out = self.adv.build(self.results, self.series, self.meta, profile, self.adv.target_allocation(profile), dict(etichetta="Neutrale"),
                             dict(posizioni=held, liquidita=8500.0, totale=10000.0), date(2026, 12, 16))
        self.assertNotEqual(next(o for o in out["fuori_modello"] if o["t"] == "FIN")["azione"], "Tenere senza aumentare")

    def _gemello(self, t, base, held=False, **kw):
        """Aggiunge allo scenario un ETF sullo stesso indice di `base`."""
        x = dict(next(r for r in self.results if r["t"] == base), t=t, nome=t, **kw)
        self.results.append(x)
        self.series[t], self.meta[t] = self.series[base], dict(self.meta[base], t=t, nome=t)
        return x

    def _ruolo(self, ruolo, posizioni=()):
        prof = dict(self.adv.DEFAULT_PROFILE, forza_ingresso=60, numero_satelliti=5, quota_satellite=0.3, capitale_eur=60000)
        port = dict(posizioni=list(posizioni), liquidita=50000.0, totale=60000.0) if posizioni else None
        out = self.adv.build(self.results, self.series, self.meta, prof, self.adv.target_allocation(prof), dict(etichetta="Neutrale"),
                             port, date(2026, 12, 22))
        return out, [p["t"] for p in out["portafoglio"] if p["ruolo"] == ruolo]

    def _segna(self, *ts, indice=None):
        for x in self.results:
            if x["t"] in ts:
                x.update(dict(indice=indice) if indice else dict(disponibile=False))
                self.meta[x["t"]].update(dict(indice=indice) if indice else dict(disponibile=False))

    def test_non_disponibile_sostituito(self):
        self._gemello("GOLD2", "GOLD", punteggio=60, giudizio="Osserva")       # stesso indice, punteggio più basso
        self._gemello("SILVER", "GOLD", punteggio=68)
        self._segna("GOLD", "GOLD2", indice="Oro")
        self.assertEqual(self._ruolo("Oro e materie prime")[1], ["GOLD"])
        self._segna("GOLD")
        out, ts = self._ruolo("Oro e materie prime")
        self.assertEqual(ts, ["GOLD2"])                                        # prima il gemello, poi il merito
        self.assertIn("al suo posto GOLD2", next(d["motivo"] for d in out["scartati"] if d["t"] == "GOLD"))
        self.assertIn("al posto di GOLD", next(p["motivo"] for p in out["portafoglio"] if p["t"] == "GOLD2"))
        self._segna("GOLD2")
        self.assertEqual(self._ruolo("Oro e materie prime")[1], ["SILVER"])    # senza gemelli, il migliore del ruolo
        self._segna("SILVER")
        out, ts = self._ruolo("Oro e materie prime")
        self.assertEqual(ts, [])
        self.assertAlmostEqual(sum(p["peso"] for p in out["portafoglio"]), 1.0, places=2)

    def test_non_disponibile_in_ogni_ruolo(self):
        via = ("CORE1", "BOND1", "TECH1")
        prima = {p["t"] for p in self._ruolo("Satellite")[0]["portafoglio"]}
        self.assertTrue(set(via) <= prima, prima)
        self._segna(*via)
        out, base = self._ruolo("Base azionaria")
        self.assertEqual(base, ["CORE2"])
        self.assertFalse(set(via) & {p["t"] for p in out["portafoglio"]})
        self._segna("CORE2", "BOND2", "MM")                                    # ruoli interi senza strumenti: nessun errore
        out, base = self._ruolo("Base azionaria")
        self.assertEqual(base, [])

    def test_gemello_in_portafoglio_non_si_scambia(self):
        # lo sfidante supera anche i 12 punti di precedenza di chi è in portafoglio
        mio = self._gemello("GOLD2", "GOLD", punteggio=70, giudizio="Accumula")
        next(x for x in self.results if x["t"] == "GOLD")["punteggio"] = 90
        pos = [dict(t="GOLD2", nome="GOLD2", macro="Materie prime e oro", settore="", valore=3000.0, peso=0.05, costo=2900.0)]
        self.assertEqual(self._ruolo("Oro e materie prime", pos)[1], ["GOLD"])  # indici diversi: conta il merito
        self._segna("GOLD", "GOLD2", indice="Oro")
        out, ts = self._ruolo("Oro e materie prime", pos)
        self.assertEqual(ts, ["GOLD2"])
        self.assertFalse({"GOLD", "GOLD2"} & {o["t"] for f in out["piano"]["fasi"] for o in f["ordini"]})
        mio["giudizio"] = "Vendi"                                              # giudizio negativo: la protezione cade
        self.assertEqual(self._ruolo("Oro e materie prime", pos)[1], ["GOLD"])

    def test_posseduto_non_piu_acquistabile(self):
        next(x for x in self.results if x["t"] == "GOLD")["giudizio"] = "Accumula"
        self._segna("GOLD")
        pos = [dict(t="GOLD", nome="GOLD", macro="Materie prime e oro", settore="", valore=500.0, peso=0.01, costo=400.0)]
        out, ts = self._ruolo("Oro e materie prime", pos)
        self.assertEqual(ts, ["GOLD"])
        self.assertEqual(next(p["azione"] for p in out["portafoglio"] if p["t"] == "GOLD"), "Mantenere")
        self.assertNotIn("GOLD", {o["t"] for f in out["piano"]["fasi"] for o in f["ordini"]})

    def test_elenco_non_disponibili(self):
        import fa_decision as D
        import fa_run as R
        uni = json.loads((Path(R.__file__).parent / "fa_universe.json").read_text(encoding="utf-8"))
        meta = {s["t"]: dict(s) for s in uni["strumenti"]}
        meta["CMOE.MI"] = dict(t="CMOE.MI", isin="IE00BF4J0300")               # strumento fuori universo
        ignote = R.segna_disponibilita(meta, uni["stesso_indice"], {"strumenti": [dict(isin=" ie00bd6ftq80 "), "SGLD.MI", "XX0000000000"]})
        self.assertEqual(ignote, ["XX0000000000"])
        self.assertEqual({t for t, m in meta.items() if m.get("disponibile") is False}, {"CMOD.MI", "SGLD.MI"})
        self.assertEqual(meta["CMOD.MI"]["indice"], meta["CMOE.MI"]["indice"])
        self.assertEqual(R.segna_disponibilita(meta, [], {}), [])
        self.assertEqual(D.decide(80, False, None, 0.1, 90, False)[0], "Compra")
        g, why = D.decide(80, False, None, 0.1, 90, False, disponibile=False)
        self.assertEqual(g, "Osserva")
        self.assertIn("Trade Republic", why)

    def test_buy_range(self):
        tm = dict(prezzo=100.0, vol60=0.2, vol1a=0.2, sma50=95.0)
        lv = dict(invalidazione=92.0, obiettivo=115.0, obiettivo_analisti=None)
        f = D.buy_range(tm, lv)
        self.assertLess(f["da"], 100)
        self.assertGreater(f["a"], 100)
        self.assertTrue(f["dentro"])
        stretched = D.buy_range(dict(tm, sma50=80.0), lv)  # prezzo molto sopra la media a 50 sedute
        self.assertLess(stretched["a"], 100)
        self.assertFalse(stretched["dentro"])


class ImportTest(unittest.TestCase):
    TEXT = """ESTRATTO DEL PATRIMONIO NETTO
al giorno 15.01.2027
PORTAFOGLIO VALORE IN EUR
Conto titoli 1.500,00
Liquidità 250,50
CONTO TITOLI
10,5 pezzi FTSE Developed World USD (Acc)
ISIN: IE00BK5BQV03
Conto titoli in Germania
100,00
15.01.2027
1.050,00
3 pezzi Nuova Spa
Azioni nom. o.N.
ISIN: IT0000000001
150,00
15.01.2027
450,00
NUMERO DI POSIZIONI: 2 1.500,00 EUR
LIQUIDITÀ
PRODOTTO SALDO
Conto corrente 250,50 EUR
"""

    def test_parse_and_merge(self):
        import fa_import as I
        parsed = I.parse(self.TEXT)
        self.assertEqual(parsed["data"], "2027-01-15")
        self.assertEqual(parsed["liquidita"], 250.5)
        self.assertEqual([p["quantita"] for p in parsed["posizioni"]], [10.5, 3.0])
        prev = dict(aggiornato="2026-12-11", liquidita_eur=1000, posizioni=[
            dict(ticker="VHVE.MI", isin="IE00BK5BQV03", quantita=8.0, prezzo_medio=90.0),
            dict(ticker="ENI.MI", isin="IT0003132476", quantita=5.0)])
        new = I.merge(parsed, prev, [], resolver=lambda isin, name: "NEW.MI")
        rows = {r["isin"]: r for r in new["posizioni"]}
        self.assertEqual(rows["IE00BK5BQV03"]["prezzo_medio"], 90.0)    # il prezzo di carico si conserva
        self.assertEqual(rows["IT0000000001"]["ticker"], "NEW.MI")
        kinds = {m["isin"]: m["tipo"] for m in new["variazioni"]["movimenti"]}
        self.assertEqual(kinds, {"IE00BK5BQV03": "aumentata", "IT0000000001": "nuova", "IT0003132476": "chiusa"})
        self.assertEqual(len(new["da_verificare"]), 1)

    def test_consiglio_sessions(self):
        import fa_consiglio as K, tempfile
        from datetime import date
        with tempfile.TemporaryDirectory() as tmp:
            st = Path(tmp)
            data = dict(generato="x", strumenti=[dict(t="A", tecnico={}, fondamentali={})], consulente={}, portafoglio={})
            self.assertEqual(K.maybe_open(st, data, date(2026, 12, 14)), "2026-12-14")
            self.assertIsNone(K.maybe_open(st, data, date(2026, 12, 28)))       # una sola sessione al mese
            self.assertEqual(K.maybe_open(st, data, date(2027, 1, 4)), "2027-01-04")
            sm = K.summary(st)
            self.assertEqual(sm["sessione"], "2027-01-04"); self.assertEqual(sm["stato"]["round"], 1)
            (st / "consiglio" / "2027-01-04" / "r1_chatgpt.md").write_text(
                "# R1\n```yaml\nproposte:\n  - id: chatgpt-1-1\n    titolo: Meno satelliti\n    priorita: alta\n```\n", encoding="utf-8")
            sm = K.summary(st)
            self.assertEqual(sm["contributi"]["1"]["chatgpt"]["proposte"][0]["titolo"], "Meno satelliti")
            self.assertEqual(len(sm["archivio"]), 1)
            self.assertEqual(K.summary(st)["firma"], sm["firma"])               # stabile senza modifiche
            (st / "consiglio" / "2027-01-04" / "r1_claude.md").write_text("# R1\n## Sintesi\nok\n", encoding="utf-8")
            self.assertNotEqual(K.summary(st)["firma"], sm["firma"])            # cambia a ogni contributo
            reg = K.summary(st)["registro"]
            self.assertEqual(reg["voci"][0]["esito"], "in discussione")
            (st / "consiglio" / "2027-01-04" / "esiti.json").write_text(json.dumps({"proposte": [dict(
                id="chatgpt-1-1", condivisa=True, collaudata=True, esito="supera", pr="https://x/1", adottata=True)]}), encoding="utf-8")
            c = K.summary(st)["registro"]["conti"]["chatgpt"]
            self.assertEqual((c["proposte"], c["condivise"], c["superate"], c["adottate"]), (1, 1, 1, 1))

    def test_consiglio_multiline_proposals(self):
        import fa_consiglio as K
        ps = K.proposals("""```yaml
proposte:
  - id: claude-1-1
    titolo: Prima
    descrizione: >
      Riga uno con nota: due punti
      riga due.
    motivazione: "tra virgolette: sì"
    priorita: alta
    posizione_altri:
      chatgpt-1-1: accordo
      chatgpt-1-2: disaccordo
  - id: claude-1-2
    titolo: Seconda
```""")
        self.assertEqual([p["id"] for p in ps], ["claude-1-1", "claude-1-2"])
        self.assertEqual(ps[0]["descrizione"], "Riga uno con nota: due punti riga due.")
        self.assertEqual((ps[0]["motivazione"], ps[0]["priorita"]), ("tra virgolette: sì", "alta"))
        self.assertEqual(ps[0]["posizione_altri"], "chatgpt-1-1: accordo chatgpt-1-2: disaccordo")

    def test_consiglio_refresh_page(self):
        import fa_consiglio as K, fa_page, gzip, tempfile, os
        from unittest import mock
        from datetime import date
        with tempfile.TemporaryDirectory() as tmp:
            st, site = Path(tmp) / "st", Path(tmp) / "site"
            data = dict(generato="x", strumenti=[dict(t="A", tecnico={}, fondamentali={})], consulente={}, portafoglio={})
            K.maybe_open(st, data, date(2026, 12, 14))
            data["consiglio"] = K.summary(st)
            with mock.patch.dict(os.environ, {"FA_PAGE_KEY": "chiave-di-prova-123"}):
                blob = json.dumps(fa_page.encrypt(gzip.compress(json.dumps(data).encode()), "chiave-di-prova-123")).encode()
                resp = mock.MagicMock(); resp.__enter__.return_value.read.return_value = blob
                with mock.patch("urllib.request.urlopen", return_value=resp):
                    self.assertFalse(K.refresh_page(st, site, "https://x/"))      # invariato: niente da pubblicare
                    self.assertFalse((site / "data.enc").exists())
                    (st / "consiglio" / "2026-12-14" / "r1_chatgpt.md").write_text("# R1\n## Sintesi\nok\n", encoding="utf-8")
                    self.assertTrue(K.refresh_page(st, site, "https://x/"))
                out = json.loads(gzip.decompress(fa_page.decrypt(json.loads((site / "data.enc").read_text()), "chiave-di-prova-123")))
            self.assertIn("chatgpt", out["consiglio"]["contributi"]["1"])
            self.assertEqual(out["strumenti"][0]["t"], "A")                       # il resto dei dati resta com'era

    def test_fisco_natura_e_scheda(self):
        import fa_fisco as F
        self.assertTrue(F.natura(dict(classe="Azione"))["compensabile"])
        self.assertTrue(F.natura(dict(classe="Materie prime", nome="Oro fisico (EUR)"))["compensabile"])      # ETC
        self.assertFalse(F.natura(dict(classe="Materie prime", nome="Invesco Bloomberg Commodity UCITS"))["compensabile"])  # ETF
        self.assertEqual(F.natura(dict(classe="ETF obbligazionario", gruppo="Obbligazioni governative"))["aliquota"], 0.125)
        port = dict(posizioni=[dict(t="A", valore=1200, costo=1000, risultato=200), dict(t="E", valore=900, costo=1000, risultato=-100),
                               dict(t="G", valore=1500, costo=1000, risultato=500)])
        meta = dict(A=dict(classe="Azione"), E=dict(classe="ETF azionario"), G=dict(classe="ETF azionario"))
        s = F.scheda(port, meta, dict(_minusvalenze=[dict(importo=50, anno=2022), dict(importo=80, anno=2020)]), today=date(2026, 6, 1))
        self.assertEqual(s["zainetto_totale"], 50)                       # il 2020 è scaduto a fine 2024
        self.assertEqual(s["totali"]["plus_compensabili"], 200)
        self.assertEqual(s["compensazione"]["usabili"], 150)            # 50 zainetto + 100 perdita latente
        self.assertAlmostEqual(s["compensazione"]["risparmio_potenziale"], 150 * 0.26)
        self.assertAlmostEqual(s["totali"]["imposta_latente"], (200 + 500) * 0.26)

    def test_posizioni_dal_csv(self):
        import csv, fa_movimenti as M, tempfile
        campi = ["date", "category", "type", "asset_class", "name", "symbol", "shares", "price", "amount", "fee", "tax"]
        R = lambda *v: dict(zip(campi, v))
        storia = [R("2026-01-05", "CASH", "CUSTOMER_INBOUND", "", "", "", "", "", "1000", "", ""),
                  R("2026-01-06", "TRADING", "BUY", "STOCK", "Alfa", "IT0000000001", "10", "50", "-500", "-1", ""),
                  R("2026-03-10", "TRADING", "SELL", "STOCK", "Alfa", "IT0000000001", "-4", "60", "240", "-1", "")]
        nuovo = storia + [R("2026-03-12", "TRADING", "BUY", "STOCK", "Beta", "IT0000000002", "3", "100", "-300", "-1", "")]
        with tempfile.TemporaryDirectory() as tmp:
            st = Path(tmp)
            (st / "config").mkdir(); (st / "estratti").mkdir()
            cfg = st / "config" / "portafoglio.json"
            cfg.write_text(json.dumps(dict(aggiornato="2026-03-10", liquidita_eur=738, posizioni=[
                dict(ticker="ALFA.MI", isin="IT0000000001", quantita=6.0, nota="mia")])))
            def carica(rows):
                with open(st / "estratti" / "x.csv", "w", newline="") as f:
                    w = csv.DictWriter(f, campi); w.writeheader(); w.writerows(rows)
                return M.run(st, resolver=lambda isin, nome: "BETA.MI")
            self.assertFalse(carica(storia)["posizioni_aggiornate"])     # prima volta: nessuna storia con cui confrontare
            prima = cfg.read_text()
            with self.assertRaisesRegex(ValueError, "completo"):         # esportazione di un solo periodo: rifiutata
                carica(nuovo[2:])
            self.assertEqual(cfg.read_text(), prima)
            self.assertTrue(carica(nuovo)["posizioni_aggiornate"])
            p = json.loads(cfg.read_text())
            self.assertEqual({x["ticker"]: x["quantita"] for x in p["posizioni"]}, {"ALFA.MI": 6.0, "BETA.MI": 3.0})
            self.assertEqual((p["liquidita_eur"], p["posizioni"][0]["nota"], p["aggiornato"]), (437.0, "mia", "2026-03-12"))
            with self.assertRaisesRegex(ValueError, "esportane uno nuovo"):
                carica(storia)
            self.assertEqual(list((st / "estratti").iterdir()), [])      # i file si cancellano sempre

    def test_movimenti_realizzato(self):
        import fa_movimenti as M
        rows = [dict(date="2025-01-02", category="TRADING", type="BUY", symbol="X", shares="10", amount="-1000", fee="-1"),
                dict(date="2025-06-02", category="TRADING", type="SELL", symbol="X", shares="-5", amount="600", fee="-1", tax="-12.74")]
        r = M.rebuild(rows)["_realizzato"]["2025"]["X"]
        self.assertAlmostEqual(r["risultato"], 600 - 1 - 500.5, places=2)
        self.assertAlmostEqual(r["imposte"], 12.74)

    def test_educazione_feed(self):
        import fa_educazione as E
        raw = b"""<rss><channel><link>https://x.it</link><item><title>330. Come ottimizzare le tasse</title><pubDate>Thu, 25 Jun 2026 06:00:00 +0000</pubDate>
<link>https://x.it/330</link><description>minusvalenze e zainetto</description></item></channel></rss>"""
        f = E.parse_feed(raw, dict(id="t", nome="T", tutti=True))
        self.assertEqual((f["episodi"][0]["n"], f["episodi"][0]["data"], f["sito"]), (330, "2026-06-25", "https://x.it"))
        self.assertIn("tasse", f["episodi"][0]["temi"])

    def test_sbobinati(self):
        import fa_educazione as E
        ok = dict(id="tb-1", fonte="The Bull", titolo="1. Prova", data="2026-12-01", link="https://x.it/1", argomento="costi", base="trascrizione",
                  riassunto=["Testo."], mappa=dict(centro="Costi", rami=[dict(titolo="TER", punti=["a"])]),
                  accettati=[dict(punto="p", motivo="m", appunto="a1")], rifiutati=[])
        self.assertEqual(E.controlla_sbobinati([ok], {"a1"}), [])
        self.assertIn("inesistente", E.controlla_sbobinati([ok], {"altro"})[0])
        for guasto in (dict(base="memoria"), dict(mappa={}), dict(riassunto=[]), dict(rifiutati=[dict(punto="senza motivo")])):
            self.assertTrue(E.controlla_sbobinati([dict(ok, **guasto)]), guasto)
        self.assertIn("ripetuto", E.controlla_sbobinati([ok, ok])[0])
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "consiglio" / "educazione"
            d.mkdir(parents=True)
            (d / "sbobinati.json").write_text(json.dumps(dict(aggiornato="2026-12-22", episodi=[ok, dict(ok, id="tb-2", mappa={})])), encoding="utf-8")
            out = E.load(Path(tmp))
            self.assertEqual(([v["id"] for v in out["sbobinati"]], out["sbobinati_scartati"]), (["tb-1"], 1))   # una voce a metà non rompe la pagina

    def test_tax_netting(self):
        import fa_advisor as A
        from datetime import date
        orders = [dict(fase=1, tipo="vendita", t="S", plusvalenza=100.0, compensabile=True, imposta=26.0, motivo=""),
                  dict(fase=2, tipo="vendita", t="L", plusvalenza=-40.0, compensabile=False, imposta=0.0, motivo=""),
                  dict(fase=1, tipo="vendita", t="E", plusvalenza=50.0, compensabile=False, imposta=13.0, motivo="")]
        f = A.tax_netting(orders, [dict(t="K")], {"K": dict(costo=1000, valore=800)}, {}, dict(_minusvalenze=[dict(importo=10, anno=2022)]), 1.0, date(2026, 12, 14))
        self.assertEqual(orders[1]["fase"], 1)                 # perdita anticipata alla fase della plusvalenza
        self.assertAlmostEqual(orders[0]["imposta"], 50 * 0.26)  # 100 - 40 - 10 pregresse
        self.assertAlmostEqual(orders[2]["imposta"], 13.0)      # ETF: non compensabile
        self.assertEqual(f["in_scadenza"], [])                  # 2022 scade a fine 2026, già usata
        self.assertEqual(f["raccolta"][0]["t"], "K")

    def test_porta_statistica_bootstrap(self):
        import numpy as np
        import fa_verifica as V
        rng = np.random.default_rng(7)
        # nessun vantaggio vero: la porta (un solo test, livello 5%) scatta di rado
        falsi = sum(V.bootstrap_lb(rng.normal(0, 0.004, 1500), 0.05, 63, 400, seed=k)[0] > 0 for k in range(40))
        self.assertLessEqual(falsi, 6)
        # vantaggio vero di circa 5 punti l'anno con poco rumore: la porta passa
        lb, media = V.bootstrap_lb(rng.normal(0.0002, 0.002, 1500), 0.05 / 32, 63, 2000)
        self.assertGreater(lb, 0)
        self.assertAlmostEqual(media, 0.05, delta=0.03)
        sim = dict(v=np.cumprod(np.r_[1, 1 + rng.normal(0, 0.01, 300)]), i=np.arange(301))
        ref = dict(v=sim["v"].copy(), i=np.arange(1, 302))
        with self.assertRaises(ValueError):  # mai confrontare sedute diverse
            V.differenziali(sim, ref)

    def test_registro_prospettico(self):
        import fa_prospettico as R
        reg = R.congela(dict(__import__("fa_backtest").PASSIVE, satelliti=0.2, n=4, ribilancia=63, obbligazioni=(2, "forza")), "crescita", "medio", "2026-12-20", "2026-12-17", 133, "2026-12-20")
        self.assertEqual(reg["impronta"], R.impronta(reg["criteri"]))
        self.assertEqual(R.esito(12, 3.0), "in corso")        # troppo presto, anche con un bel numero
        self.assertEqual(R.esito(24, 0.4), "supera")
        self.assertEqual(R.esito(30, -0.1), "non supera")
        with self.assertRaises(ValueError):
            R.modifica(reg, dict(reg["criteri"], costo=0.002), " ")
        reg["misure"].append(dict(data="x"))
        nuovi = dict(reg["criteri"], costo=0.002)
        R.modifica(reg, nuovi, "costi più alti", "2027-01-05")
        self.assertEqual(reg["misure"], [])                   # la modifica azzera il conteggio
        self.assertEqual(len(reg["modifiche"]), 1)
        reg["criteri"]["costo"] = 0.0                         # manomissione senza passare da modifica()
        with self.assertRaises(ValueError):
            R.aggiorna(reg, None, None)
    def test_controllo_rischio_separato_e_passivo(self):
        lim = dict(vol=0.11, dd=0.25)
        stats = dict(volatilita=0.12, dd_max=-0.30)
        port = dict(rischio=dict(volatilita=0.08, dd_max_1a=-0.10))
        r = Adv.risk_check(stats, port, lim, dict(volatilita=0.125, dd_max=-0.28))
        self.assertFalse(r["storico"]["ok"])
        self.assertTrue(r["corrente"]["ok"])           # oggi dentro, la storia no: due verdetti distinti
        self.assertTrue(r["passivo_oltre"]["qualsiasi"])
        self.assertIn("anche il passivo", r["esito"])
        r2 = Adv.risk_check(stats, port, lim, dict(volatilita=0.08, dd_max=-0.15))
        self.assertFalse(r2["passivo_oltre"]["qualsiasi"])
        self.assertNotIn("anche il passivo", r2["esito"])

    def test_porta_nella_taratura(self):
        import tempfile
        import fa_run as R
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(R.load_porta(d))
            rep = dict(generato="2026-12-17", varianti=[{}] * 32, varianti_che_passano=0, varianti_4_su_4_puntuali=7,
                       criteri=dict(quantile=0.003125),
                       configurazioni=dict(in_uso_profilo=dict(passa_porta=False, prove_vinte_puntuali=3,
                                                              attrito=dict(passa_porta=False),
                                                              prove=dict(intero_etf=dict(porta=dict(estremo_inf=-0.09))))))
            (Path(d) / "fa_verifica.json").write_text(json.dumps(rep), encoding="utf-8")
            g = R.load_porta(d)
            self.assertFalse(g["configurazioni"]["in_uso_profilo"]["passa"])
            self.assertEqual(g["configurazioni"]["in_uso_profilo"]["estremi"]["intero_etf"], -0.09)
            self.assertEqual(g["varianti"], 32)
    @unittest.skipUnless(os.environ.get("FA_TEST_CACHE"), "serve la cache dei prezzi (FA_TEST_CACHE)")
    def test_esecuzione_ritardata(self):
        import numpy as np
        import fa_backtest as B
        import fa_verifica as V
        _, mk, pp, _ = V.prepara(Path(os.environ["FA_TEST_CACHE"]))
        tgt = B.target("medio", "crescita")
        a = B.simulate(pp, B.PASSIVE, tgt, ritardo=0)
        b = B.simulate(pp, B.PASSIVE, tgt, ritardo=1)
        self.assertEqual(len(a["v"]), len(b["v"]))
        self.assertEqual(a["i"][0], b["i"][0])        # stessa partenza: confronto in coppia valido
        self.assertEqual(float(a["v"][0]), float(b["v"][0]))
        self.assertFalse(np.allclose(a["v"], b["v"]))  # il ritardo cambia davvero i valori

    def test_volume_alert(self):
        import fa_run as R
        c = [100 * (1.001 ** i) for i in range(80)]; c[-1] = c[-2] * 0.9
        v = [1000] * 79 + [5000]
        va = R.volume_alert(dict(c=c, v=v, d=["2026-01-01"] * 80))
        self.assertAlmostEqual(va["rapporto"], 5)
        self.assertLess(va["z"], -2.5)
        out = R.build_alerts([dict(t="X", nome="X", in_portafoglio=True, giudizio="Mantieni", punteggio=60, giorni_trimestrale=None,
                                   tecnico=dict(r1s=None, vol60=0.2, prezzo=1), livelli=dict(invalidazione=None, rischio_pct=None))], None, {"X": dict(c=c, v=v, d=["2026-01-01"] * 80)})
        self.assertEqual(out[0]["tipo"], "volumi"); self.assertEqual(out[0]["livello"], "alto")

    def test_andamento_storia(self):
        import fa_andamento as A
        import fa_movimenti as M
        rows = [dict(date="2026-01-02", category="TRADING", type="BUY", symbol="X", shares="10", amount="-100", fee="-1"),
                dict(date="2026-01-05", category="TRADING", type="BUY", symbol="Y", shares="5", amount="-50", fee="-1"),
                dict(date="2026-01-07", category="TRADING", type="SELL", symbol="X", shares="-5", amount="60", fee="-1"),
                dict(date="2026-01-07", category="CASH", type="DIVIDEND", symbol="Y", shares="5", amount="1", fee="")]
        st = M.rebuild(rows)["_storia"]
        self.assertEqual([d for d, _ in st], ["2026-01-02", "2026-01-05", "2026-01-07"])
        self.assertEqual(st[-1][1], {"X": [5.0, 50.5], "Y": [5.0, 51.0]})
        prices = {"X.MI": {f"2026-01-0{i}": 10.0 + i for i in range(2, 9)}, "Y.MI": {f"2026-01-0{i}": 10.0 for i in range(2, 9)}}
        out = A.serie(dict(storia=st), {"X": "X.MI", "Y": "Y.MI"}, prices, [dict(d="2026-01-09", titoli=120.0, liquidita=5, costo=101.5)])
        p = {d: (v, c) for d, v, c, *_ in out["punti"]}
        q = {r[0]: r[3] for r in out["punti"]}
        self.assertAlmostEqual(q["2026-01-03"], 100 * 13 / 12, places=2)   # solo X: 12 -> 13
        self.assertAlmostEqual(q["2026-01-06"] / q["2026-01-05"], (10 * 16 + 50) / (10 * 15 + 50), places=4)  # l'acquisto di Y non conta
        self.assertEqual(out["eventi"][0], ["2026-01-02", 101.0])
        # operazione di prova anni prima: il grafico parte dopo il buco
        pr = A.serie(dict(storia=[["2022-01-03", {"X": [1.0, 10.0]}], ["2022-01-05", {}], ["2024-02-01", {"X": [2.0, 30.0]}]]), {"X": "X.MI"},
                     {"X.MI": {"2022-01-03": 10.0, "2022-01-04": 11.0, "2024-02-01": 15.0, "2024-02-02": 16.0}}, [],
                     bench=("B", "Bench", {"2022-01-03": 10.0, "2024-02-01": 20.0, "2024-02-02": 22.0}))
        self.assertEqual(pr["dal"], "2024-02-01")
        self.assertEqual(pr["punti"][0][3:], [100.0, 100.0])
        self.assertEqual(pr["eventi"], [["2024-02-01", 30.0]])
        # confronto: passivo con l'allocazione del profilo, ribilanciato a inizio mese
        mx = A.mix_index({"Azioni": 80.0, "Obbligazioni": 20.0}, {"SWDA.MI": {"2026-01-02": 10, "2026-01-30": 11, "2026-02-02": 11, "2026-02-27": 12},
                                                                  "SEGA.MI": {"2026-01-02": 5, "2026-02-02": 5, "2026-02-27": 5}})
        self.assertEqual(mx[0], "Mix del profilo: 80% azioni mondo, 20% obbligazioni")
        self.assertEqual(mx[1]["2026-01-30"], 108.0)
        self.assertAlmostEqual(mx[1]["2026-02-27"], 108 * (1 + 0.8 / 11), places=3)
        # raggruppamento 10:1 dopo la vendita: la serie rettificata è 10 volte il prezzo pagato
        sp = A.serie(dict(storia=[["2026-01-02", {"Z": [100.0, 50.0]}], ["2026-01-05", {}]]), {"Z": "Z.MI"},
                     {"Z.MI": {"2026-01-02": 5.0, "2026-01-03": 5.5, "2026-01-05": 5.5}}, [])
        self.assertEqual(sp["punti"][1][1:3], [55.0, 50.0])
        bo = A.serie(dict(storia=st), {"X": "X.MI", "Y": "Y.MI"}, prices, [], bench=("B", "Bench", {"2026-01-01": 50.0, "2026-01-08": 55.0}))
        self.assertEqual(bo["punti"][0][4], 100.0)
        self.assertEqual(bo["punti"][-1][4], 110.0)
        self.assertEqual(p["2026-01-02"], (120.0, 101.0))
        self.assertEqual(p["2026-01-06"], (16 * 10 + 50, 152.0))
        self.assertEqual(p["2026-01-08"], (18 * 5 + 50, 101.5))
        self.assertEqual(out["punti"][-1][:3], ["2026-01-09", 120.0, 101.5])   # dal registro dei cicli dopo l'ultima operazione
        self.assertEqual(A.serie({}, {}, {}, [dict(d="2026-01-09", titoli=1.0)]), None)
        with tempfile.TemporaryDirectory() as tmp:
            port = dict(posizioni=[dict(valore=100.0, costo=90.0)], liquidita=3.0)
            A.log_today(Path(tmp), "2026-01-09", port)
            A.log_today(Path(tmp), "2026-01-09", dict(port, liquidita=4.0))
            log = A.read_log(Path(tmp) / "storico" / "valore.jsonl")
            self.assertEqual(log, [dict(d="2026-01-09", titoli=100.0, liquidita=4.0, costo=90.0)])

    def test_movimenti_average_cost(self):
        import fa_movimenti as M
        rows = [dict(datetime="1", date="2026-01-02", category="TRADING", type="BUY", symbol="X", shares="10", amount="-100", fee="-1"),
                dict(datetime="2", date="2026-02-02", category="TRADING", type="BUY", symbol="X", shares="10", amount="-120", fee="-1"),
                dict(datetime="3", date="2026-03-02", category="TRADING", type="SELL", symbol="X", shares="-5", amount="70", fee="-1"),
                dict(datetime="4", date="2026-04-02", category="CORPORATE_ACTION", type="SPLIT", symbol="X", shares="15", amount="", fee=""),
                dict(datetime="5", date="2026-05-02", category="CASH", type="DIVIDEND", symbol="X", shares="30", amount="3", fee="", tax="-0.8")]
        pos = M.rebuild(rows)
        self.assertAlmostEqual(pos["X"]["quantita"], 30)
        self.assertAlmostEqual(pos["X"]["costo"], 222 * 0.75)
        out, mism = M.apply(pos, dict(posizioni=[dict(isin="X", ticker="X.MI", quantita=30), dict(isin="Y", ticker="Y.MI", quantita=1)]))
        self.assertAlmostEqual(out["X"]["prezzo_medio_eur"], 5.55)
        self.assertEqual(out["X"]["dal"], "2026-01-02")
        self.assertAlmostEqual(out["X"]["dividendi_eur"], 2.2)
        self.assertEqual([m["isin"] for m in mism], ["Y"])

    def test_movimenti_costo_fiscale(self):
        import fa_movimenti as M
        rows = [  # Tobin nel costo; la migrazione al regime amministrato non tocca il costo; obbligazione a prezzo secco
            dict(datetime="2025-01-02T10:00:00Z", date="2025-01-02", category="TRADING", type="BUY", asset_class="STOCK", symbol="IT1",
                 shares="10", price="10", amount="-100", fee="-1", tax="-0.10"),
            dict(datetime="2025-04-15T10:00:00Z", date="2025-04-15", category="DELIVERY", type="MIGRATION", symbol="IT1", shares="-10", price="50"),
            dict(datetime="2025-04-15T10:00:01Z", date="2025-04-15", category="DELIVERY", type="MIGRATION", symbol="IT1", shares="10", price="50"),
            dict(datetime="2025-06-02T10:00:00Z", date="2025-06-02", category="TRADING", type="SELL", asset_class="STOCK", symbol="IT1",
                 shares="-10", price="404.5", amount="120", fee="-1", tax="-4.5"),
            dict(datetime="2025-07-01T10:00:00Z", date="2025-07-01", category="TRADING", type="BUY", asset_class="BOND", symbol="XS1",
                 shares="100", price="1.00", amount="-102", fee="-1", tax="1.00"),
            dict(datetime="2025-08-01T10:00:00Z", date="2025-08-01", category="TRADING", type="SELL", asset_class="BOND", symbol="XS1",
                 shares="-100", price="0.90", amount="93", fee="-1", tax="-0.5"),
            dict(datetime="2025-08-02T10:00:00Z", date="2025-08-02", category="CASH", type="CUSTOMER_INBOUND", amount="500", fee=""),
            dict(datetime="2025-08-03T10:00:00Z", date="2025-08-03", category="CASH", type="CARD_TRANSACTION", amount="-20", fee="")]
        pos = M.rebuild(rows)
        v = pos["_vendite"]
        self.assertAlmostEqual(v[0]["risultato"], 120 - 1 - 101.10, places=2)  # costo storico 101,10, non 500 della migrazione
        self.assertAlmostEqual(v[1]["risultato"], 90 - 1 - 101, places=2)      # 100 x 0,90 - commissione - (100 + 1)
        self.assertEqual(v[1]["classe"], "BOND")
        self.assertEqual(pos["_conto"]["versamenti_netti"], 480)
        self.assertAlmostEqual(pos["_conto"]["costi"]["commissioni"], 4)
        self.assertAlmostEqual(pos["_conto"]["costi"]["tobin"], 0.10)

    def test_movimenti_ordine_e_frazionamento(self):
        import fa_movimenti as M
        rows = [dict(datetime="2026-01-02T10:00:00Z", date="2026-01-02", category="TRADING", type="BUY", symbol="X", shares="1",
                     price="300", amount="-300", fee="-1"),
                # registrata il 10, vale dal 5: deve entrare nella composizione del 5
                dict(datetime="2026-01-10T10:00:00Z", date="2026-01-05", category="CORPORATE_ACTION", type="SPLIT", symbol="X", shares="2"),
                dict(datetime="2026-01-08T10:00:00Z", date="2026-01-08", category="TRADING", type="SELL", symbol="X", shares="-3",
                     price="110", amount="330", fee="-1")]
        pos = M.rebuild(rows)
        self.assertEqual(dict(pos["_storia"])["2026-01-05"], {"X": [3.0, 301.0]})
        self.assertEqual(pos["_frazionamenti"], {"X": [["2026-01-05", 3.0]]})
        self.assertAlmostEqual(dict(pos["_prezzi"]["X"])["2026-01-02"], 100.0)  # prezzo d'acquisto sulla scala finale
        self.assertAlmostEqual(pos["_vendite"][0]["risultato"], 330 - 1 - 301, places=2)

    def test_fisco_zainetto_da_vendite(self):
        import fa_fisco as F
        V = lambda d, isin, classe, g, descr="", tax=0: dict(d=d, isin=isin, classe=classe, descrizione=descr, risultato=g, imposte=tax)
        vend = [V("2025-01-10", "US1", "STOCK", -500),            # dichiarativo: non entra nello zainetto del broker
                V("2025-05-02", "IE1", "FUND", -100),             # minusvalenza di ETF: redditi diversi
                V("2025-06-02", "IE2", "FUND", 300, tax=78),      # plusvalenza di ETF: redditi di capitale, non compensa
                V("2025-07-02", "IE3", "FUND", -50, "iShares Physical Gold ETC"),
                V("2025-08-02", "US1", "STOCK", 120, tax=0),      # assorbita dallo zainetto (100 + 50 → 30 residui)
                V("2026-02-02", "IT5", "BOND", -100),             # titolo di Stato: 48,08
                V("2026-03-02", "DE1", "STOCK", 40, tax=2.6)]     # consuma i 30 del 2025, poi 10 dai 48,08 del 2026
        z = F.zainetto_da_vendite(vend, {}, date(2026, 12, 21), ricalcoli=0)
        self.assertEqual(z["minusvalenze"], [dict(anno=2026, importo=38.08, fonte="operazioni")])
        self.assertEqual(z["imposta_modello"], 0)
        self.assertEqual(z["imposta_trattenuta"], 2.6)
        self.assertEqual(F.natura_vendita(V("2026-01-01", "GB00B15KXQ89", "FUND", 1, "WisdomTree Copper"), {})["compensabile"], True)
        self.assertEqual(F.natura_vendita(V("2026-01-01", "IE00X", "FUND", 1, "Global Aggregate Bond"),
                                          {"IE00X": dict(gruppo="Obbligazioni governative")})["compensabile"], False)
        real = F.realizzato_da_vendite(vend, {})
        self.assertEqual([(r["anno"], r["regime"]) for r in real], [(2025, "amministrato"), (2025, "dichiarativo"), (2026, "amministrato")])
        # quarto anno dopo: le minusvalenze del 2021 non valgono nel 2026
        old = F.zainetto_da_vendite([V("2021-06-01", "US1", "STOCK", -80), V("2026-01-02", "US1", "STOCK", 80)], {}, date(2026, 6, 1), dal="2021-01-01")
        self.assertEqual(old["minusvalenze"], [])
        self.assertAlmostEqual(old["imposta_modello"], 80 * 0.26, places=2)

    def test_andamento_conto(self):
        import fa_andamento as A
        # 1000 versati, comprato X a 10 (100 quote), X sale a 11; poi versati altri 1000: il rendimento del conto
        # deve essere +10% e non contare il versamento; Y senza serie si valuta con le sue operazioni
        car = dict(storia=[["2026-01-02", {"X": [100.0, 1000.0]}], ["2026-01-06", {"X": [100.0, 1000.0], "Y": [10.0, 500.0]}],
                           ["2026-01-08", {"X": [100.0, 1000.0]}]],
                   prezzi={"X": [["2026-01-02", 10.0]], "Y": [["2026-01-06", 50.0], ["2026-01-08", 40.0]]},
                   conto=dict(versamenti_netti=2000.0, flussi=[["2026-01-02", 1000.0], ["2026-01-05", 1000.0]],
                              giorni=[["2026-01-02", 1000.0, 0.0], ["2026-01-05", 1000.0, 1000.0], ["2026-01-06", 0.0, 500.0],
                                      ["2026-01-08", 0.0, 900.0]], costi={}))
        prices = {"X.MI": {"2026-01-02": 10.0, "2026-01-05": 11.0, "2026-01-06": 11.0, "2026-01-07": 11.0, "2026-01-08": 11.0}}
        out = A.serie(car, {"X": "X.MI"}, prices, [], min_conto=0)
        p = {r[0]: r for r in out["punti"]}
        self.assertAlmostEqual(p["2026-01-05"][3], 110.0, places=2)
        self.assertAlmostEqual(p["2026-01-06"][3], 110.0, places=2)       # acquisto di Y: nessun rendimento
        self.assertAlmostEqual(p["2026-01-08"][3] / p["2026-01-06"][3], (1100 + 900) / (1100 + 500 + 500), places=4)  # Y venduto a 40
        self.assertEqual(out["metodo"], "conto")
        self.assertEqual(out["stimati"], 1)
        self.assertEqual(out["conto"]["guadagno"], 0.0)
        self.assertAlmostEqual(A.xirr([["2025-01-01", 1000]], "2026-01-01", 1100), 0.0999, places=3)

    def test_consiglio_risultato_reale(self):
        import fa_consiglio as C
        A = dict(metodo="conto", punti=[["2024-12-30", 1, 1, 100.0, 100.0], ["2025-06-30", 1, 1, 110.0, 104.0],
                                         ["2025-12-31", 1, 1, 121.0, 110.0], ["2026-12-18", 1, 1, 133.1, 121.0]],
                 conto=dict(guadagno=500.0, versato=5000.0, rendimento_annuo=0.08, costi=dict(commissioni=40.0, imposte_vendite=10.0)))
        R = C.risultato_reale(A)
        self.assertEqual(R["rendimento"], 0.331)
        self.assertEqual([(x["anno"], x["conto"], x["passivo"]) for x in R["per_anno"]], [("2024", 0.0, 0.0), ("2025", 0.21, 0.1), ("2026", 0.1, 0.1)])
        txt = C._key_numbers(dict(andamento=A, fisco=dict(zainetto_totale=300.0, zainetto_fonte="operazioni",
                                                         zainetto=[dict(anno=2026, importo=300.0, scade="2030-12-31")])))
        self.assertIn("costi pagati 50 €", txt)
        self.assertIn("300.0 € del 2026 entro il 2030-12-31", txt)
        self.assertIsNone(C.risultato_reale(None))

    def test_parse_rejects_incomplete(self):
        import fa_import as I
        with self.assertRaises(ValueError):
            I.parse(self.TEXT.replace("NUMERO DI POSIZIONI: 2", "NUMERO DI POSIZIONI: 3"))


class Costi(unittest.TestCase):
    def test_costi_per_anno_dal_csv_e_riepilogo(self):
        import fa_costi as K
        import fa_movimenti as M
        rows = [dict(datetime="1", date="2025-01-02", category="TRADING", type="BUY", symbol="X", shares="10", amount="-1000", fee="-1"),
                dict(datetime="2", date="2025-02-03", category="TRADING", type="BUY", symbol="X", shares="1", amount="-100", fee=""),
                dict(datetime="3", date="2026-06-02", category="TRADING", type="SELL", symbol="X", shares="-5", amount="600", fee="-1", tax="-12.74")]
        pos = M.rebuild(rows)
        ca = pos["_conto"]["costi_anno"]
        self.assertEqual(ca["2025"], dict(commissioni=1.0, tobin=0.0, imposte_vendite=0.0, ordini=2, ordini_gratuiti=1))
        self.assertEqual((ca["2026"]["ordini"], ca["2026"]["imposte_vendite"]), (1, 12.74))
        carico = dict(storia=pos["_storia"], prezzi=pos["_prezzi"], vendite=pos["_vendite"], conto=pos["_conto"])
        r = K.riepilogo(carico)
        a25, a26 = r["anni"]
        self.assertEqual((a25["anno"], a25["ordini"], a25["gratuiti"], a25["piccoli"], a25["commissioni_stimate"]), ("2025", 2, 1, 1, False))
        self.assertAlmostEqual(a25["acquisti"], 1100)
        self.assertAlmostEqual(a26["vendite"], 600)
        self.assertAlmostEqual(a26["spread"], 0.9)
        self.assertAlmostEqual(a26["attrito"], 1.9)

    def test_commissioni_stimate_riportate_al_totale(self):
        import fa_costi as K
        carico = dict(storia=[["2025-01-02", {"X": [10, 100]}], ["2026-01-02", {"X": [20, 200]}]],
                      prezzi={"X": [["2025-01-02", 10.0], ["2026-01-02", 10.0]]}, conto=dict(costi=dict(commissioni=1.0)))
        r = K.riepilogo(carico)
        self.assertEqual([a["commissioni"] for a in r["anni"]], [0.5, 0.5])
        self.assertTrue(r["anni"][0]["commissioni_stimate"])

    def test_versamento_va_sugli_strumenti_sotto_peso(self):
        import fa_costi as K
        picks = [dict(t="A", nome="A", ruolo="Base azionaria", importo=7000, attuale=6600),
                 dict(t="B", nome="B", ruolo="Obbligazioni", importo=2000, attuale=1900),
                 dict(t="C", nome="C", ruolo="Satellite", importo=500, attuale=600),
                 dict(t="L", nome="L", ruolo="Liquidità", importo=500, attuale=0)]
        v = K.ripartisci_versamento(picks, 300)
        self.assertEqual({r["t"]: r["importo"] for r in v["righe"]}, {"A": 240.0, "B": 60.0})
        self.assertTrue(v["ribilancia"])
        v = K.ripartisci_versamento(picks, 1000)          # oltre le mancanze: il resto secondo i pesi del modello
        self.assertAlmostEqual(sum(r["importo"] for r in v["righe"]), 1000, places=1)
        self.assertIn("C", {r["t"] for r in v["righe"]})
        v = K.ripartisci_versamento(picks, 30)            # righe sotto 25 € accorpate alla più grande
        self.assertEqual([r["t"] for r in v["righe"]], ["A"])

    def test_zainetto_usato_vendendo_e_ricomprando(self):
        pool = [dict(importo=300.0, anno=2026)]
        held = {"AZ": dict(nome="Az", valore=1000.0, costo=800.0, isin="IT0001", classe="Azione"),
                "AZ2": dict(nome="Az2", valore=1000.0, costo=600.0, isin="US0001", classe="Azione"),
                "ETF": dict(nome="Etf", valore=5000.0, costo=3000.0, classe="ETF azionario"),
                "VEN": dict(nome="Ven", valore=900.0, costo=100.0, classe="Azione"),
                "POCO": dict(nome="Poco", valore=1000.0, costo=990.0, classe="Azione")}
        r = Adv.realizza_plusvalenze(pool, held, {}, {"VEN"}, 1.0)
        self.assertEqual([x["t"] for x in r], ["AZ2"])                # il guadagno più grande, ETF e vendite escluse
        self.assertAlmostEqual(r[0]["quota"], 0.75)                    # basta il 75% per usare 300 €
        self.assertAlmostEqual(r[0]["plusvalenza"], 300)
        self.assertAlmostEqual(r[0]["risparmio"], 300 * 0.26 - (2 + 0.002 * 750))
        self.assertLess(pool[0]["importo"], 1e-9)
        pool = [dict(importo=10.0, anno=2026)]                          # risparmio sotto i costi più 5 €: niente
        self.assertEqual(Adv.realizza_plusvalenze(pool, held, {}, set(), 1.0), [])

    def test_tenuti_fuori_quota_entro_lo_spazio_dei_satelliti(self):
        fz = [dict(t="A", nome="A", punteggio=90, giudizio="Accumula"), dict(t="B", nome="B", punteggio=80, giudizio="Mantieni"),
              dict(t="C", nome="C", punteggio=80, giudizio="Mantieni"), dict(t="D", nome="D", punteggio=60, giudizio="Mantieni")]
        held = {"A": dict(valore=500, costo=400, classe="Azione"), "B": dict(valore=700, costo=500, classe="Azione"),
                "C": dict(valore=400, costo=300, classe="Azione"), "D": dict(valore=300, costo=100, classe="Azione")}
        prof = dict(_minusvalenze=[dict(importo=800.0, anno=2026)])
        kept, out = Adv.limita_tenuti(fz, held, {}, prof, 10000.0, 0.1)    # 1.000 € di spazio, imposte coperte
        self.assertEqual([x["t"] for x in kept], ["A", "C"])                # per punteggio, finché c'è spazio
        self.assertEqual([x["t"] for x, _ in out], ["B", "D"])
        self.assertIn("zainetto", out[0][1])
        kept, out = Adv.limita_tenuti(fz, held, {}, {}, 10000.0, 0.08)      # senza zainetto: prima chi costerebbe più imposta
        self.assertEqual([x["t"] for x in kept], ["B"])
        kept, out = Adv.limita_tenuti(fz, held, {}, prof, 10000.0, 0.5)     # spazio sufficiente: nessuna vendita
        self.assertEqual(out, [])

    def test_ordine_minimo(self):
        self.assertEqual(Adv.ordine_minimo(dict(importo_minimo_eur=500)), 250)
        self.assertEqual(Adv.ordine_minimo(dict(importo_minimo_eur=2000)), 500)
        self.assertEqual(Adv.ordine_minimo(dict(importo_minimo_eur=500, ordine_minimo_eur=100)), 125)

class QuadroRT(unittest.TestCase):
    def test_dichiarativo_per_anno(self):
        import fa_fisco as Fi
        from datetime import date
        v = [dict(d="2022-03-01", isin="US0000000001", classe="STOCK", nome="A", risultato=-30.0, corrispettivo=70.0, costo=100.0),
             dict(d="2024-05-01", isin="US0000000002", classe="STOCK", nome="B", risultato=50.0, corrispettivo=150.0, costo=100.0),
             dict(d="2024-06-01", isin="IE0000000003", classe="FUND", nome="ETF C", risultato=20.0, corrispettivo=120.0, costo=100.0),
             dict(d="2024-07-01", isin="IE0000000004", classe="FUND", nome="ETF D", risultato=-5.0, corrispettivo=95.0, costo=100.0),
             dict(d="2025-05-01", isin="US0000000005", classe="STOCK", nome="E", risultato=99.0, corrispettivo=199.0, costo=100.0)]
        y = {r["anno"]: r for r in Fi.dichiarativo(v, {}, date(2026, 12, 30))}
        self.assertEqual(sorted(y), [2022, 2024])  # dopo la migrazione pensa il broker
        self.assertEqual(y[2022]["minus_da_riportare"], 30.0)
        b = y[2024]
        self.assertEqual((b["corrispettivi"], b["costi"]), (245.0, 200.0))  # ETF in guadagno fuori dal quadro RT
        self.assertEqual(b["netto"], 45.0)
        self.assertEqual(b["minus_pregresse_usate"], 30.0)
        self.assertEqual(b["imposta_con_pregresse"], 3.9)
        self.assertEqual(b["imposta_senza_pregresse"], 11.7)
        self.assertEqual(b["rm_plusvalenze_etf"], 20.0)
        self.assertEqual(b["stato"], "scaduta: integrativa o ravvedimento")


class QuotatiDaPoco(unittest.TestCase):
    def test_analisi_parziale(self):
        import fa_analysis as An
        c = [100 * (1.01 ** i) for i in range(25)]
        self.assertIsNone(An.tech_metrics(c[:19]))
        m = An.tech_metrics(c)
        self.assertEqual(m["storico_breve"], 25)
        piena = An.tech_metrics([100 * (1.01 ** i) for i in range(200)])
        self.assertNotIn("storico_breve", piena)
        self.assertLess(abs(m["trend"] - 50), abs(piena["trend"] - 50))  # poca storia: vicino al neutro


class Giornata(unittest.TestCase):
    def test_ricalibrazione_prudente(self):
        """Un fattore che anticipa davvero i rendimenti guadagna peso, di poco e non più di una volta a settimana."""
        import random, tempfile, json as J
        from datetime import date, timedelta
        import fa_giornata as G, fa_decision as Dd
        rnd = random.Random(7)
        giorni = []
        d = date(2026, 1, 1)
        while len(giorni) < 120:
            if d.weekday() < 5:
                giorni.append(d.isoformat())
            d += timedelta(days=1)
        tick = [f"T{i}" for i in range(40)]
        opp = {t: rnd.uniform(20, 90) for t in tick}
        series = {}
        for t in tick:  # rendimento giornaliero legato all'opportunità: l'opportunità anticipa, la salute no
            c, px = [], 100.0
            for _ in giorni:
                px *= 1 + (opp[t] - 55) / 55 * 0.002 + rnd.gauss(0, 0.004)
                c.append(px)
            series[t] = dict(d=giorni, c=c)
        with tempfile.TemporaryDirectory() as tmp:
            st = Path(tmp)
            res = [dict(t=t, nome=t, punteggio=50, opportunita=opp[t], salute=rnd.uniform(20, 90), forza_relativa=rnd.uniform(0, 100), sentiment=50) for t in tick]
            for g in giorni[:-25]:
                self.assertGreater(G.registra_fattori(st, g, res), 0)
            self.assertEqual(G.registra_fattori(st, giorni[-26], res), 0)  # stessa data: niente doppioni
            out = G.ricalibra(st, series, Dd.PESI_BASE, giorni[-1])
            self.assertEqual(out["stato"], "modificati")
            self.assertAlmostEqual(out["pesi"]["opportunita"], Dd.PESI_BASE["opportunita"] + G.PASSO)
            self.assertAlmostEqual(out["pesi"]["opportunita"] + out["pesi"]["salute"], Dd.PESI_BASE["opportunita"] + Dd.PESI_BASE["salute"])
            again = G.ricalibra(st, series, Dd.PESI_BASE, giorni[-1])  # stessa settimana: fermo
            self.assertAlmostEqual(again["pesi"]["opportunita"], out["pesi"]["opportunita"])
            w = G.carica_pesi(st, Dd.PESI_BASE)
            self.assertAlmostEqual(w["opportunita"], out["pesi"]["opportunita"])
            (st / "storico" / "pesi_auto.json").write_text(J.dumps({"pesi": {"opportunita": 9, "ignoto": 1}}))
            w = G.carica_pesi(st, Dd.PESI_BASE)  # un file manomesso non porta i pesi fuori dai limiti
            self.assertAlmostEqual(w["opportunita"], Dd.PESI_BASE["opportunita"] + G.LIMITE)
            self.assertNotIn("ignoto", w)

    def test_mattina_e_sera(self):
        import fa_giornata as G
        res = [dict(t="A", nome="Alfa", punteggio=80, giudizio="Compra", in_portafoglio=True, ue=True),
               dict(t="B", nome="Beta", punteggio=40, giudizio="Osserva", ue=True)]
        data = dict(scanner=dict(temi=[dict(id="x", nome="Tema X", attenzione=70, titoli=[dict(t="A"), dict(t="B"), dict(t="Z")])]),
                    consulente=dict(piano=dict(fasi=[dict(quando="Subito", ordini=[dict(t="A", tipo="acquisto")])])),
                    regime=dict(etichetta="Neutrale"), portafoglio=dict(posizioni=[dict(t="A", nome="Alfa", var_giorno=12.5)]))
        m = G.mattina(data, res)
        self.assertEqual([x["t"] for x in m["temi"][0]["titoli"]], ["A", "B"])
        self.assertEqual(m["temi"][0]["in_portafoglio"], ["A"])
        self.assertIn("1 ordine nel piano", m["testo"])
        ser = {"A": dict(d=["2026-12-28", "2026-12-29"], c=[100, 103]), "B": dict(d=["2026-12-28", "2026-12-29"], c=[100, 98])}
        s = G.sera(data, res, ser, "2026-12-29")
        self.assertEqual(s["migliori"][0]["t"], "A")
        self.assertEqual(s["peggiori"][0]["t"], "B")
        self.assertIn("+12 €", s["testo"])


class Pagina(unittest.TestCase):
    def test_script_della_pagina_senza_errori_di_sintassi(self):
        """Un errore di sintassi (anche un nome dichiarato due volte) svuota tutta la pagina e l'app."""
        import re, shutil, subprocess, tempfile
        node = shutil.which("node")
        if not node:
            self.skipTest("node non disponibile")
        html = (ROOT / "fa_dashboard.html").read_text(encoding="utf-8")
        for i, js in enumerate(re.findall(r"<script(?: [^>]*)?>(.*?)</script>", html, re.S)):
            if not js.strip():
                continue
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
                f.write(js)
            r = subprocess.run([node, "--check", f.name], capture_output=True, text=True)
            Path(f.name).unlink()
            self.assertEqual(r.returncode, 0, f"script {i}: {r.stderr[-400:]}")


class Notifiche(unittest.TestCase):
    def test_eventi_e_invio(self):
        import fa_notifiche as N, tempfile
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.hazmat.primitives import serialization
        pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        dati = lambda ordini, agg="2027-01-04", fase="dibattito", allerte=(): dict(generato="2027-01-05T07:00",
            consulente=dict(piano=dict(fasi=[dict(quando="Oggi", ordini=[dict(tipo=t, t=x, importo=100) for t, x in ordini])])),
            portafoglio=dict(aggiornamento=dict(aggiornato=agg, fonte="operazioni")), allerte=[dict(t=None, testo=a) for a in allerte],
            consiglio=dict(sessione="2027-01-04", stato=dict(fase=fase)))
        inviati = []
        def post(url, body, head):
            if "oauth2" in url:
                return {"access_token": "t"}
            m = json.loads(body)["message"]
            if m["token"] == "morto":
                raise RuntimeError('{"status": 404, "errore": "UNREGISTERED"}')
            inviati.append((m["token"], m["notification"]["title"], m["data"]["vai"]))
            return {}
        with tempfile.TemporaryDirectory() as tmp:
            st = Path(tmp); (st / "config").mkdir()
            (st / "config" / "firebase-sa.json").write_text(json.dumps(dict(type="service_account", project_id="p", client_email="a@b", private_key=pem)))
            (st / "config" / "notifiche.json").write_text(json.dumps(dict(dispositivi=[dict(token="tel", categorie=dict(dati=False)), dict(token="morto")])))
            r = N.invia(st, dati([("vendita", "AAA")]), post)
            self.assertEqual([x[1] for x in inviati], ["Notifiche attive"])          # primo ciclo: solo il benvenuto
            self.assertEqual(r["dispositivi"], 1)                                       # il telefono disinstallato è tolto
            self.assertNotIn("morto", (st / "config" / "notifiche.json").read_text())
            inviati.clear()
            N.invia(st, dati([("vendita", "AAA")]), post)
            self.assertEqual(inviati, [])                                               # niente di nuovo, niente notifiche
            N.invia(st, dati([("vendita", "AAA"), ("acquisto", "BBB")], agg="2027-01-06", fase="chiusa", allerte=["Una posizione pesa troppo"]), post)
            self.assertEqual([x[1] for x in inviati], ["2 ordini da fare", "Allerta del portafoglio", "Consiglio delle AI concluso"])  # «dati» spento
            self.assertEqual(inviati[0][2], "oggi")


class PianoCorrente(unittest.TestCase):
    def test_piano_e_valutazione(self):
        import fa_consiglio as K, tempfile
        data = dict(generato="2027-01-04T07:00", consulente=dict(capitale=1000, parametri=dict(n=4, scelta={}),
                    portafoglio=[dict(t="AAA", nome="A", ruolo="base", peso=0.5, azione="Accumula", extra=1)],
                    fuori_modello=[dict(t="BBB", azione="Vendi tutto", motivo="fuori quota")],
                    scartati=[dict(t="CCC", punteggio=60, motivo="nessun posto")],
                    piano=dict(fasi=[dict(fase=1, quando="oggi", ordini=[dict(tipo="vendi", t="BBB", importo=100)])], fisco={})))
        P = K.piano_corrente(data)
        self.assertEqual((P["modello"][0]["azione"], P["fuori_modello"][0]["t"], P["ordini"][0]["fase"], P["opportunita"][0]["t"]),
                         ("Accumula", "BBB", 1, "CCC"))
        self.assertNotIn("extra", P["modello"][0]); self.assertNotIn("scelta", P["parametri"])
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "valutazione.json").write_text(json.dumps(dict(voci=[dict(t="BBB", verdetto="conferma")])))
            self.assertEqual(K._session(Path(tmp))["valutazione"]["voci"][0]["t"], "BBB")
            self.assertIsNone(K._session(Path(tmp) / "x")["valutazione"])


class ConsiglioPR(unittest.TestCase):
    def test_implementazioni_con_stato_delle_pull_request(self):
        import fa_consiglio as K
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "consiglio" / "2026-01-05"
            d.mkdir(parents=True)
            u5, u6 = "https://github.com/o/r/pull/5", "https://github.com/o/r/pull/6"
            (d / "STATO.json").write_text(json.dumps(dict(sessione="2026-01-05", fase="chiusa", pull_request=[u5])))
            (d / "esiti.json").write_text(json.dumps(dict(proposte=[dict(id="claude-1-1", esito="supera", pr=u5, adottata=None)])))
            (d / "sintesi.md").write_text(f"Lavoro suggerito poi fatto: [#6]({u6}).")
            self.assertEqual(K.pr_della_sessione(d), [u5, u6])
            orig = K.stato_pr
            K.stato_pr = lambda urls, token=None: {u5: dict(numero=5, titolo="t", stato="unita", data="2026-01-07")}
            try:
                s = K.summary(Path(tmp), leggi_pr=True)
            finally:
                K.stato_pr = orig
            self.assertEqual([x.get("stato") for x in s["implementazioni"]], ["unita", None])


class FascicoloGiornata(unittest.TestCase):
    def test_giornata_nel_fascicolo(self):
        import fa_consiglio as C
        g = {"ultima": "sera", "pesi_in_uso": {"forza": 0.55},
             "pesi": {"stato": "in raccolta", "storia": [1, 2, 3]},
             "sera": {"migliori": list(range(30))}, "mattina": {"temi": []}}
        o = C._giornata(g)
        self.assertEqual(o["ricalibrazione"], {"stato": "in raccolta"})
        self.assertEqual(len(o["sera"]["migliori"]), 12)
        self.assertIsNone(C._giornata(None))



if __name__ == "__main__":
    unittest.main()
