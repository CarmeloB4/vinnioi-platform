# ADR 0007 — Motore PDF con licenza permissiva

Data: 30 novembre 2026. Stato: proposta, in revisione con la PR dedicata.

## Contesto

Il codice Vinnioi è MIT, ma i parser leggevano i PDF con PyMuPDF, distribuito con
licenza AGPL o commerciale. Il tema era aperto dalla Phase 2 e bloccava il canale PDF
di produzione con il gate `software_license_reviewed`.

## Decisione

- PyMuPDF è rimosso dalle dipendenze. La lettura passa a **pdfplumber** (MIT), che usa
  pdfminer.six (MIT), pypdfium2 (BSD-3-Clause o Apache-2.0, con le licenze di PDFium)
  e Pillow (MIT-CMU). Le licenze sono quelle dichiarate nei metadati dei pacchetti
  installati: non è una verifica legale.
- Tutto l'accesso al motore passa da `vinnioi/pdf.py`. I parser lavorano su parole con
  coordinate e celle geometriche, come prima.
- Le fixture sintetiche sono generate da `vinnioi/minipdf.py`, uno scrittore minimo
  interno (testo Helvetica e rettangoli), senza dipendenze di scrittura PDF.
- Il gate `software_license_reviewed` è sostituito da `pdf_parser_verified`, per i
  canali `aica` e `regione_invasi`: resta `false` finché una persona non confronta
  l'estrazione con campioni reali autorizzati.

## Perché resta un gate

La parità è dimostrata solo sui PDF sintetici: tutti i test esistenti passano senza
modifiche alle regole dei parser. Sui documenti reali non è stata verificata, perché
il repository non contiene documenti di terzi e nessuna acquisizione è autorizzata.
Le 774 righe estratte nella Phase 2 erano state ottenute con PyMuPDF: il risultato va
riprodotto con il nuovo motore prima di attivare il canale.

Differenze note tra i motori, da controllare sui campioni reali:

- riconoscimento delle tabelle dai bordi disegnati (`find_tables`);
- suddivisione in parole, ora nell'ordine del contenuto per non fondere il testo che
  sborda da una cella con quello della cella accanto;
- ordine delle righe del testo di pagina, usato per titolo, totale e data di generazione;
- gestione di PDF cifrati o danneggiati, ora sempre rifiutati con errore.

## Conseguenze

- L'estrazione è più lenta, in Python puro; irrilevante ai volumi previsti.
- Decisione reversibile: ripristinare un altro motore richiede di cambiare `pdf.py`.
