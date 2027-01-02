# Allerta meteo della Protezione Civile

**Scopo:** sapere in anticipo se nella zona della stazione è prevista un'allerta.

- **Fonte:** Bollettino di criticità nazionale, archivio `latest_all.zip`, CC BY 4.0. Controllo ogni 30 minuti, scarico solo se l'ETag cambia.
- **Zona:** cercata sul Raspberry fra i confini del bollettino, con 5 km di tolleranza per la costa. Agli altri dispositivi va la zona della posizione approssimata.
- **Barra:** riquadro solo da gialla in su, oggi o domani. Con i fulmini vicini scompare. Il livello è scritto; il rosso resta riservato ai fulmini.
- **Dati mancanti:** «Allerta n.d.», mai «nessuna allerta». A fonte ferma un'allerta nota resta visibile.
- **Telegram:** da arancione in su, una volta per bollettino. Un avviso di fulmini ha sempre la precedenza. Il testo non nomina la zona.
- **Esclusi:** suono, vento, neve, effetti sulle soglie dei fulmini.

**Alternative:** MeteoAlarm copre vento e neve, ma solo per regione e dichiara di non essere l'allerta ufficiale. I siti regionali andrebbero integrati uno per uno.
