# FinAgent

Cruscotto personale di supporto alle decisioni di investimento. Ogni mattina, prima dell'apertura delle borse europee, un ciclo su GitHub Actions esegue in sequenza i motori di ricerca, analisi, confronto, decisione e consulenza (ognuno riceve solo l'uscita del precedente) e pubblica una pagina cifrata su GitHub Pages.

| Motore | File | Cosa fa |
|---|---|---|
| Ricerca | `fa_research.py` | Prezzi giornalieri a 5 anni, multipli, bilanci e consenso degli analisti (Yahoo Finance), tassi, spread, VIX, BTP e Bund (FRED), notizie per titolo e di mercato. Ogni fonte che non risponde diventa una lacuna dichiarata. |
| Scanner | `fa_scanner.py`, `fa_themes.json` | Rassegna del mattino: future USA, Asia, materie prime, valute e cripto; 31 temi di mercato con attenzione (volume di notizie rispetto alla propria media, movimento rispetto alla volatilità, volumi), stagionalità storica rispetto all'S&P 500 e sensibilità a tassi, dollaro e petrolio; maggiori movimenti su circa 270 titoli ed ETF più le liste Yahoo USA; trimestrali in arrivo e appena pubblicate con sorpresa sugli utili; stacchi di dividendo a 30 giorni; cambi di giudizio degli analisti; notizie da 16 fonti classificate per evento. |
| Analisi | `fa_analysis.py` | Solo misure: trend, momentum, volatilità, ribassi, RSI, beta, forza rispetto al benchmark; valutazione, qualità, crescita e consenso in percentili; tono delle notizie. |
| Confronto | `fa_compare.py` | Forza relativa in percentile dentro la famiglia, collaudo storico delle probabilità, quattro strategie messe alla prova su ogni strumento (scelta sul primo 60% dello storico, verifica sul resto), regime di mercato. |
| Decisione | `fa_decision.py` | Giudizio per strumento (Compra/Osserva/Evita, oppure Accumula/Mantieni/Alleggerisci/Vendi se in portafoglio) da salute, opportunità, adeguatezza al profilo, regime e strategia; livelli di invalidazione e obiettivo; **fascia di acquisto**: sopra il limite superiore «Compra» diventa «Osserva» finché il prezzo non rientra. |
| Importazione | `fa_import.py` | Legge l'estratto PDF «Patrimonio netto» di Trade Republic caricato in `estratti/` del repository privato: quantità, ISIN, liquidità; aggiorna `config/portafoglio.json` conservando prezzi di carico e note, registra le variazioni (operazioni manuali), segnala gli abbinamenti ISIN→ticker nuovi da verificare e cancella il PDF. |
| Consulente | `fa_advisor.py`, `fa_portfolio.py` | Dall'allocazione del profilo a un portafoglio modello di pochi strumenti (da 4 a 12 secondo il capitale): base azionaria mondiale, satelliti scelti tra i migliori «Compra» (al massimo due per settore entro il 10% del portafoglio, poco correlati; le posizioni già in portafoglio che passano ancora le soglie ma restano senza posto si tengono senza aumentarle, finché insieme ai satelliti restano nella quota con la sua banda di tolleranza), una o due obbligazioni, oro o materie prime, monetario. Piano di transizione in tre fasi (subito; entro 4-6 settimane; al ribilanciamento trimestrale per le posizioni buone fuori modello) finanziato dalle vendite, con commissioni e imposte stimate e soglia minima di intervento; controllo del rischio rispetto ai limiti del profilo; simulazione storica e prova nelle crisi; motivo esplicito per ogni strumento scartato o posizione fuori modello. Il resto dell'universo resta in osservazione. |
| Stress test e taratura | `fa_backtest.py` → `fa_tuning.json` | Riapplica le regole del consulente mese per mese dal 2011 (solo prezzi noti a ogni data, costi e imposte italiane sulle plusvalenze realizzate inclusi, banda di tolleranza sui pesi) su migliaia di combinazioni di parametri per ciascun livello di rischio; sceglie la combinazione più robusta (rendimento tipico e peggiore su 3 anni, limiti di ribasso e volatilità, altopiano stabile, verifica anche con soli ETF), con verifica in avanti, crisi e sensibilità. Gira in automatico il primo lunedì del mese (risultato nello stato privato) o dal pulsante *Run workflow* con «taratura». Richiede numpy. |
| Verifica e porta statistica | `fa_verifica.py` → `fa_verifica.json` | Collauda configurazioni fissate (parametri in uso nel profilo, scelta dello studio, candidati, vecchie regole) nelle quattro prove contro il passivo, con identità completa del risultato (parametri, obiettivo, universo, date, versione del codice e dei dati). Porta di adozione: bootstrap a blocchi in coppia dei differenziali giornalieri, livello corretto per il numero di varianti provate, 4 prove su 4, ripetuta con costi triplicati. Non cambia nessuna scelta: dice se un vantaggio è distinguibile dal caso. |
| Verifica | `fa_ledger.py` | Registro dei giudizi scritto prima dell'esito e confrontato con i prezzi a 5, 20 e 60 sedute. |

