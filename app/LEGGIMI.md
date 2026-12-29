# App Android di FinAgent

Un'app vera da installare sul telefono (APK), costruita con [Capacitor](https://capacitorjs.com/) dal lavoro
`.github/workflows/app.yml`. L'app apre la pagina pubblicata su GitHub Pages: ogni miglioramento della pagina
arriva subito nell'app, senza reinstallarla. Si ricostruisce solo quando cambia questa cartella (funzioni
native come notifiche e condivisione dei file).

- **Scaricare l'app**: dal telefono apri l'ultima versione in *Releases* del repository e scarica `FinAgent.apk`
  (indirizzo fisso: `releases/latest/download/FinAgent.apk`). Android chiede di consentire l'installazione da
  Chrome o dal browser usato: si consente una volta.
- **Aggiornamenti**: una versione nuova si installa sopra la precedente, senza perdere i dati, perché è firmata con
  la stessa chiave. La chiave di firma è generata dal primo build e conservata nel repository privato dello stato
  (`app/firma.jks`), mai qui.
- **Sviluppo**: `npm install`, poi `npx cap add android` e `npx cap sync android` (servono Node 24, JDK 21 e
  l'Android SDK). Nelle pull request il lavoro costruisce un APK di prova senza pubblicarlo.
