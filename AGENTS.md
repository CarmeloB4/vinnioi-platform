# Istruzioni per gli agenti

Scrivere documentazione e messaggi del prodotto in italiano. Il progetto è civico,
indipendente e apartitico. Mantenere la licenza MIT esistente.

## Priorità

1. Provenienza, qualità, verificabilità dei dati.
2. Acquisizione rispettosa delle fonti e tracciamento delle incertezze.
3. Interfaccia accessibile, leggera e senza dati inventati.

## Regole sui dati

- Non inventare eventi o timestamp di pubblicazione. Usare null se sconosciuti.
- Distinguere guasti, attività programmate, turnazioni e ripristini dichiarati.
- Un termine previsto non conferma un ripristino. Un PDF aggiornato non è un nuovo guasto.
- Non dedurre stato del servizio da assenza di avvisi o da lavori eseguiti.
- Non salvare documenti di terzi, dati personali o testo integrale nel repository.
- La raggiungibilità e robots.txt non costituiscono una licenza di riuso.
- Non attivare schedule o pubblicazione senza verifica documentata delle fonti.
- Non aggiungere servizi a pagamento. Decisioni reversibili in docs/adr/.

## Verifica

Python 3.12 e uv; dipendenze bloccate in uv.lock. Dopo modifiche Python eseguire
`uv run ruff check .`, `uv run ruff format --check .` e `uv run pytest`.
Dopo modifiche web eseguire `npm run check`, `npm run test:web`, `npm run build`
e `npm run test:e2e` (Chromium Playwright installato).
I test devono restare offline, usare fixture sintetiche e coprire errori di formato,
provenienza, regole di classificazione e blocchi di acquisizione.

## Phase 2: storico e parser

- La chiave interna combina ente, codice ISTAT e codice dell'intervento della fonte.
- Non confondere `source_id` (ente) con `source_intervention_id` (codice AICA).
- Interventi: proiezione corrente dei record strutturalmente validati. Osservazioni:
  storico immutabile di quanto visto in un documento a una determinata acquisizione.
- `COMPLETATO` riguarda il lavoro, non la disponibilità dell'acqua. Solo lo stato
  esplicito `FORNITURA RIPRISTINATA` è riconosciuto come conferma; non assegnare
  `resolved_at` al momento del download se la data della fonte non è disponibile.
- Non riconciliare assenze su documenti incompleti, layout sconosciuti o con quarantena.
- Righe con identificativi duplicati, stati nuovi, comuni incerti
  o provenienza incoerente devono rimanere in revisione.
- I 43 comuni ISTAT rappresentano la copertura amministrativa. La presenza di un PDF
  non certifica la copertura del gestore; `operator_coverage` resta unknown.
- Non mescolare database sintetici e reali. Non sovrascrivere o cancellare uno storico.
- Dopo modifiche allo storico eseguire anche la demo sintetica in una directory nuova.
- Gli export locali non sono una pubblicazione. L'artefatto CI ordinario contiene solo
  il report sintetico. Qualsiasi storage di dati reali richiede condizioni verificate.

## Phase 3: eventi, calendari e continuità

- Il segnaposto civico finale 99999 segue la regola verificata AICA-99999-v1:
  address_original invariato, address senza quel suffisso, house_number=null e
  qualità distinta dalla validità dell'intervento. Non promuovere vecchie quarantene
  senza decisione esplicita, hash, fonte, motivazione e regola.
- Titolo e testo operativo dell'articolo sono separati da menu, contatti e footer.
  Negazioni e previsioni non confermano un ripristino. La potabilità è una categoria
  di dichiarazione della fonte, non un giudizio sanitario del progetto.
- Il nome di una condotta non attribuisce automaticamente impatto ai comuni omonimi.
  Distinguere area di servizio esplicita e sola menzione; il livello rete richiede evidenza.
- Date relative richiedono un ancoraggio editoriale; non completare un calendario
  usando mese o anno del download. Una cella programmata non prova erogazione.
  Per i turni senza mese e anno vale docs/adr/0009-settimana-dei-calendari.md: il parser
  propone la settimana, una persona la conferma. Non trasformare proposed_date in date
  senza quella decisione e non allargare finestra o criteri per ottenere una proposta.
- Eventi di fonti diverse restano distinti. Le correlazioni hanno motivazioni,
  versioni documentali e stato candidate: mai fusione o propagazione automatica.
- Schema 3 migra da 2 senza cancellare storico e quarantena. Fare backup prima di
  usare la migrazione su dati reali. Le decisioni di revisione sono append-only nell'API.
- Non riattivare update-data.yml finché storage durevole e licenze non sono verificati
  e integrati. Gli artefatti temporanei non possono essere l'unico storico.
- Contratti frontend: publication_approved=false e fixture soltanto sintetiche.
  Non copiare database, evidenze o indirizzi tecnici nelle directory pubbliche.
- Dopo modifiche Phase 3 eseguire anche scripts/demo_integration.py in directory nuova;
  comprende backup e restore locali verificati.

## Phase 4: portale pubblico

- Produzione è la modalità predefinita; senza input autorizzati mostra uno stato vuoto.
- Demo soltanto esplicita, con banner globale e noindex; mai su main o destinazione production.
- Non promuovere la fixture modificando flag. I dati reali richiedono revisione, permessi
  per fonte e manifest separato legato all'hash dei byte; vedere docs/phase4-web.md.
- Non copiare input operativi, manifest, database o indirizzi nelle directory pubbliche.
- Le geometrie comunali derivano da ISTAT CC BY 4.0, con provenienza e hash versionati.
  Non inventare coordinate degli eventi né dedurre copertura o stato del servizio dalla mappa.
