# Esempi di richieste ESOLVER

Richieste collaudate che `descrivi_servizio` restituisce al modello come punto di partenza.

- Una cartella per gruppo di servizi: il nome inizia con il codice, es. `ES_ORV - Ordini di vendita`.
- Un file `.json` per esempio: il nome inizia con l'operazione, es. `Crea - ordine con agente.json`
  vale per il servizio `ES_ORV/Crea`. Il resto del nome è la descrizione dell'esempio.
- Il contenuto è il corpo della richiesta così com'è (`{"Parametri": {...}}`).

I file vengono riletti a ogni chiamata: non serve riavviare il server per aggiungerne o modificarne.

## Note facoltative

Accanto a un esempio si può mettere un file `.md` con lo stesso nome (es. `Crea - ordine con agente.md`)
per spiegare il formato dei campi. `descrivi_servizio` lo restituisce nel campo `note` dell'esempio.
