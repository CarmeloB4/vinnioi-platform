# Runbook di produzione Vinnioi

Versione Phase 5, 30 novembre 2026. Questo documento descrive operazioni **da autorizzare**:
nessun account, bucket, servizio a pagamento, secret, DNS o deploy è stato attivato.
Audit e decisione NO-GO dati reali in [phase5-audit.md](phase5-audit.md).

## 1. Prerequisiti e ruoli

Il titolare approva costi, condizioni delle fonti e operazioni sull'account. Un revisore
controlla dati/minimizzazione e condizioni per canale; un operatore esegue pipeline e
restore. Ove possibile persone diverse approvano pubblicazione e deploy. Non usare
account condivisi o chiavi personali per job permanenti. Attivare MFA e un password
manager. Le istruzioni non costituiscono una verifica legale delle licenze.

PyMuPDF (AGPL/commerciale) è stato sostituito da pdfplumber (MIT); vedere ADR 0007.
La parità è verificata solo su fixture sintetiche: `pdf_parser_verified=false` blocca i
canali PDF di produzione (`aica`, `regione_invasi`) anche con fonte approvata. Portarlo a
true solo dopo aver confrontato a mano l'estrazione con campioni reali autorizzati:
numero di righe, codici, indirizzi, stati, righe di continuazione e totali. MIT invariata.

Installazione locale:

```sh
uv sync --locked
npm ci                            # Node >=22.23.4, .node-version
uv run pytest
uv run ruff check .
uv run ruff format --check .
npm run check
npm run test:web
npm exec -w apps/web -- playwright install chromium firefox webkit
npm run test:e2e
```

La CI ordinaria esegue test offline, demo storiche e browser. Gli artefatti ordinari
contengono solo report sintetici e screenshot, mai database reali o candidati privati.

## 2. Qualificare le fonti prima della rete

Per ogni canale in `config/sources.toml` registrare separatamente:

