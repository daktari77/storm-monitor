# Altitudini sulla mappa: design breve

Approvato dall'utente il 30 dicembre 2026.

## Scopo

Colorare la terra della pagina Mappa in base alla quota. Scopo presunto, dichiarato all'utente e non corretto: capire a colpo d'occhio dove si trovano i temporali rispetto ai rilievi.

## Cosa si vede

- Fasce di quota con limiti a 0, 200, 500, 1000, 2000 e 3000 m, in tinte da atlante: verde scuro, verde, ocra, marrone, grigio-bruno, bianco caldo. Scelte dall'utente dopo aver visto la prima versione, troppo spenta.
- Ombreggiatura leggera, per leggere valli e creste.
- Il rilievo sta sotto confini, città, radar, fulmini e terremoti. Il mare non cambia.
- Piccola legenda delle quote, solo se entra a 1024×600 senza coprire altro.
- Tema notte: rilievo molto attenuato.
- Copertura: 30-60° N, 10° O-30° E, cioè l'area già dettagliata. Altrove la terra resta a tinta unita.

## Vincoli

- Giallo e rosso restano riservati ad attenzione e allarme.
- La pioggia debole deve restare leggibile sopra le montagne, di giorno e di notte.
- Funziona senza rete e resta fluida sul Raspberry Pi 4.
- Si parte dalla palette blu notte non ancora committata in `app.css`, senza alterare quelle modifiche.

## Approcci

1. **Riquadri immagine inclusi nell'app (scelto).** Generati una volta da NOAA ETOPO 2022, di pubblico dominio, con dettaglio di circa 450 m. Leggeri da disegnare e utilizzabili senza rete; un po' sfocati agli zoom massimi.
2. **Riquadri online.** Più dettaglio, ma richiedono la rete e dipendono dai termini di un fornitore.
3. **Fasce vettoriali.** Colori legati al tema, ma troppi poligoni da ridisegnare sul Raspberry.

## Non obiettivi

Quote puntuali al tocco, curve di livello, rilievo fuori dall'area dettagliata.

## Lasciato a chi realizza

Tonalità esatte, forza dell'ombreggiatura, formato e livelli di zoom dei riquadri, posizione della legenda.

## Verifica

Test dei generatori e della pagina; screenshot a 1024×600, di giorno e di notte, con pioggia debole sopra le Alpi.
