# ADR 0006 — Fonti di contesto e indicatori (Phase 6)

Data: 30 novembre 2026. Stato: proposta, in revisione con la PR Phase 6.

## Contesto

Il resoconto di progetto indica quattro evolutive del patrimonio informativo (invasi,
clima, investimenti pubblici, ordinanze comunali) e un insieme di indicatori statistici.
La Phase 5 ha introdotto un publication gateway legato allo schema 3 del dataset
operativo, ancora in revisione nella PR #5.

## Decisioni

1. **Dataset separato.** I dati di contesto non entrano nello schema 3. Hanno un
   contratto proprio (`vinnioi-context`, versione 1), un candidato, una revisione e un
   manifest HMAC distinti (`dataset_kind = "context"`). Il gateway operativo non cambia.
   Motivo: fonti con condizioni di riuso diverse non devono bloccarsi a vicenda, e una
   firma non deve poter autorizzare un dataset di altro tipo.
2. **Tabelle additive.** `context_records`, `context_observations`, `context_runs` e
   `population` vivono nello stesso DuckDB con `context_schema_version = 1`. Lo
   `schema_version` resta 3: backup, restore e migrazioni esistenti non cambiano.
   I run di contesto non entrano in `ingestion_runs`, quindi un prospetto da rivedere
   non altera lo stato di aggiornamento degli eventi di servizio.
3. **Un connettore, tre registri locali.** Solo il comunicato mensile sugli invasi ha un
   connettore remoto, con allowlist per percorso e gli stessi gate di permesso. Progetti
   OpenCoesione, clima e ordinanze entrano da file o registri locali: per il CSV dei
   progetti il tracciato va riverificato, per SIAS e albi pretori non esiste un formato
   qualificato. Un registro curato da una persona è preferibile a un parser fragile su
   43 albi diversi.
4. **Un canale per Comune.** Le ordinanze usano il canale `ordinances_<ISTAT>`, con
   host dichiarato nel registro e riportato nel manifest firmato. Qualificare un albo
   non abilita gli altri.
5. **Indicatori come derivati.** Gli indicatori sugli interventi ereditano i permessi
   dei canali operativi da cui derivano (`indicator_channels`). Il candidato si può
   generare senza indicatori (`--without-indicators`) per pubblicare prima le fonti con
   condizioni già chiare.
6. **Nessun valore stimato.** Tassi per abitante senza popolazione, tempi di ripristino
   senza entrambe le date e riempimenti senza capacità restano nulli. Gli indirizzi non
   entrano negli indicatori: delle località ricorrenti si pubblica il numero.

## Conseguenze e limiti

- Il parser dei prospetti (`adb_prospetto_v1`) è scritto sulla struttura letta in un
  prospetto del 2026 e provato solo su PDF sintetici: la prima acquisizione autorizzata
  va confrontata a mano con il documento.
- I record di contesto in `needs_review` restano nello storico ma non hanno ancora un
  flusso di decisione come quello degli interventi: escono dalla revisione solo con una
  nuova osservazione valida o con una regola del parser documentata.
- Il dataset di contesto non è ancora integrato nell'archivio remoto e nei workflow di
  pubblicazione della Phase 5 (staging del rilascio, deploy). Il portale lo legge da
  `VINNIOI_CONTEXT_PATH` e `VINNIOI_CONTEXT_AUTHORIZATION_PATH`; senza, resta vuoto.
- OpenCUP e ATI AG9 restano censite, senza parser.

Decisione reversibile: rimuovere le tabelle di contesto non tocca lo storico operativo.