- accessibilità pubblica osservata, URL e data (non è un'autorizzazione);
- `acquisition_approved`, `retention_approved`, `processing_approved`,
  `redistribution_approved`: booleani veri solo dopo qualificazione documentata;
- `evidence_url` HTTPS, `evidence_sha256` della prova conservata privatamente,
  `reviewed_by`, `checked_on`, `valid_until` (YYYY-MM-DD);
- `license_url` HTTPS e `attribution` per la redistribuzione.

Approvare modifiche con PR e conservare evidenze accessibili ai revisori. Le bozze per
AICA, Siciliacque, ATI AG9 e Regione sono in [richiesta-uso-fonti.md](richiesta-uso-fonti.md).
Non sono state inviate. I primi tre canali HTML e i PDF hanno permessi indipendenti;
ATI e Regione non hanno un connettore operativo implementato. Non abilitarli simulando
un canale diverso. Robots è verificato dal connettore a ogni run; divieto, redirect o
formato incerto arrestano il lavoro. Non aggirare protezioni, 429 o divieti.

### Collaudo dei parser su campioni reali

Prima di qualificare l'acquisizione si possono collaudare i parser su pochi documenti,
senza toccare archivio o storico (ADR 0008). Il titolare approva il campionamento per
canale in `config/sources.toml`, con nome e data; l'approvazione scade dopo 30 giorni.

```sh
uv run vinnioi-sample collect --output ~/vinnioi-campioni/AAAA-MM-GG \
  --channel aica --channel aica_turnations --channel aica_communications --limit 3
uv run vinnioi-sample report --input ~/vinnioi-campioni/AAAA-MM-GG
uv run --with "pymupdf>=1.26,<2" python scripts/compare_pdf_engines.py --input ~/vinnioi-campioni/AAAA-MM-GG
```

La directory deve essere nuova e fuori da ogni repository. Il rapporto e il confronto
tra motori contengono solo conteggi, codici di errore e struttura: si possono
condividere. I documenti scaricati no: restano in locale e vanno cancellati a collaudo
concluso. Portare `pdf_parser_verified` a true solo dopo aver controllato a mano, sul
documento, che righe, codici, stati e totali corrispondano.

## 3. Cloudflare R2 — operazioni manuali del titolare

Consultare [R2/S3](https://developers.cloudflare.com/r2/api/s3/api/) e
[token R2](https://developers.cloudflare.com/r2/api/tokens/). La generazione token può
richiedere l'attivazione del prodotto R2 nell'account e condizioni di pagamento:
**fermarsi e approvare budget/servizio prima di attivarlo**, anche se si prevede la franchigia.

1. Scegliere account, giurisdizione e regione/endpoint coerenti con i requisiti dei dati.
   Creare manualmente due bucket distinti: archivio privato e release pubblicabili.
   I nomi sono scelti dal titolare e configurati nelle variabili, non presunti esistenti.
2. Tenere entrambi privati: public development URL r2.dev disabilitato, nessun custom
   domain pubblico, nessun CORS pubblico. Il secondo bucket contiene soltanto release
   minimizzate, ma non deve diventare un archivio pubblico automatico.
3. Creare token Object Read & Write limitato ai bucket necessari per operazioni dati;
   token separato Object Read solo sul bucket release per il deploy. Niente Admin o
   permessi di creazione/cancellazione bucket nella pipeline. Valutare token ancora
   più separati per backup/pubblicazione/manutenzione se il provider lo consente.
4. Conservare secret access key e access key ID nel password manager e nei soli
   environment GitHub necessari; non inserirli in Git, issue, output o comandi salvati.
5. Non applicare lifecycle che cancelli `control.json`, release, candidati o UUID
   indiscriminatamente. R2 non è usato con versioning S3: versioni applicative per UUID.
6. Preparare una seconda copia indipendente e cifrata, con accessi separati. Un bucket
   singolo, o due bucket nello stesso account, non proteggono dalla compromissione
   dell'account. Verificare restore su una directory/disco diverso.
7. Solo dopo autorizzazione eseguire una prova con dati **sintetici in namespace/bucket
   di test isolati**: scrittura condizionale, conflitto 412, risposta persa, restore,
   integrità, retention e permessi negati. Non usare gli stessi prefissi dei reali.
   Il factory di produzione usa `private/real`; il test SDK usa `private/synthetic`.

L'adapter non crea risorse e non disabilita TLS. Il backend locale imposta la radice
privata a 0700 e scrive gli oggetti con permessi 0600; le directory candidate/release
sono create a 0700. Usare directory dedicate, non cartelle condivise o la home come radice. Ogni oggetto deve essere <=256 MiB;
nessun multipart. Se DuckDB o un export supera il limite, fermare il run e progettare
streaming/multipart con nuovi test, senza aumentare il limite arbitrariamente.

## 4. Variabili e secret

Variabili ambiente del processo locale (iniettare i secret tramite password manager):

| Nome | Significato |
| --- | --- |
| `VINNIOI_STORAGE` | `local` predefinito oppure `s3` |
| `VINNIOI_STORAGE_ROOT` | Directory archivio locale, default `data/archive` |
| `VINNIOI_PUBLICATION_ROOT` | Directory release locale, default `data/publishable`; tenerla separata |
| `VINNIOI_REMOTE_STORAGE_APPROVED` | Deve essere esattamente `true` per usare S3 |
| `VINNIOI_S3_ENDPOINT` | `https://<account-id>.r2.cloudflarestorage.com` o endpoint giurisdizionale corretto |
| `VINNIOI_PRIVATE_BUCKET` | Bucket privato storico/backup |
| `VINNIOI_PUBLICATION_BUCKET` | Bucket diverso per release minimizzate |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Token S3/R2 esplicito, mai URL con credenziali |
| `VINNIOI_PUBLICATION_HMAC_KEY` | Segreto casuale di almeno 32 byte, condiviso solo da gateway e build/verificatore |
| `VINNIOI_MODE` | `production` per il sito, default; demo solo esplicita e separata |
| `VINNIOI_DEPLOYMENT` | `production` anche in preview vuota, impedisce fixture demo |
| `VINNIOI_DATA_PATH`, `VINNIOI_AUTHORIZATION_PATH` | Percorsi assoluti della coppia verificata, fuori da public/fixtures |

Generare la chiave HMAC con un generatore crittografico nel password manager. Per ruotarla,
riapprovare/firmare le release con la nuova chiave, aggiornare i verificatori protetti e
costruire una nuova build verificata. Non pubblicare vecchie release con firme invalide.
Una firma autentica il processo, non sostituisce controllo dei fatti, licenze o revisione.

In GitHub, creare manualmente environment `production-data`, `production-pages`,
`preview-pages`, limitati a main e con approvazione del titolare per i due production.
Se il piano/account non consente protezioni adeguate, non abilitare il workflow.

Variabili **repository**, inizialmente assenti/false: `PRODUCTION_OPERATIONS_APPROVED`,
`SOURCES_VERIFIED`, `HISTORY_STORAGE_VERIFIED`, `PAGES_DEPLOYMENT_APPROVED`. L'espressione
`if` richiede esattamente `true`; l'impostazione va approvata dopo le prove, non serve
per bypassare il registro. Nei rispettivi environment configurare endpoint, nomi bucket,
`CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_PAGES_PROJECT` quando autorizzati.

Secret `production-data`: `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`,
`VINNIOI_PUBLICATION_HMAC_KEY`. Secret dei due environment Pages:
`R2_PUBLICATION_READ_ACCESS_KEY_ID`, `R2_PUBLICATION_READ_SECRET_ACCESS_KEY`,
`VINNIOI_PUBLICATION_HMAC_KEY`, `CLOUDFLARE_PAGES_API_TOKEN` (scope Pages Edit solo account
necessario). I token R2 sono diversi dal token API Pages. Il deploy non deve possedere
le chiavi private dello storico.

## 5. Prima esecuzione e continuità

Dopo autorizzazione fonti, storage e budget, impostare backend/secret fuori dal comando:

```sh
uv run vinnioi-ops status
uv run vinnioi-ops run --channel aica_communications --run-id primo-run-verificato --initialize
uv run vinnioi-ops status
uv run vinnioi-ops integrity
```

`--initialize` serve solo se l'archivio è esplicitamente nuovo. Senza snapshot e senza
questa scelta il run fallisce; non crea uno storico vuoto silenzioso. Per i run successivi
ometterlo. Il nome del run identifica un intento: il retry usa lo stesso run id, un
aggiornamento successivo ne usa uno nuovo. Un replay completato non contatta nuovamente
la fonte; input/configurazione divergenti col medesimo id vengono rifiutati.

Il flusso ripristina lo snapshot, acquisisce al massimo un documento operativo per run
(default prudente), verifica robots/rate limit, parse/valida, aggiorna lo storico in una
copia temporanea, genera export, chiude DuckDB, confronta DB/Parquet, salva e rilegge il
backup e verifica un restore prima di muovere il puntatore. I retry HTTP sono limitati a
trasporto e 500/502/503/504, rispettano l'intervallo del fetcher; non riprovano 429 o
errori di permesso/formato. Un errore non diventa “nessun nuovo disservizio”.

Record dubbi senza errore documentale possono essere archiviati privatamente con stato
needs_review; non raggiungono il frontend. Errori di parsing non promuovono la copia
parziale. Il job registra il fallimento separatamente e mantiene head e release precedenti.
Originali HTML/PDF rimangono in memoria: il backup archivia normalizzati/evidenze minime,
non i documenti originali. Verificare anche i permessi di conservazione degli elaborati.

## 6. Revisione e publication gateway

La CLI `review` applica il modello Phase 3 alle quarantene tecniche, con hash del payload,
evidenza e decisione append-only, poi crea un backup verificato:

```sh
uv run vinnioi-ops review --decision /percorso/privato/decisione.json --run-id revisione-univoca
uv run vinnioi-ops prepare-publication --output /percorso/privato/candidato-nuovo
```

Il primo comando non approva gli eventi narrativi needs_review o i calendari senza data:
questi restano bloccati, richiedono nuova evidenza/parser qualificato o un'estensione del
modello di revisione in una PR. Non modificare a mano il DB per farli passare. Il candidato
controlla anche quarantene irrisolte di run precedenti, non solo l'ultimo report.

`prepare-publication` richiede un archivio con origine reale, snapshot integro e record
validati. Genera candidato minimizzato e template della review, e li lega privatamente
all'UUID/hash del backup e all'hash del registro. Non caricare questi file su issue,
artefatti pubblici o directory del sito. Il revisore legge tutti i campi liberi (titoli,
zone, note e tipi intervento), elimina dati personali superflui alla fonte del candidato,
verifica comuni, stati, tempi e permessi. Il filtro PII conservativo aiuta ma non riconosce
ogni nome/indirizzo: non sostituisce la lettura umana.

Compilare il template con actor identificabile, reviewed_at ISO con timezone effettivo,
privacy_reviewed/facts_reviewed/approved true e motivazione. Lasciare invariati gli hash;
non approvare una fixture cambiandone i flag. Se snapshot o registro cambiano, preparare
e revisionare nuovamente. I campi pubblici sono una allowlist: niente corpo articoli,
indirizzi/civici tecnici, evidenze, credenziali o percorsi interni.

```sh
uv run vinnioi-ops publish --candidate-sha256 SHA256_CANDIDATO --review /percorso/privato/review.json
uv run vinnioi-ops fetch-publication --output /percorso/privato/release-nuova
```

Il gateway verifica permessi per ogni URL/canale, scadenze e revisione e firma un manifest
HMAC legato ai byte. Scrive dataset/manifest immutabili nel bucket release, li rilegge e
aggiorna `release.json` con CAS solo dopo integrità verificata. Un errore lascia l'ultima
release disponibile. Il downloader ricontrolla firma/hash/scadenze e registro corrente;
una qualificazione cambiata richiede nuova approvazione. Non pubblica automaticamente
CSV/Parquet integrali o il DB. Il frontend verifica nuovamente la firma nella build e riporta soltanto licenze e
attribuzioni pubbliche firmate in Open data e nel download degli eventi, senza esporre
manifest privati, identità del revisore o informazioni infrastrutturali.

Il sito è statico: revoche o scadenze successive non cancellano una build già online.
In caso di revoca ricostruire immediatamente una produzione vuota o ritirare il deploy,
poi riesaminare copie/cache e condizioni applicabili. Questa procedura è responsabilità
operativa, non una promessa di revoca in tempo reale.

### Settimana dei turni: conferma settimanale

La pagina dei turni non pubblica mese né anno. Il parser propone la settimana e una
persona la conferma, una volta per settimana (ADR 0009):

```sh
uv run vinnioi-ops pending-weeks
uv run vinnioi-ops confirm-week --decision /percorso/privato/settimana.json --run-id settimana-AAAA-MM-GG
```

`pending-weeks` mostra firma, inizio, fine, numero di celle e la corrispondenza tra
etichette e date proposte. Prima di confermare, aprire la pagina della fonte e verificare
che la settimana mostrata sia davvero quella. La decisione JSON indica `week_signature`,
`week_start`, `week_end`, `decision` (approve o reject), `actor`, `reason` e
`decided_at`: inizio e fine devono coincidere con la proposta. Senza conferma le
turnazioni restano in revisione.

### Dati di contesto: stesso archivio, release separata

Invasi, clima, investimenti e ordinanze entrano nello stesso archivio transazionale ma
hanno candidato, revisione, firma e puntatore propri (`context-release.json`). Una
release non sostituisce né autorizza l'altra, e ne basta una per costruire il sito.

```sh
# Comunicato mensile sugli invasi (unico connettore remoto), oppure file locali dell'operatore.
uv run vinnioi-ops run-context --reservoir-page URL_COMUNICATO --run-id invasi-AAAA-MM
uv run vinnioi-ops run-context --manifest /percorso/privato/manifest.json --run-id contesto-univoco

uv run vinnioi-ops pending-context
uv run vinnioi-ops review-context --decision /percorso/privato/decisione.json --run-id revisione-univoca
uv run vinnioi-ops prepare-context-publication --output /percorso/privato/candidato-contesto
uv run vinnioi-ops publish-context --candidate-sha256 SHA256_CANDIDATO --review /percorso/privato/review.json
```

Ogni run richiede acquisizione, conservazione ed elaborazione approvate per **ogni**
canale presente nel batch, comprese le ordinanze del singolo Comune. Un prospetto con
totali, sequenza o titolo incoerenti interrompe il run e lascia l'head invariato.
Il manifest locale elenca file che l'operatore ha già ottenuto legittimamente: tutta la
directory del manifest entra nell'impronta del run, quindi deve contenere solo quei file.

`pending-context` stampa, solo per l'operatore, i record in revisione con hash del
contenuto, dubbi e fonte. La decisione JSON indica `kind`, `record_id`,
`content_sha256`, `decision` (approve o reject), `actor`, `reason` e `decided_at`.
È legata a quella versione del contenuto: se la fonte cambia il record torna in
revisione. Si possono approvare soltanto dubbi sul singolo record (importi, date, CUP,
scarti, possibile dato personale escluso dopo lettura). Editore non qualificato e
incoerenze dell'intero documento non sono approvabili: servono permessi o un documento
corretto. L'approvazione non riscrive il payload, che conserva il dubbio originale.

Il candidato si prepara solo senza revisioni aperte. `--without-indicators` esclude gli
indicatori, che richiedono anche i permessi dei canali AICA e Siciliacque da cui
derivano. `fetch-publication` scarica e riverifica entrambe le release se presenti e
scrive `context.json` e `context.authorization.json` accanto al dataset operativo.

### Esercizio automatico

Con `automatic_publication_approved = true` su un canale (ADR 0010) il ciclo non richiede
persone: i record validati sono pubblicati, quelli in revisione esclusi e contati.

```sh
uv run vinnioi-ops auto-publish
uv run vinnioi-ops auto-publish-context [--without-indicators]
```

Ogni comando prepara il candidato dall'head, verifica lo snapshot, applica i controlli e
firma un manifest con `review_mode = automatic`. Serve l'interruttore su **ogni** canale
presente nel candidato, oltre ai permessi di riuso; altrimenti il comando fallisce e si
usa il percorso con revisione umana. `nothing-to-publish` è un esito normale.
Gli indicatori del contesto derivano dai canali AICA e Siciliacque: richiedono anche i
loro interruttori. La coda di revisione non blocca il ciclo ma va controllata: lo stato
privato riporta quanti record restano aperti.

## 7. Workflow GitHub distinti

| File | Operazione | Stato iniziale |
| --- | --- | --- |
| `ci.yml` | Ruff, pytest, demo offline, Astro/unitari, tre browser | Attivo, dati solo sintetici/vuoti |
| `acquire-data.yml` | Pipeline incrementale e backup verificato | Solo manuale, gate false, cron commentato |
| `validate-data.yml` | Prepara candidato privato e controlli qualità | Solo manuale, gate false |
| `backup-data.yml` | Nuova copia verificata dell'head | Solo manuale, gate false, cron commentato |
| `publish-data.yml` | Review del candidato e gateway | Manuale protetto, nessun deploy implicito |
| `integrity-data.yml` | Restore/hash di tutti gli snapshot nel catalogo | Solo manuale, gate false, cron commentato |
| `acquire-context.yml` | Comunicato mensile sugli invasi nell'archivio | Solo manuale, gate false, nessun cron |
| `validate-context.yml` | Prepara il candidato privato di contesto | Solo manuale, gate false |
| `publish-context.yml` | Review del candidato di contesto e gateway | Manuale protetto, nessun deploy implicito |
| `automatic-cycle.yml` | Acquisizione dei canali, pubblicazione automatica e deploy in sequenza | Manuale, stessi gate, cron commentato |
| `deploy-pages.yml` | Build produzione vuota o release approvata, poi Pages | Manuale, gate false, environment protetto |
| `production-operation.yml` | Implementazione riusabile delle operazioni private | Concorrenza comune, nessun artefatto privato |
| `update-data.yml` | Workflow storico | `if: false`, non riattivare |

La schedulazione è proposta nei commenti YAML in UTC; modificarla e abilitarla soltanto
con PR dedicata dopo qualificazione/prove/budget. Nessun cron è stato acceso. Anche il
manuale richiede i gate. `publish-data` riceve hash e review JSON minimizzato: non mettere
dati sensibili nella motivazione, perché gli input workflow sono visibili agli utenti
abilitati. Per review riservate usare la CLI locale con accessi appropriati. I candidati
restano nel bucket privato e non vengono caricati come artifact pubblico.

## 8. Cloudflare Pages, preview e produzione

Scegliere **una sola modalità di deploy**: Git integration oppure workflow Direct Upload.
Evitare due meccanismi concorrenti e definire chi ha l'autorità di pubblicare.
[Guida Astro](https://developers.cloudflare.com/pages/framework-guides/deploy-an-astro-site/).

Configurazione statica: root repository, Node `.node-version`, build `npm ci && npm run build`,
output `apps/web/dist`, nessun adapter SSR/Worker. `VINNIOI_MODE=production` e
`VINNIOI_DEPLOYMENT=production`. Senza percorsi input la build è vuota, mai demo.
Nella Git integration una pubblicazione dati richiede un processo autorizzato che fornisca
la coppia privata verificata alla build: non copiare i JSON nel repository per aggirarlo.
Il workflow manuale predisposto usa token di sola lettura release e scrive la coppia in
RUNNER_TEMP, poi la build; non scarica l'archivio privato. Wrangler è fissato a versione
verificata nella configurazione, ma il suo accesso remoto non è stato provato.

Preview: target `preview` e branch di deploy `preview`, produzione vuota per default.
`use_approved_data=true` deve scaricare una release verificabile: nessun fallback in caso
di errore. Produzione: target production/branch main, environment protetto. Canonical
sempre `https://vinnioi.it`; preview pages.dev con X-Robots-Tag noindex. Noindex non è
controllo d'accesso: nessuna informazione privata nella build. La demo rimane locale
separata; non è il contenuto previsto da questo workflow.

`_headers` include CSP (script locali, niente eval/script inline), nosniff, DENY,
Referrer-Policy, Permissions-Policy, HSTS senza includeSubDomains e HTTPS upgrade.
Stili inline permessi per i componenti e MapLibre; worker blob locale ammesso. HTML/JSON/
confini devono rivalidarsi; asset hashati `_astro` cache immutabile un anno. Non mettere
cache di lunga durata su file operativi con URL stabile. Pages applica i file, Astro
preview/http.server no: i test simulano la CSP, la verifica edge resta manuale.

### DNS e HTTPS — soltanto il titolare

1. Inventariare record attuali e registrar; esportare configurazione per rollback.
2. Dopo approvazione aggiungere `vinnioi.it` nei Custom domains del progetto Pages e
   seguire i record/delega richiesti dal pannello. Per apex valutare attentamente i
   nameserver prima di cambiarli; preservare MX, TXT/SPF/DKIM/DMARC e servizi esistenti.
3. Aggiungere anche www come dominio separato se desiderato e verificare il certificato.
4. Configurare **Bulk Redirects/Redirect Rule** dal solo host www.vinnioi.it al canonical
   https://vinnioi.it, mantenendo path e query; provare assenza di loop e redirect 301.
   `_redirects` Pages non supporta redirect tra domini: il file spiega il limite.
5. Attendere certificati attivi, verificare HTTP→HTTPS, host apex/www, HSTS, CSP, cache,
   risposta 404 vera, sitemap/canonical, preview noindex e download. Controllare con
   browser e `curl -I` senza riportare cookie o token in issue pubbliche.

Non è stata fatta alcuna di queste operazioni. Non dichiarare vinnioi.it attivo o DNS
configurato soltanto perché la build locale passa.

## 9. Backup, restore, retention e incidenti

```sh
uv run vinnioi-ops backup --run-id backup-manuale-univoco
uv run vinnioi-ops integrity
uv run vinnioi-ops restore --destination /percorso/nuovo/restore
uv run vinnioi-ops retention --keep 30 --days 90          # soltanto piano
uv run vinnioi-ops retention --keep 30 --days 90 --apply  # eliminazione, dopo verifica del piano
```

Restore non sovrascrive directory esistenti. Provare query dello storico e conteggi;
non puntare produzione a un DB scaricato senza aver verificato hash/manifest/schema.
Retention mantiene head e almeno due versioni più recenti e applica anche una soglia di
età. Tutte le operazioni rispettano il lock. Tombstone consentono di riprendere una
cancellazione interrotta; gli upload incompleti fuori catalogo richiedono ispezione.
Prima di eliminare versioni verificare una seconda copia indipendente. I metadati run
per idempotenza restano; un replay di uno snapshot eliminato è errore esplicito.

Lock abbandonato: fermare e verificare tutti i writer/job prima di intervenire. Leggere
ETag e token da `storage_from_env().read_version('control.json')` in una console privata,
controllare che non sia un processo attivo e poi usare:

```sh
uv run vinnioi-ops unlock --expected-etag ETAG_ESATTO --expected-token TOKEN_ESATTO
```

CAS impedisce lo sblocco di una versione differente, ma non rende sicuro interrompere
un writer ancora vivo. Non rimuovere lock o modificare control.json a mano. Un errore
di rete durante commit/rilascio può richiedere ispezione: prima verificare head e integrità,
poi ripetere lo stesso run id. Risposte perse su scritture S3 vengono riconciliate solo
quando gli esatti byte richiesti sono già presenti.

| Sintomo | Azione |
| --- | --- |
| Fonte/permesso negato o scaduto | Non forzare flag. Rivedere evidenza e condizioni per il canale; nuova PR/review. |
| Fonte irraggiungibile o 429 | Lasciare l'ultimo valido; verificare disponibilità/rate limit, non interpretare come assenza di eventi. |
| Layout/parsing in errore | Nessun commit nuovo; riprodurre privatamente con contenuti autorizzati e fixture minimizzata. |
| Quarantena | Revisionare con hash/evidenza; non azzerare report o inventare date del calendario. |
| Manifest/hash/HMAC non valido | Bloccare pubblicazione/deploy, isolare il file e verificare storage, origine e chiavi. |
| Head mancante/integrità fallita | Non inizializzare un nuovo storico per far ripartire. Ripristinare una copia indipendente verificata. |
| Deploy fallito | Il deploy precedente rimane; non sostituire con fixture demo. Verificare asset/secret/permessi. |
| Revoca fonte o esposizione impropria | Produzione vuota/ritiro immediato, valutare cache e copie, rotazione token se necessario. |

Rollback sito: dal pannello Pages tornare a un deploy noto e ancora disponibile, oppure
revert + build. Registrare commit, release id e hash. I deploy hanno retention del provider:
non presumere disponibilità indefinita. Non cambiare DNS come rollback ordinario.
Rollback dati: prima copia indipendente, fermare writer e verificare il backup scelto;
il ripristino produce una nuova directory. Non riscrivere lo storico in-place o collegare
un vecchio control.json senza un piano esplicito per run e backup successivi. Il sito può
tornare vuoto mentre si risolve lo storico, senza perdere la traccia delle osservazioni.
RPO/RTO proposti 24 ore/un giorno lavorativo, **non garantiti finché non provati su R2**.

## 10. Monitoring

`vinnioi-ops status` è privato: ultima acquisizione riuscita, ultimo tentativo con stato,
errori parsing, fonti irraggiungibili, quarantena dell'ultimo tentativo, coda corrente irrisolta, snapshot disponibili,
ultimo tempo osservato della fonte e ultima pubblicazione nel bucket release. `integrity`
controlla tutte le versioni nel catalogo; un export senza novità non è un errore, un run
fallito non è uno zero eventi. La coda corrente è ricalcolata da quarantene tecniche senza decisione e record
narrativi/calendari needs_review; resta distinta dal conteggio dell'ultimo tentativo.

Il frontend continua a mostrare soltanto tempi e limiti del dataset, senza bucket,
endpoint, token, lock o eccezioni infrastrutturali. Nessun endpoint amministrativo è
pubblicato. Non attivato un servizio di alert esterno: il titolare deve presidiare gli
esiti Actions e pianificare controlli solo dopo autorizzazione alla schedulazione.

## 11. Costi indicativi e limiti

[Listino R2](https://developers.cloudflare.com/r2/pricing/) consultato il 30/11/2026:
Standard 0,015 USD/GB-mese, A 4,50 USD/milione, B 0,36 USD/milione; franchigia 10 GB-mese,
1 milione A e 10 milioni B, egress gratuito. Esempio: 20 GB-mese Standard totali con
richieste entro franchigia ≈0,15 USD/mese per storage eccedente, prima di imposte e
arrotondamenti. La franchigia è condivisa con l'account, non una promessa di gratuità.
Rileggere listino/calcolatore prima di attivare il prodotto.

Ogni run scrive decine di oggetti (DB + CSV/JSON/Parquet), li rilegge per controllo e può
eseguire più restore. Dimensionare usando il volume effettivo, retention, run/giorno e
seconda copia; evitare scansioni integrità troppo frequenti. Pages Free dichiara 500
build/mese e file <=25 MiB: il sito non deve ospitare i grandi backup. Verificare anche
minuti/storage GitHub Actions, dominio/registrar, imposte e costi di copia indipendente.
Nessun piano a pagamento o acquisto autorizzato da questo documento.

## 12. Checklist go-live del titolare

- [ ] Evidenze e usi autorizzati per ogni fonte/canale, attribuzione e scadenze in registro.
- [ ] Parser PDF (pdfplumber) confrontato con campioni reali autorizzati; `pdf_parser_verified` aggiornato.
- [ ] Budget approvato, bucket privati, token minimi separati, MFA e seconda copia.
- [ ] Prova R2 reale autorizzata: CAS, retry, interruzione, restore, retention e IAM negato.
- [ ] Environment/branch protection, secret HMAC e rotazione verificati; gate approvati.
- [ ] Primo snapshot e review di tutti i record/campi liberi, nessun sintetico o dato superfluo.
- [ ] Release verificata, build riproducibile; test browser, screen reader e mobile reali.
- [ ] Preview autorizzata e controllata, logo ufficiale se fornito, nessuna fixture in produzione.
- [ ] DNS/HTTPS/www/canonical/404/cache/header verificati, piano e copia per rollback.
- [ ] Presidio errori, revoche, backup indipendente, RPO/RTO provati e responsabili nominati.
- [ ] Solo dopo i punti precedenti: PR separata per schedulazione ed eventuale lancio.
