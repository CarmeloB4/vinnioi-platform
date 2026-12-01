# Collaudo dei parser su campioni reali — 1 dicembre 2026

Primo campionamento di verifica (ADR 0008), approvato ed eseguito dal titolare in locale.
Dieci documenti da quattro canali. Qui solo conteggi, codici e regole: nessun testo,
titolo o indirizzo delle fonti. I campioni non sono nel repository.

## Interventi AICA (PDF)

| Campione | Pagine | Righe estratte | Totale dichiarato | Completo | In revisione |
| --- | --- | --- | --- | --- | --- |
| abb5a50a110c | 31 | 480 | 480 | sì | 0 |
| ed13fcea4088 | 1 | 5 | 5 | sì | 0 |
| f93fb3379bdf | 2 | 30 | 30 | sì | 1 |

- **Parità tra motori**: pdfplumber e PyMuPDF producono righe identiche su tutte le 515
  righe, in ogni campo confrontato, senza errori da nessuno dei due.
- L'unica riga in revisione aveva lo stato `IN_CORSO`, grafia con trattino basso dello
  stato già noto "IN CORSO". Dal 1 dicembre 2026 è riconosciuto come lavoro in corso.
- `pdf_parser_verified` resta `false`: la parità con il vecchio motore è dimostrata, il
  confronto a mano con i documenti spetta al titolare.

## Comunicati AICA e avvisi Siciliacque (HTML)

Prima delle correzioni cinque documenti su sei non producevano eventi e uno produceva
un falso guasto. Regole corrette, tutte coperte da test sintetici:

| Problema osservato | Regola |
| --- | --- |
| Una perdita di bilancio classificata come guasto | "Perdita" seguita da un importo o da termini contabili non è un guasto |
| Avviso scartato per un "non" estraneo all'interruzione | "Non" e "nessun" negano solo l'espressione che precedono da vicino; se compaiono altrove l'evento resta e va in revisione |
| Formule degli avvisi di adduzione non riconosciute | Riconosciute l'interruzione dell'esercizio o del funzionamento di un impianto e la sospensione dell'approvvigionamento |
| "Campobello di Licata" citava anche Licata | Vince il nome di comune più lungo |
| Impianti con nomi di comuni ("X di Y") attribuiti a quei comuni | Due nomi di comune uniti da "di" che non formano un comune non sono attribuiti |
| Solo il primo comune di un elenco risultava esplicito | Tutti i comuni di un elenco dopo "Comuni di" sono espliciti |
| Avviso di adduzione senza comuni nella frase operativa scartato | Resta se il testo cita comuni agrigentini: semplice menzione, sempre in revisione |
| Date con anno a due cifre ignorate | Riportate come riferimento, mai completate |

Esito dopo le correzioni: tre comunicati aziendali senza eventi, due avvisi di adduzione
riconosciuti come interruzione e in revisione, un avviso di un'altra provincia ignorato.

## Turnazioni AICA (HTML)

37 fogli comunali, 81 tabelle, 3.791 celle, 33 comuni riconosciuti.

- **La pagina non pubblica mese né anno.** Le intestazioni riportano solo giorno della
  settimana e numero ("Dom 29", "Lun 30", "Mar 1"). Nessuna data completa è quindi
  leggibile dalla fonte. Decisione del 1 dicembre 2026 (ADR 0009): il parser propone la
  settimana dalla sequenza giorno-numero e una persona la conferma. Sul campione la
  proposta è 29 novembre – 6 dicembre 2026 e renderebbe valide 3.655 celle.
- Stati dichiarati al posto dell'orario ora riconosciuti: turno in corso, aperto da
  ieri, turno ridotto.
- Un errore in un foglio (una colonna duplicata dalla fonte) blocca quel foglio e non
  più tutti gli altri. Il calendario resta comunque incompleto: nessuna assenza dedotta.
- Le righe senza zona si distinguono per le vie servite e restano in revisione.
- Un foglio riguarda una rete sovracomunale e resta senza comune, come previsto.