L'universo (`fa_universe.json`) conta 173 strumenti: ETF azionari, settoriali e tematici (anche UCITS acquistabili in Italia), obbligazionari, monetari, materie prime, valute e cripto, più azioni USA, italiane ed europee. Gli strumenti in portafoglio fuori universo vengono aggiunti in automatico.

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
5. Avvia il workflow *FinAgent - ciclo e cruscotto* con **Run workflow**. Poi parte da solo alle 06:17 UTC (07:17 a Roma d'inverno, 08:17 d'estate), dal lunedì al venerdì: le chiusure USA sono definitive, l'Asia ha quasi chiuso e i future sono aggiornati, prima delle 09:00 di Piazza Affari. Lo scanner salva nello stato privato la cronologia dell'attenzione per tema (`scanner/temi.jsonl`): il confronto con la media del tema diventa attivo dopo 5 giorni.

## Portafoglio e profilo

`config/portafoglio.json` nel repository di stato:

```json
{"liquidita_eur": 5000,
 "posizioni": [{"ticker": "SWDA.MI", "quantita": 10, "prezzo_medio": 95.2, "data_acquisto": "2025-03-10"}]}
```

Il ticker è quello di Yahoo Finance (`.MI` Borsa Italiana, `.DE` Xetra, `.PA` Parigi, nessun suffisso per gli USA). Il prezzo medio va espresso nella valuta di quotazione.

`config/profilo.json`: `obiettivo` (crescita, reddito, bilanciato, preservazione), `orizzonte_anni`, `rischio` (basso, medio, alto), `max_peso_posizione`, `max_peso_fondo_diversificato`, `esclusioni` (ticker o classi); per il consulente `capitale_eur` (altrimenti il valore del portafoglio, o 10.000 € di esempio), `numero_strumenti_max`, `importo_minimo_eur` (1000), `commissione_eur` (1, costo per ordine), `quota_satellite`, `numero_satelliti`, `forza_ingresso`, `forza_uscita`, `filtro_trend`, `tattica_punti` (se assenti valgono i valori tarati dallo stress test per il livello di rischio), `tattica_regime` (true/false); facoltativa, `allocazione_obiettivo` (es. `{"Azioni": 60, "Obbligazioni": 30, "Liquidità e monetario": 5, "Materie prime e oro": 5}`).

`config/non_disponibili.json` (facoltativo): gli strumenti che Trade Republic non offre, per ISIN o ticker. L'elenco si tiene a mano: se cercando l'ISIN nell'app non compare, si aggiunge qui.

```json
{"strumenti": [{"isin": "IE00BD6FTQ80", "nota": "non trovato nell'app il 22/12/2026"}]}
```

Uno strumento in elenco resta in osservazione ma non riceve mai «Compra» e non entra nel modello. Al suo posto va un ETF sullo stesso indice (gruppi in `stesso_indice` di `fa_universe.json`), meglio se già in portafoglio, altrimenti il migliore disponibile per quel ruolo. Se lo si possiede già, si tiene senza aumentarlo. Un ETF in portafoglio con giudizio non negativo non viene mai scambiato con un altro sullo stesso indice, anche se entrambi sono disponibili. Voci non riconosciute ed errori di sintassi compaiono tra i dati mancanti della pagina. La taratura a ritroso (`fa_backtest.py`) non usa questo elenco.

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

