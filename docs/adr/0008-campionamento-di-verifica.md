# ADR 0008 — Campionamento di verifica

Data: 30 novembre 2026. Stato: proposta, in revisione con la PR dedicata.

## Contesto

I parser sono provati solo su fixture sintetiche. Per verificarli servono documenti
reali, ma il registro vieta ogni richiesta alle fonti finché acquisizione,
conservazione ed elaborazione non sono qualificate, e quella qualifica dipende da
risposte degli enti che possono richiedere tempo. Scaricare i documenti a mano a ogni
verifica non è sostenibile.

## Decisione

Un uso distinto e più stretto, `sampling`, con un comando dedicato:

- `vinnioi-sample collect` scarica al massimo cinque documenti per canale in una
  directory nuova, privata (0700) e fuori da ogni repository git.
- `vinnioi-sample report` esegue i parser e produce conteggi, codici di errore e
  struttura dei documenti (tabelle, colonne, classi CSS), mai testi, titoli o indirizzi.
- Il permesso è per canale: `sampling_approved`, `sampling_approved_by` e
  `sampling_approved_on` nel registro. Scade dopo 30 giorni. Lo decide il titolare.
- Restano allowlist, robots.txt, intervallo tra le richieste e limiti di dimensione
  dei connettori esistenti. Nessuna paginazione, nessun archivio storico.

## Cosa non è

Non è acquisizione. `sampling_approved` non soddisfa `require_permissions` per nessun
uso: i campioni non entrano in DuckDB, negli export, nell'archivio o in una release, e
non possono diventare un candidato di pubblicazione. Non sostituisce la qualifica delle
condizioni di riuso, che resta necessaria per la pipeline e per pubblicare.

## Limiti

- Il titolare si assume la scelta di consultare le pagine pubbliche a scopo di
  collaudo: questo documento non è una valutazione legale.
- I campioni vanno cancellati quando il collaudo è concluso.
- Per SIAS, OpenCoesione e albi pretori non esiste un connettore: nessun campionamento.
