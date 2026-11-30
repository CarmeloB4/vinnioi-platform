# Phase 6 — verifica di fonti di contesto e indicatori

Verifica del 30 novembre 2026. Tutti i dati usati sono sintetici; nessuna fonte reale è
stata acquisita, nessun workflow o servizio è stato attivato.

## Cosa è stato aggiunto

| Area | Contenuto |
| --- | --- |
| Invasi | Parser del prospetto mensile dell'Autorità di Bacino, con controllo di data, sequenza, scarti e totali; connettore con allowlist, robots e permessi. |
| Investimenti | Parser del CSV dei progetti OpenCoesione, limitato ai 43 comuni; importi e date dubbi restano in revisione. |
| Clima e ordinanze | Registri curati a mano con URL e hash del documento consultato; un canale per Comune per le ordinanze. |
| Popolazione | Tabella opzionale con provenienza, usata solo per i tassi per abitante. |
| Indicatori | Interventi per 1.000 residenti, località ricorrenti, tempi di ripristino documentati, andamento mensile, stati dichiarati, variazioni dei turni, investimenti e ordinanze per comune, serie degli invasi. |
| Gateway | Candidato, revisione e manifest firmato separati per il contesto. |
| Portale | Pagine Invasi e clima, Investimenti, Ordinanze, Indicatori; sezione di contesto nelle 43 pagine comunali; stato vuoto in produzione. |

## Esiti

- Python: 185 test superati (132 precedenti e 53 nuovi), Ruff e formato senza rilievi.
- Web: 19 test unitari superati (12 precedenti e 7 nuovi), `astro check` senza errori,
  build demo di 63 pagine e build di produzione di 57.
- Browser: 11 scenari Playwright superati su Chrome, compresi i due nuovi e i controlli
  axe sulle quattro pagine. **Firefox e WebKit non sono stati eseguiti** in questo
  ambiente: vanno verificati dalla CI.
- Scenari sintetici `demo_history.py`, `demo_integration.py` e `demo_context.py` eseguiti
  in directory nuove.

## Letture delle fonti (non sono qualificazioni)

- Regione Siciliana: i comunicati mensili allegano un prospetto tabellare e un grafico.
  Le note legali del portale consentono il riuso non commerciale con citazione della
  fonte e contenuto integro, senza una licenza standard.
- OpenCoesione: la pagina open data non nomina la licenza dei dataset; un'altra pagina
  del portale indica CC BY 4.0 per i dati accessibili via API. Da verificare su fonte
  primaria, insieme al tracciato corrente del CSV.
- SIAS e albi pretori: nessuna condizione di riuso individuata.

## Gate ancora aperti

1. Qualificare ogni nuovo canale in `config/sources.toml`, con evidenza e revisore.
2. Confrontare a mano la prima estrazione reale del prospetto con il PDF.
3. Riverificare colonne, separatore e codifica del CSV OpenCoesione corrente.
4. Scegliere la fonte ISTAT della popolazione residente e registrarne la provenienza.
5. ~~Integrare il contesto in archivio remoto, rilascio e deploy della Phase 5.~~ Fatto
   il 30 novembre 2026, con revisione append-only dei record; vedere il runbook, sezione 6.
   Resta da provare su un account R2 reale, come il resto della Phase 5.
6. Eseguire Playwright su Firefox e WebKit.