## Aggiornare il portafoglio dopo operazioni manuali

**Dal telefono, con il solo CSV.** Da *Oggi → Dati* (`#invio`) si manda l'esportazione delle operazioni di
Trade Republic all'archivio privato. Su Android, installando la pagina da Chrome (*Aggiungi a schermata Home → Installa*),
FinAgent compare tra le voci di «Condividi» (`web/manifest.webmanifest`, `web/sw.js`). Prima dell'invio il telefono toglie
nomi, IBAN, causali, negozi e codici delle operazioni. Serve una chiave GitHub a grana fine limitata all'archivio privato
(solo *Contents: read and write*), che resta nel browser. `fa_movimenti.py` aggiorna posizioni e liquidità solo se il CSV
contiene tutta la storia del conto (la confronta con quella già nota); altrimenti lo rifiuta e non cambia nulla.

In alternativa, con il PDF:

1. Scarica dall'app Trade Republic il PDF *Estratto del patrimonio netto*.
2. Caricalo in `estratti/` nel repository privato dello stato (GitHub: *Add file → Upload files → Commit changes*).
3. Entro 15-20 minuti il workflow `sorveglia-stato.yml` se ne accorge e avvia il ciclo: importa, ricalcola consulente e piano, cancella il PDF. Lo stesso vale per ogni modifica in `config/` (profilo, prezzi medi, liquidità). Esito ed eventuali errori dell'importazione sono in `storico/importazione.json` e nella pagina.

Solo la liquidità è cambiata (versamento, prelievo): nella pagina si scrive il nuovo importo e si incolla il testo generato in `config/liquidita.json` (`{"liquidita_eur": 5000, "data": "2026-12-13"}`). Vale finché un estratto più recente non la sostituisce; gli obiettivi del consulente sono pesi sul capitale, quindi crescono con la liquidità.

