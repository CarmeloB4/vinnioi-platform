# Phase 5 — Audit di preparazione alla produzione

Data: 30 novembre 2026. Revisione del codice Python, contratti, CLI, frontend, workflow,
configurazione e documentazione delle quattro fasi precedenti. I documenti precedenti
restano resoconti storici: per lo stato attuale vedere questa pagina e il runbook.

## Criticità e trattamento

| Gravità | Rilievo | Trattamento e stato |
| --- | --- | --- |
| P0, blocco dati reali | Non sono qualificate acquisizione, conservazione, elaborazione e redistribuzione per i canali operativi. | Registro esteso, permessi distinti, evidenze/hash/revisore/scadenza obbligatori. Tutti i flag restano false. Aperto: chiarimenti degli enti, bozze predisposte e non inviate. |
| P0, risolto tecnicamente in locale/emulazione | Lo storico aveva soltanto backup su disco locale e artefatti CI temporanei. | Adapter R2/S3, UUID, SHA-256, restore di verifica prima del commit, controllo CAS e retention. Aperto: autorizzazione account/bucket, prova su R2 reale e copia indipendente. Non dichiarato operativo. |
| P0, risolto tecnicamente | Il manifest frontend era un'attestazione senza autenticazione del processo. | Gateway con candidato derivato da DB, minimizzazione, review legata ai byte, HMAC-SHA-256 verificato da frontend e downloader. Un manifest Phase 4 non basta più. Chiave da creare e custodire prima dell'uso. |
| P1, risolto | Un aggiornamento distribuito poteva perdere la continuità o sovrascrivere un writer. | Lock remoto CAS senza scadenza automatica, copia temporanea del DB, idempotenza, puntatore aggiornato soltanto dopo backup verificato. Recupero lock manuale e serializzazione Actions. |
| P1, risolto | Un report recente con zero revisioni poteva nascondere quarantene di run precedenti. | Il candidato controlla anche review_records senza decisione in tutto lo storico; record needs_review e date incomplete bloccano il gateway. Nessuna promozione implicita. |
| P1, risolto | Backup con manifest di export privo di alcune tabelle non rifiutato. | Insieme completo di dataset e file attesi obbligatorio prima di salvare DuckDB/Parquet. |
| P1, risolto | Header di sicurezza assenti; piccola JS del menu incorporata da Astro. | `_headers` CSP senza script unsafe-inline/eval; menu esterno locale, test CSP sui tre motori. Stili inline ammessi per layout/MapLibre, scelta documentata; niente script terzi. |
| P1, licenza risolta il 30/11/2026 con ADR 0007 (pdfplumber, MIT); resta aperta la parità su campioni reali, gate `pdf_parser_verified` | PyMuPDF è AGPL/commerciale, non MIT. | Nessuna migrazione superficiale del parser. Gate separato `software_license_reviewed=false` per il canale PDF di produzione. Verifica legale/obblighi o alternativa equivalente prima dell'attivazione. Il sito statico non esegue il parser. |
| P1, aperto prima del lancio reale | Nessuna prova di IAM, budget, token, DNS, HTTPS, rollback remoto o RPO/RTO reali. | Runbook e workflow predisposti; test esterni solo con autorizzazione. Nessuna operazione su account del proprietario. |
| P2, ridotto | Diagnostica non uniforme tra acquisizione, parsing e pubblicazione. | Log JSON con stage/esito/tipo errore e hash run, stato privato con tentativi falliti distinti dai successi. Nessun payload/credenziale nei log. |
| P2, verificato con limiti | Accessibilità, compatibilità e mobile. | Playwright Chromium/Firefox/WebKit, axe e tastiera; fallback mappa senza WebGL. Safari/WebKit usa Alt+Tab per link secondo le impostazioni native. Prove assistive con utenti reali ancora aperte. |
| P2, verificato con limiti | Performance e bundle mappa. | Lighthouse mobile su build locale di produzione vuota; MapLibre resta lazy e nessuna tile esterna. Misure di laboratorio, non dati di campo o test dell'hosting. Report aggregato allegato. |
| P2, limite dichiarato | Oggetti grandi, crescita del catalogo e documenti sorgente mutevoli. | Limite oggetto 256 MiB, input HTTP limitati, nessun multipart; catalogo run tenuto per idempotenza. Dimensionare prima di crescere e non riattivare acquisizioni massive. |

