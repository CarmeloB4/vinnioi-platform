# ADR 0010 — Esercizio automatico

Data: 1 dicembre 2026. Stato: proposta, in revisione con la PR dedicata.
Decisione del titolare: il ciclo deve poter funzionare senza interventi manuali.

## Contesto

La Phase 5 richiedeva una persona in tre punti: approvazione di ogni pubblicazione,
smaltimento della coda di revisione, conferma settimanale dei turni (ADR 0009). Il
collaudo su campioni reali ha mostrato che con questo modello la pubblicazione sarebbe
bloccata: il gateway rifiuta il candidato se anche un solo record è in revisione, e
nelle fonti reali ce ne sono sempre (rete sovracomunale, righe senza zona, avvisi senza
comune esplicito). Inoltre un solo documento illeggibile fermava l'intero run.

## Decisione

Una modalità automatica affianca quella con revisione umana, che resta invariata.

1. **Interruttore per fonte.** `automatic_publication_approved` nel registro, spento di
   default, deciso dal titolare canale per canale. Non sostituisce i permessi di riuso:
   si aggiunge a essi.
2. **Si pubblicano solo i record validati.** I record in revisione non sono approvati:
   sono esclusi dal candidato, e il loro numero è pubblicato in
   `last_update.review_records`. Il portale lo dichiara.
3. **Pubblicazione senza lettura umana.** Con l'interruttore acceso su ogni canale
   presente, il gateway firma un candidato che supera i controlli deterministici:
   permessi, sola presenza di record validati, provenienza in allowlist, schemi di dati
   personali, integrità dello snapshot. Il manifest lo dice: `review_mode = automatic`,
   `approved_by = automatic-policy-v1`, `privacy_reviewed` e `facts_reviewed` a false.
   Un manifest non può dichiarare una revisione umana che non c'è stata, né il
   contrario: gateway e portale lo verificano entrambi.
4. **Settimana dei turni.** Con l'interruttore del canale acceso, la settimana proposta
   è confermata da regola quando il giorno di consultazione cade al suo interno, lo
   stesso criterio con cui la pagina della fonte evidenzia "oggi". Negli altri casi
   resta in attesa di una persona.
5. **Run tolleranti.** Un PDF, un articolo o un foglio comunale illeggibile non ferma
   gli altri: resta registrato come errore e i suoi record vanno in revisione. Il run
   fallisce, lasciando l'head invariato, se nessun documento è leggibile, se la pagina
   dei turni non è riconosciuta o se le settimane sono in conflitto.
6. **Ciclo.** `automatic-cycle.yml` concatena acquisizione dei quattro canali,
   pubblicazione operativa, pubblicazione del contesto e deploy. Il cron è commentato.
   "Niente da pubblicare" è un esito, non un errore.

## Rischi accettati

- **Titoli e testi dei comunicati escono senza che una persona li abbia letti.** Il
  controllo sui dati personali riconosce email, codici fiscali e numeri di telefono, non
  nomi propri o informazioni sensibili scritte in chiaro.
- **Una classificazione sbagliata può essere pubblicata.** I parser sono stati corretti
  su un campione di dieci documenti: altre formule emergeranno.
- **La settimana dei turni può essere sbagliata** se la fonte lascia online un foglio
  vecchio le cui etichette coincidono con la settimana corrente. Richiede una pagina non
  aggiornata da almeno un mese e una coincidenza di calendario.
- **Un avviso importante può restare escluso** in attesa di verifica: il portale dichiara
  quanti record sono esclusi, non quali.

## Cosa resta umano

Permessi di riuso delle fonti, interruttori automatici, attivazione del cron, storage e
credenziali. La coda di revisione non blocca più nulla ma va comunque smaltita: per
comunicati e turnazioni non esiste ancora un comando di decisione sul singolo record.

Decisione reversibile: con gli interruttori a false il sistema torna alla sola
revisione umana.
