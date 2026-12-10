# FinAgent

Cruscotto personale di supporto alle decisioni di investimento. Ogni sera, dopo la chiusura di Wall Street, un ciclo su GitHub Actions esegue cinque motori e pubblica una pagina cifrata su GitHub Pages.

| Motore | File | Cosa fa |
|---|---|---|
| Ricerca | `fa_research.py` | Prezzi giornalieri a 5 anni, multipli, bilanci e consenso degli analisti (Yahoo Finance), tassi, spread, VIX, BTP e Bund (FRED), notizie per titolo e di mercato. Ogni fonte che non risponde diventa una lacuna dichiarata. |
| Analisi | `fa_analysis.py` | Trend, momentum, volatilità, ribassi, RSI, beta, forza rispetto al benchmark; valutazione, qualità, crescita e consenso in percentili; tono delle notizie. |
| Approfondimento | `fa_decision.py` | Quattro strategie a confronto per ogni strumento (scelta sul primo 60% dello storico, verifica sul resto), livelli di invalidazione e obiettivo, pro, contro e rischi. |
| Confronto | `fa_decision.py` | Forza relativa in percentile dentro la famiglia, classifica nel gruppo, alternativa migliore, collaudo storico delle probabilità. |
| Decisione | `fa_decision.py`, `fa_portfolio.py` | Giudizio per strumento (Compra/Osserva/Evita, oppure Accumula/Mantieni/Alleggerisci/Vendi se in portafoglio) da salute, opportunità, adeguatezza al profilo, regime di mercato e strategia; rischio del portafoglio e piano di ribilanciamento. |
| Verifica | `fa_ledger.py` | Registro dei giudizi scritto prima dell'esito e confrontato con i prezzi a 5, 20 e 60 sedute. |

L'universo (`fa_universe.json`) conta 144 strumenti: ETF azionari, settoriali, obbligazionari, monetari, materie prime, valute e cripto, più azioni USA, italiane ed europee. Gli strumenti in portafoglio fuori universo vengono aggiunti in automatico.

## Privacy

Il codice è pubblico, i dati no:

- portafoglio, profilo e registro dei giudizi stanno in un repository **privato** di stato;
- la pagina pubblicata contiene solo `index.html` e `data.enc`, cifrato con AES-256-GCM (chiave PBKDF2-SHA256 della frase segreta). La pagina chiede la frase una volta per dispositivo e decifra nel browser;
- senza `FA_PAGE_KEY` il ciclo rifiuta di pubblicare.

## Configurazione (una volta)

1. Crea un repository **privato** per lo stato (es. `fin-agent-state`) e copiaci il contenuto di `templates/state/`. Modifica `config/profilo.json` e `config/portafoglio.json`.
2. Crea un token *fine-grained* con permesso **Contents: Read and write** solo su quel repository.
3. Nel repository `fin-agent`, in *Settings → Secrets and variables → Actions*, aggiungi:
   - `FA_STATE_TOKEN`: il token;
   - `FA_STATE_REPOSITORY`: `proprietario/fin-agent-state`;
   - `FA_PAGE_KEY`: una frase segreta di almeno 12 caratteri (è quella da digitare nella pagina).
4. In *Settings → Pages* scegli **Source: GitHub Actions**.
5. Avvia il workflow *FinAgent - ciclo e cruscotto* con **Run workflow**. Poi parte da solo alle 21:40 UTC (22:40 a Roma d'inverno, 23:40 d'estate), dal lunedì al venerdì.

## Portafoglio e profilo

`config/portafoglio.json` nel repository di stato:

```json
{"liquidita_eur": 5000,
 "posizioni": [{"ticker": "SWDA.MI", "quantita": 10, "prezzo_medio": 95.2, "data_acquisto": "2025-03-10"}]}
```

Il ticker è quello di Yahoo Finance (`.MI` Borsa Italiana, `.DE` Xetra, `.PA` Parigi, nessun suffisso per gli USA). Il prezzo medio va espresso nella valuta di quotazione.

`config/profilo.json`: `obiettivo` (crescita, reddito, bilanciato, preservazione), `orizzonte_anni`, `rischio` (basso, medio, alto), `max_peso_posizione`, `max_peso_fondo_diversificato`, `esclusioni` (ticker o classi) e, facoltativa, `allocazione_obiettivo` (es. `{"Azioni": 60, "Obbligazioni": 30, "Liquidità e monetario": 5, "Materie prime e oro": 5}`).

## Uso locale

```
pip install cryptography
python -m unittest discover -s tests
python fa_run.py --state ../fin-agent-state --site site --plain
python -m http.server --directory site
```

`--plain` scrive i dati in chiaro: solo per provare sul proprio computer, mai da pubblicare.

## Limiti

Dati gratuiti, possibili ritardi o errori. La componente fondamentale non è collaudata sul passato (lo storico dei bilanci non è gratuito). Le probabilità sono frequenze osservate sul passato, non previsioni garantite. Non è consulenza finanziaria: i giudizi sono l'esito automatico di regole dichiarate.

La versione precedente del cruscotto è in `legacy/`.
