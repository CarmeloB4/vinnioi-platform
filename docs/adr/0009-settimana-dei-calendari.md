# ADR 0009 — Settimana dei calendari: proposta dal parser, confermata da una persona

Data: 1 dicembre 2026. Stato: proposta, in revisione con la PR dedicata.

## Contesto

Il collaudo su campioni reali ha mostrato che la pagina dei turni AICA non pubblica mese
né anno: le colonne riportano solo giorno della settimana e numero ("Dom 29", "Lun 30",
"Mar 1"). Nessuna data completa è leggibile dalla fonte, e senza data una turnazione non
è pubblicabile. La regola di progetto vieta di completare un calendario con mese o anno
del download: un'etichetta "Mar 1" non diventa il primo del mese corrente.

## Decisione

1. **Il parser propone, non decide.** Da una sequenza di almeno cinque etichette cerca
   le settimane in cui ogni etichetta coincide per giorno della settimana e numero in
   giorni consecutivi, entro 21 giorni dalla consultazione. Se la settimana è una sola
   la registra come `proposed_date`; `date` resta vuota e la cella resta in revisione
   con `calendar_week_requires_confirmation`.
2. **Nessuna proposta nei casi dubbi**: sequenza corta, etichette senza giorno della
   settimana, giorni non consecutivi, colonne duplicate, più settimane candidate (accade
   tra febbraio non bisestile e marzo), pagina lontana nel tempo, fogli in conflitto.
3. **Una persona conferma la settimana**, con una decisione append-only che indica
   firma, inizio e fine: può confermare o rifiutare la proposta, non sostituirla. È
   l'ancoraggio editoriale richiesto dalle regole. Solo allora `proposed_date` diventa
   `date`, con `date_basis = confirmed_week`.
4. **Una conferma per settimana.** La firma dipende da etichette e date proposte, non
   dall'hash della pagina, che cambia più volte al giorno. Le versioni successive nella
   stessa settimana non chiedono una nuova conferma; la settimana dopo sì.
5. **Identità dello slot stabile.** Con una data dichiarata o proposta, la cella ha lo
   stesso identificativo tra una versione e l'altra della pagina: lo storico registra
   che un orario è diventato "Turno in corso", non una cella nuova.

## Aggiornamento

L'ADR 0010 aggiunge una conferma da regola, attiva solo con l'interruttore automatico
del canale e solo quando il giorno di consultazione cade nella settimana proposta.

## Conseguenze e limiti

- La data pubblicata è derivata e confermata, non dichiarata dalla fonte: la metodologia
  lo dice esplicitamente. Le osservazioni storiche conservano il dato originale, senza data.
- Il contratto pubblico (schema 3) non cambia: espone `date`, non la sua origine.
- Serve una conferma umana ogni settimana, altrimenti le turnazioni non sono pubblicabili.
- Una pagina non aggiornata potrebbe coincidere per caso con una settimana vicina: è il
  motivo per cui la conferma umana resta obbligatoria e non è automatizzabile.
- Sul campione reale la conferma renderebbe valide 3.655 celle su 3.791; le altre restano
  in revisione per rete sovracomunale, zona mancante o colonna duplicata dalla fonte.
