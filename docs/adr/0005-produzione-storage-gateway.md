# ADR 0005 — Snapshot privati, controllo concorrente e gateway di pubblicazione

Data: 2026-11-30. Stato: accettata per implementazione; attivazione esterna non autorizzata.

## Decisione

Aggiungiamo `ObjectStorage` e adapter locale/S3 tramite boto3 SigV4. L'endpoint R2 usa
regione `auto`, HTTPS e credenziali esplicite; il codice non crea bucket, account,
ACL o policy. SDK con tre tentativi totali e timeout limitati. Gli oggetti sono
immutabili con If-None-Match; il controllo usa If-Match/ETag. Gli ETag sono token di
concorrenza, non hash di integrità. Oggetti al massimo 256 MiB, letti in memoria:
multipart/streaming più grandi sono un requisito futuro, non implicitamente supportato.

R2 non viene trattato come bucket con versioning S3: ogni snapshot ha un UUID e un
manifest applicativo. Database chiuso/checkpoint e tutti gli export sono verificati
contro le query DuckDB prima del backup; restore e SHA-256 dei byte prima del commit.
`control.json` contiene hash dei manifest, catalogo, run completati, revisione e lock.
Il lock è acquisito atomicamente via CAS, senza scadenza automatica: un crash richiede
intervento manuale. Evitiamo un lease temporizzato che consenta a un writer sospeso
di riprendere dopo aver perso l'esclusiva. Anche lettori, review, restore e retention
usano il lock. Non è un protocollo da aggirare con altre CLI sul medesimo storage.

La retention elimina solo versioni vecchie non protette e mantiene almeno due backup
più quello corrente. Prima rimuove le versioni dal catalogo e registra tombstone
riprendibili, poi elimina gli oggetti. Un'interruzione non lascia backup incompleti
elencati come validi. Le versioni incomplete senza manifest/catalogo non sono promosse
né eliminate automaticamente: vanno ispezionate. Non applicare lifecycle indipendenti
agli UUID, ai candidati o al file di controllo.

## Pipeline e autorizzazioni

Il nuovo orchestratore riusa parser, transazioni e revisioni esistenti, in una copia
temporanea dello storico ripristinato. Autorizzazioni per canale/uso prima della rete;
retry solo per trasporto e 500/502/503/504, mai 429, divieti robots o errore di formato.
Errori non sostituiscono il puntatore precedente. Record dubbi possono essere conservati
privatamente ma impediscono la pubblicazione; non sono automaticamente approvati.
Run id + fingerprint distinguono replay da input divergenti. La registrazione operativa
è separata dal successo della fonte: backup manutentivo non è acquisizione riuscita.

La pipeline non pubblica in coda automaticamente: candidate, review umana, rilascio e
deploy sono operazioni distinte. Un candidato deriva dal database reale ripristinato,
non da un JSON a cui si cambia `data_origin`. Deve superare contratto, tempi, provenienza,
stati, quarantena corrente e storica e minimizzazione. La revisione lega hash candidato,
backup e registro; le autorizzazioni devono essere datate, non scadute e documentate.

## Gateway e frontend

La release contiene esclusivamente proiezione minimizzata e autorizzazione firmata
HMAC-SHA-256; il frontend verifica firma, byte, scadenze e contratto in build. La chiave
è un segreto server/build e non usa prefissi pubblici. Il gateway aggiunge un blocco
conservativo per email, telefoni e codici fiscali nei campi liberi; non è un rilevatore
completo di dati personali. La revisione umana del testo rimane obbligatoria.

L'archivio privato e le release usano bucket distinti e token distinti per deploy in
sola lettura. Entrambi i bucket rimangono privati: Pages incorpora solo il dataset
verificato. Il deploy non ha bisogno di DuckDB, evidenze o token del bucket privato.
Un manifest HMAC autentica la provenienza dal processo autorizzato, non la verità dei
fatti né la validità legale delle autorizzazioni dichiarate. Gli hash dei backup non
proteggono da un amministratore malevolo dello storage: servono IAM e copie indipendenti.

## Confini di attivazione

Workflow manuali distinti, environment protetti, variabili di approvazione false per
default, cron soltanto commentati. Anche in futuro un workflow di pubblicazione non
abiliterà acquisizioni senza le condizioni per fonte. Il vecchio update-data resta
`if: false`. Nessun bucket, secret, dominio, policy o deploy configurato da questa PR.
L'implementazione remota è verificata con Moto, non su un account R2 reale.