La pagina ha quattro schede: «Portafoglio» (per ogni strumento nome, ISIN, grafico e andamento in euro a 1 giorno, 1 settimana, 1, 3, 6 e 12 mesi, importo e peso attuali, decisione, importo e peso obiettivo; «Cosa incide sul tuo portafoglio» con l'effetto di ogni posizione per periodo e dal carico; schema dei report del consiglio AI; poi piano, aggiornamento, motore contro il passivo), «Mercati» (scanner e tutti gli strumenti), «Confronto», «Verifica e metodo».

Prezzi medi e date di acquisto si ricavano in automatico dall'esportazione delle operazioni di Trade Republic (CSV) caricata in `estratti/`: `fa_movimenti.py` ricostruisce quantità e costo medio ponderato in euro (commissioni incluse; vendite, frazionamenti, quote gratuite, trasferimenti), li usa solo dove la quantità coincide con l'ultimo estratto PDF, scrive `config/carico.json` (solo dati per ISIN) e cancella il CSV. In alternativa, o per correggere, il prezzo medio si inserisce a mano. Nella scheda «Portafoglio» → «Prezzi medi di carico» si scrivono i prezzi medi in euro mostrati da Trade Republic, si copia il testo generato e lo si incolla in `config/prezzi_medi.json` del repository privato (`{"ISIN": prezzo}`): il ciclo li usa per risultato e imposte del piano, anche dopo le importazioni successive.

**Conferma di base e satelliti.** La base azionaria del modello resta la stessa finché il suo giudizio non è negativo. Un satellite già nel modello dell'ultimo ciclo (`storico/ultimo_ciclo.json`) resta finché supera le soglie di permanenza e non viene scalzato da uno sfidante pari o appena migliore: è la stessa regola con cui lo stress test sceglie i satelliti (`fa_backtest.weights_at`). `margine_conferma` nel profilo (punti di merito, assente = conferma piena) permette allo sfidante di entrare oltre quel margine; i suoi valori non sono collaudati sui rendimenti.

**Una sola decisione per strumento.** Per ciò che è posseduto o nel modello vale solo il campo `decisione` del consulente (Compra, Aumenta, Tieni, Riduci, Vendi tutto, con la fase del piano): lo usano tabella, dettaglio, novità, allerte, «Mercati» e «Confronto». Il giudizio di `fa_decision.py` guarda lo strumento da solo: resta nel registro e nella verifica, e nella pagina compare come voto (forte, neutra, debole) senza verbi operativi.

Ogni ciclo salva in `storico/ultimo_ciclo.json` modello, decisioni, giudizi rilevanti e ordini: la scheda «Oggi» mostra le novità rispetto al ciclo del giorno precedente, una riga per strumento. Un giudizio che cambia senza cambiare la decisione non è una novità. Il piano confronta anche, sugli ultimi anni, passaggio al modello subito, in fasi o nessun cambiamento.

## Obiettivo del motore e come è misurato

Il traguardo è battere il **passivo** (stessa allocazione del profilo, tutto l'azionario in un ETF mondiale) dopo commissioni e imposte: più rendimento senza più ribasso, oppure lo stesso rendimento con un ribasso chiaramente minore, vincendo almeno la maggioranza dei periodi di 3 anni. La taratura penalizza le regole con ribasso peggiore del passivo o che vincono meno del 60% dei periodi di 3 anni; se nessuna regola attiva lo batte in modo convincente, il consulente propone il portafoglio passivo. Alle azioni singole lo stress test toglie il 3% l'anno (le azioni di oggi sono le sopravvissute).

Regole provate e scartate dai dati 2011-2026: uscita dall'azionario con prezzo sotto la media a 200 sedute, rendimento a 12 mesi negativo, ribasso oltre il 10% o volatilità alta (costano 1,5-3,5 punti l'anno per 1-3 punti di ribasso: il ribasso massimo viene dal crollo di febbraio-marzo 2020, più rapido di qualunque controllo mensile); satellite solo se batte la base a 12 mesi (nessun miglioramento). Restano nella griglia `relativo` e `difesa` (punti di azioni in meno rispetto al passivo), così la taratura mensile può adottarle se i dati cambiano.

### Impostazione attiva scelta (dicembre 2026)
**Revisione dei satelliti.** Satelliti e pesi si scelgono una volta ogni `ribilancia` sedute (252 = un anno) e restano fermi
fino alla revisione successiva (`storico/ultimo_ciclo.json` → `revisione`); prima esce solo chi ha un giudizio negativo.
Collaudo 2011-2026 con allocazione 70/20/5/5, 12 mesi di partenza diversi, imposte (anche finali), 0,1% di scarto e 1 € per
ordine su 14.000 €; differenza annua dal passivo ribilanciato una volta l'anno, satelliti 20% dell'azionario, 4 posti:

| Revisione | Solo ETF | Solo ETF fino al 2018 | Solo ETF dal 2019 | Con azioni singole |
|---|---|---|---|---|
| 3 mesi | -0,33 | -0,51 | +0,08 | +1,35 |
| 6 mesi | +0,28 | -0,29 | +0,52 | +1,31 |
| 12 mesi | +0,34 | -0,29 | +0,53 | +1,63 |
| 18 mesi | +0,53 | -0,12 | +0,35 | +1,89 |

La revisione a 12 mesi rende più di quella a 3 mesi in ogni colonna, soprattutto per le imposte rinviate. Il vantaggio dei
satelliti sul passivo **non** è invece dimostrato: con soli ETF è negativo fino al 2018, il ribasso massimo è circa 2 punti
peggiore, e la colonna con le azioni singole è gonfiata dalle società sopravvissute.

**Pagina.** Cinque voci con sottoschede: *Oggi* (cosa fare, piano, dati), *Portafoglio* (posizioni, andamento, rischio, tasse),
*Mercati*, *Strategia* (regole, rendimento, checkpoint, esiti, metodo), *Studio* (consiglio AI, sbobinatore). Le schede sono
elencate in `MENU` dentro `fa_dashboard.html`; i vecchi indirizzi (`#portafoglio`, `#verifica`…) restano validi.

**Perché questo e non un altro.** Ogni strumento del modello ha un campo `perche` (`fa_advisor.py`): ruolo e motivo per cui
l'alternativa più vicina non è al suo posto. Si legge in *Oggi*, in *Posizioni* e sotto il grafico di *Confronto*.

**Scelta automatica.** Con `"scelta_automatica": true` nel profilo, ogni mese `fa_scelta.py` confronta 21 impostazioni (quota e
numero dei satelliti, frequenza di revisione, passivo) a parità di allocazione, al netto di imposte, scarto e commissioni, nelle
quattro prove e con 12 mesi di partenza. Cambia solo se la stessa impostazione batte quella in uso di almeno 0,20 punti per 3
mesi di fila. Risultato in `taratura/scelta.json`. È una stima sul passato: nessuna impostazione supera la porta statistica.

**Mix del profilo.** Il confronto usa i pesi in vigore in ogni periodo (`storico/allocazioni.jsonl`), non quelli di oggi.

`fa_studio_attivo.json` confronta 32 impostazioni (quota satelliti 10-40%, fino a 5 o 8 satelliti, ribilanciamento mensile o trimestrale, filtro sulla base) sull'intero periodo e dal 2019, con e senza azioni singole. Scelta: satelliti 20% dell'azionario, fino a 8, ribilanciamento trimestrale, importo minimo 500 € (impostati nel profilo). Batte il passivo in tutte e quattro le prove; il ribilanciamento mensile rende meno in ogni impostazione per tasse e commissioni. Le motivazioni sono nella pagina, sezione «Il motore contro il passivo».

### Scheda fiscale
`fa_fisco.py` classifica ogni strumento per natura fiscale (azioni, ETC/ETN e titoli di Stato = redditi diversi,
compensabili; ETF e fondi = redditi di capitale, non compensabili; 26% o 12,5%) e calcola plus/minusvalenze latenti,
zainetto con scadenze, capacità di compensazione, imposte se si vendesse tutto, bollo stimato e realizzato per anno e
regime. Il piano del consulente usa la stessa classificazione e lo stesso zainetto.

**Zainetto.** Se `config/minusvalenze.json` non c'è, lo zainetto si ricostruisce dalle vendite del CSV delle operazioni
come lo tiene il broker in regime amministrato (Trade Republic Italia dal 15/04/2025): minusvalenze per anno di
origine, consumate dalla più vecchia dalle plusvalenze compensabili, scadenza al 31/12 del quarto anno; plusvalenze di
ETF fuori; titoli di Stato al 48,08%. Il ciclo confronta l'imposta attesa con quella trattenuta dal broker (più i
ricalcoli «Tax Recalculation») e lo dice nella scheda: se non coincidono, fa fede il rendiconto del broker scritto in
`config/minusvalenze.json`. Le vendite in regime dichiarativo (prima della migrazione) sono indicate a parte: vanno nel
quadro RT. Il costo fiscale è quello storico (commissioni e Tobin incluse): la migrazione al regime amministrato non lo
cambia; per le obbligazioni si usa il prezzo secco (il rateo di interessi non è costo).
Ipotesi fiscali da collaudare: H7 e H8 in `studi/approfondimento_the_bull.md`.