## Sicurezza e licenze

MIT esistente invariata. Boto3/botocore Apache-2.0; Moto Apache-2.0 (solo test),
MapLibre BSD-3-Clause, Inter OFL e le dipendenze esistenti mantengono le proprie licenze.
[Inventario Python](reports/phase5-python-licenses.json) basato sui metadati dei pacchetti
installati: non certifica da solo gli obblighi di redistribuzione. Non si applica la MIT
ai documenti o ai contenuti delle fonti. PyMuPDF rimane un controllo aperto esplicito.

`pip-audit` sull'ambiente bloccato e `npm audit` non rilevano vulnerabilità note al momento
della verifica. Non è una garanzia futura: aggiornare lockfile con regressioni e rivedere
periodicamente gli advisory. Non sono incluse credenziali; gli SDK ricevono chiavi esplicite,
non cercano credenziali tramite metadata endpoint. I workflow operativi non eseguono su PR
né su codice non main, non usano pull_request_target e non caricano archivi privati come
artefatti della repository pubblica. I manifest minimizzati non sono gli export completi.

Threat model: processi autorizzati ma soggetti a errori, concorrenza, risposte perse,
corruzione accidentale e regressioni. Un titolare di token con accesso arbitrario o della
chiave HMAC può alterare il sistema: limitare ruoli e accessi, proteggere environment,
ruotare chiavi e mantenere una copia indipendente. Il lock è cooperativo e persistente:
non rimuoverlo mentre un job può ancora essere attivo. Non è un servizio multi-tenant.

## Fonti e qualificazione

Riletture limitate di pagine pubbliche, status e hash in
[phase5-source-qualification.json](reports/phase5-source-qualification.json). Nessun PDF,
HTML integrale, indirizzo o dataset operativo reale copiato nel repository.

| Ente/canale | Accessibilità osservata | Acquisizione | Conservazione/elaborazione | Redistribuzione/attribuzione |
| --- | --- | --- | --- | --- |
| AICA PDF, comunicazioni, turnazioni | Sito/pagina privacy HTTP 200, verifiche tecniche Phase 2/3 storiche. | Da qualificare separatamente per canale. | Da chiarire, inclusi estratti e dati personali. | Nessuna licenza operativa qualificata; formato attribuzione da concordare. |
| Siciliacque avvisi | Pagina privacy/cybersecurity HTTP 200. | Da qualificare. | Da qualificare. | Nessuna licenza degli avvisi qualificata. |
| ATI AG9 | Sito istituzionale HTTP 200. | Nessun connettore operativo; da qualificare prima di implementarlo. | Distinguere atti, allegati e dataset. | Verifica per singolo contenuto/titolare. |
| Regione Siciliana | Note legali HTTP 200 dopo un timeout iniziale del browser di ricerca. | Da qualificare per dataset/percorso. | Da qualificare per documento. | Le condizioni generali non vengono estese automaticamente ad allegati o contenuti di terzi. |

Le riletture non dimostrano un diritto mancante in assoluto: mostrano che non è ancora
stato qualificato per questo utilizzo. Robots resta un controllo tecnico a ogni run,
non una licenza. Bozze di richiesta agli enti in `richiesta-uso-fonti.md`, non inviate.

## Verifica e operatività

Risultati effettivi e istruzioni riproducibili nel [runbook](production-runbook.md).
La CI non usa dati reali o servizi esterni di storage. Moto verifica il contratto S3,
non la configurazione R2 dell'account futuro. Gli header Pages sono simulati nei test
browser; DNS, HTTPS, redirect www e cache sull'edge vanno verificati dopo autorizzazione.

Decisione go-live: **NO-GO per pubblicare dati operativi reali o acquisire periodicamente**.
È tecnicamente predisponibile una preview di produzione vuota, ma nessun deploy è stato
eseguito o autorizzato da questa fase. Le verifiche normative, economiche e dell'account
non sono risolvibili modificando flag nel codice.
