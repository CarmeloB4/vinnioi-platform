# Phase 5 — Verifiche effettive e limiti

30 novembre 2026, Mac arm64 e Python 3.12 / Node 22.23.4. L'ambiente non contiene
credenziali R2/Pages del progetto e non è stato eseguito alcun deploy o job reale.

| Verifica | Esito locale |
| --- | --- |
| pytest | 132 test superati: 90 regressioni e 42 casi di produzione/storage/gateway |
| Ruff lint/format | Superati |
| Demo storica e integrazione | Eseguite in directory nuove, backup/restore e conteggi verificati |
| Astro check | Nessun errore o warning |
| Unitari frontend | 12 superati, inclusa firma/HMAC Unicode compatibile con Python |
| Playwright | 27 superati: 9 scenari su Chromium, Firefox e WebKit |
| axe-core | Nessuna violazione delle regole applicabili sulle sette pagine principali testate in ogni motore |
| Build | Produzione vuota e demo sintetica separate, percorsi comunali e download verificati |
| pip-audit / npm audit | Nessuna vulnerabilità nota rilevata nell'ambiente/lockfile esaminati |
| actionlint | Workflow nuovi e CI senza errori; ignorato soltanto il warning sul preesistente `if: false` del workflow reale disabilitato |

Moto verifica le API S3 senza rete reale: immutabilità, CAS, risposta persa, errore di
accesso, lock, snapshot incrementali e idempotenza, corruzione manifest, restore e
retention anche interrotta. Il gateway copre origini sintetiche, review/hash/registro,
permessi/scadenze, date, stati, comuni, timeline e possibili dati personali. Il test CLI
completo simula il ramo real **con contenuti dichiaratamente sintetici**, in directory
pytest temporanee: nessun dato operativo reale è qualificato o pubblicato dal test.

Il test CSP applica la policy di `_headers` tramite intercettazione locale, lasciando
solo fuori `upgrade-insecure-requests` perché il server locale non usa TLS. Verifica
filtri e mappa senza script inline/eval e senza violazioni CSP. Questo non sostituisce
la verifica degli header effettivamente applicati da Pages. WebKit usa Alt+Tab per la
navigazione ai link, coerente con la preferenza nativa macOS/Safari.

## Lighthouse mobile locale

Report aggregato: [phase5-lighthouse.json](reports/phase5-lighthouse.json).
Lighthouse 13.6.0, Headless Chrome 159, mobile/throttling simulati, build statica vuota
servita da `http.server` su loopback. Nessuna rete degli enti o account esterno.

| Pagina | Performance | Accessibilità | Best practices | SEO | LCP | TBT | CLS |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Home | 100 | 100 | 100 | 100 | 1,5 s | 0 ms | 0,033 |
| Dashboard | 100 | 100 | 100 | 100 | 0,9 s | 0 ms | 0,027 |

Risultati di laboratorio su dataset vuoto, non metriche di campo né garanzie con grandi
dataset. Lo stato mappa attivata non è incluso nei punteggi; viene testato nei browser.
MapLibre è ancora un chunk lazy consistente, segnalato dal bundler. Servono prove su
dispositivi modesti, screen reader reali e preview edge autorizzata prima del lancio.

Per ripetere: `npm run build`, servire apps/web/dist su loopback e usare
`npm exec -w apps/web -- lighthouse http://127.0.0.1:PORTA/ --chrome-flags='--headless'`
con `CHROME_PATH` impostato a un Chromium locale compatibile; non serve un deploy.

## Ancora da verificare esternamente

R2 reale, credenziali/IAM, giurisdizione, copie indipendenti, RPO/RTO, budget, condizioni
operative delle fonti, obblighi PyMuPDF, environment protetti, deploy Pages, edge headers,
DNS/HTTPS/www, revoche e rollback. Sono gate della checklist nel runbook, non risolti
dai test emulati o dai punteggi Lighthouse. Il giudizio resta NO-GO per dati reali e cron.