### Andamento e risultato reale
`fa_andamento.py` ricostruisce dal CSV il **conto intero** giorno per giorno (titoli e liquidità, versamenti e
prelievi a parte): il rendimento «time-weighted» del conto è al netto di commissioni, Tobin, imposte e bollo ed è
quello che la pagina confronta con il passivo del profilo. Le serie dei prezzi sono rettificate: il valore di ogni
titolo si ancora ai prezzi delle sue operazioni (rapporto interpolato tra un'operazione e l'altra, frazionamenti
compresi), e i titoli senza serie storica si valutano con le sole operazioni, così entrano anche le posizioni chiuse in
perdita. Il grafico parte dal primo giorno con almeno 1.000 € nel conto. Accanto: guadagno dall'inizio sul denaro
versato, rendimento annuo ponderato per i versamenti e costi pagati. Il fascicolo del consiglio riceve lo stesso
riepilogo in `risultato_reale`.

### Checkpoint
`fa_checkpoint.py` alimenta la scheda «Strategia → Checkpoint»: data della prossima revisione, tre domande (obiettivo, quando servono i
soldi, perdita sopportabile), checkpoint già fatti e simulazione di una quota di azioni diversa. Si configura in
`config/checkpoint.json` nello stato (`prossimo`, `frequenza_mesi`, `simula_azioni`, `simula_profilo`, `simula_nota`, `storico`); senza file la scheda non
compare. La simulazione rifà il piano con le stesse regole cambiando solo la quota: non modifica profilo né modello.
`fa_storia_lunga.json` contiene i risultati dello studio dal 1993, che non si ricalcola a ogni ciclo.