- Mantenere i 43 percorsi comunali anche quando non esistono osservazioni pubblicabili.
- Il logo ufficiale è in apps/web/public/brand con la sua provenienza: non ridisegnarlo
  e non derivarne icone senza un asset approvato dal titolare. Nessuna pubblicazione o modifica DNS
  è autorizzata dalla sola preparazione della configurazione Cloudflare Pages.
- Screenshot e test browser usano fixture sintetiche oppure produzione vuota, mai dati reali.

## Phase 5: produzione, storage e publication gateway

- Leggere docs/production-runbook.md e docs/phase5-audit.md prima di operazioni reali.
- Nessuna risorsa R2/Pages, credenziale, DNS o servizio a pagamento è attivato. Non
  trasformare il passaggio dei test Moto in una dichiarazione di operatività remota.
- Tutti i writer, restore e manutentori dell'archivio usano Archive.transaction e CAS;
  mai scavalcare control.json con il vecchio adapter backup locale o modifiche manuali.
- Lock senza scadenza automatica: sbloccare solo dopo arresto verificato dei writer,
  con ETag/token attesi. Nessuna cancellazione lifecycle generica sui prefissi gestiti.
- Bucket privato e release separati. Nessun database, candidato, review o report privato
  negli artifact pubblici di Actions. Il deploy ha soltanto lettura del bucket release.
- Per pubblicare servono origine reale verificata, fonte qualificata per tutti gli usi,
  revisione legata al candidato/snapshot/registro e HMAC. La chiave non va nel client.
- Non approvare automaticamente eventi needs_review, turnazioni senza data o quarantene
  precedenti. Il controllo PII non sostituisce la revisione umana dei campi liberi.
- Cron e gate operativi restano disabilitati fino a PR dedicata con evidenze e prove.

## Esercizio automatico

- Leggere docs/adr/0010-esercizio-automatico.md. La modalità automatica è una scelta del
  titolare, per canale: automatic_publication_approved resta false finché non lo decide lui.
- Automatico significa escludere, non approvare: i record in revisione non entrano nel
  candidato e il loro numero resta pubblico. Non promuoverli per aumentare la copertura.
- Il manifest dichiara sempre la modalità reale. Mai privacy_reviewed o facts_reviewed a
  true senza una persona, mai review_mode human su un candidato parziale.
- Non allargare la regola di conferma della settimana oltre "consultazione dentro la
  settimana proposta" e non rendere tollerati gli errori fatali senza una nuova decisione.
- La revisione umana resta disponibile e invariata: non rimuoverla.
- Eseguire test S3 offline, guasti/retry/CAS, integrità/retention e gateway oltre alle
  regressioni esistenti. Playwright verifica Chromium, Firefox e WebKit e CSP simulata.

## Motore PDF

- Leggere docs/adr/0007-motore-pdf-permissivo.md. Il motore è pdfplumber (MIT): non
  reintrodurre PyMuPDF o altre dipendenze AGPL. L'accesso al motore passa solo da pdf.py.
- Le fixture PDF si generano con minipdf.py; nessun PDF di terzi nel repository.
- pdf_parser_verified resta false finché l'estrazione non è confrontata a mano con
  campioni reali autorizzati. Non portarlo a true sulla base dei soli test sintetici.

## Campionamento di verifica

- Leggere docs/adr/0008-campionamento-di-verifica.md. vinnioi-sample scarica pochi
  documenti in una directory privata fuori dal repository, solo per collaudare i parser.
- sampling_approved è deciso dal titolare, scade e non abilita nessun altro uso: non
  usarlo come scorciatoia per acquisire, conservare o pubblicare.
- Rapporti e confronti riportano conteggi, errori e struttura, mai testi o indirizzi.
  Non copiare i campioni nel repository, negli artefatti o nelle conversazioni.

## Phase 6: fonti di contesto e indicatori

- Leggere docs/adr/0006-fonti-di-contesto-e-indicatori.md prima di toccare il contesto.
- Invasi, clima, investimenti e ordinanze sono contesto dichiarato: non descrivono lo
  stato del servizio e non vanno correlati causalmente ai disservizi.
- Il dataset di contesto è separato dallo schema 3: non aggiungere campi di contesto al
  dataset operativo e non riusare una firma tra i due. Lo schema del database resta 3.
- I volumi degli invasi sono quelli dichiarati, al lordo: non calcolare volumi utili.
  Un prospetto con totali, sequenza o titolo incoerenti resta interamente in revisione.
- Un progetto finanziato non è un lavoro eseguito. Stato, costo e pagamenti restano con
  la dicitura della fonte; non ripartire il costo tra i comuni di un progetto.
- Le ordinanze sono trascritte da una persona, con canale ordinances_<ISTAT> e host
  dichiarato nel registro. Nessun giudizio di potabilità; "nessuna revoca nota" non
  significa "in vigore".
- Indicatori: un valore non calcolabile resta null, mai zero. Nessun indirizzo, solo
  conteggi. Gli indicatori ereditano i permessi dei canali operativi da cui derivano.
- Run, revisioni e release di contesto passano da Archive.transaction e da vinnioi-ops
  (run-context, review-context, prepare/publish-context). Puntatore e prefissi propri:
  mai riusare release.json o un manifest operativo. Le decisioni sono append-only e
  legate all'hash del contenuto; non approvare editori non qualificati o prospetti incoerenti.
- Nessun connettore per SIAS, OpenCoesione o albi pretori senza formato e condizioni
  qualificati. Dopo modifiche eseguire scripts/demo_context.py in una directory nuova;
  con --fixture rigenera apps/web/fixtures/context.synthetic.json.