Per applicare una quota diversa da quella dell'obiettivo si scrive `allocazione_obiettivo` in `config/profilo.json`: la
seguono consulente, confronto con il passivo, taratura e verifica (per il livello di rischio del profilo). La banda di
tolleranza può però lasciare ferma la base azionaria: `riallinea_base_fino_al` (data) la sospende per la sola base fino a quel giorno.

### Educazione finanziaria
`fa_educazione.py` legge una volta a settimana i feed di `studi/fonti_educazione.json` (tutti gli episodi di The Bull
e di Educati e Finanziati, gli ultimi e quelli sui temi del motore per gli altri) e scrive
`consiglio/educazione/catalogo.json` nello stato. Gli appunti (`consiglio/educazione/appunti.json`: lezione, fonte,
stato per FinAgent, evidenza) li scrivono e correggono i partecipanti del consiglio. `FA_EDUCAZIONE=0` salta il catalogo.
Gli episodi analizzati stanno in `consiglio/educazione/sbobinati.json`: una voce per episodio con riassunto, mappa
concettuale e punti accettati, da collaudare e rifiutati; `base` dice se è stato letto il testo intero (`trascrizione`)
o solo la descrizione. La pagina li mostra in «Studio → Sbobinatore»; le voci incomplete vengono scartate e contate.

### Consiglio delle AI (una sessione al mese)
Il motore non usa AI. Il primo ciclo di ogni mese apre nel repository privato una sessione `consiglio/AAAA-MM-GG/`
(`fa_consiglio.py`): `fascicolo.json` con i dati raccolti ed elaborati (senza grafici), `fascicolo.md`, `STATO.json`.
Claude (attività programmata di Claude Code) e ChatGPT (automazione di Codex con GitHub) seguono
`consiglio/ISTRUZIONI.md` dello stato: tre round, uno a settimana il venerdì prima della chiusura dei mercati (analisi
indipendente, rielaborazione, confronto), poi il quarto venerdì (ultima settimana del mese) Claude Code, nel ruolo di
implementatore, scrive `sintesi.md`, collauda le proposte condivise con `fa_verifica.py` e apre pull request che il
titolare approva o respinge.
Nessuna API a pagamento: si usano gli abbonamenti. `FA_CONSIGLIO=apri` forza una sessione, `FA_CONSIGLIO=0` la disattiva.
Il workflow `consiglio-pagina.yml` controlla ogni mezz'ora i file del consiglio e, se sono cambiati (nuovo contributo,
round avanzato, sintesi), ripubblica la pagina sostituendo solo il tab «Consiglio AI» (`python3 fa_consiglio.py --state
state --site site --url <pagina>`), senza rifare il ciclo. Nel tab: sala del consiglio con avanzamento dei round,
conversazione round per round, appunti con tutte le proposte e posizioni dei partecipanti, verbale finale.
Registro delle proposte (vista «Registro»): per ogni proposta di ogni sessione l'esito dal passo finale
(`esiti.json`: condivisa, collaudata, supera/non supera, pull request, adottata) e per partecipante il percorso
proposte → condivise → collaudate → superano le quattro prove → adottate. Tetto: 3 proposte a testa per round.
