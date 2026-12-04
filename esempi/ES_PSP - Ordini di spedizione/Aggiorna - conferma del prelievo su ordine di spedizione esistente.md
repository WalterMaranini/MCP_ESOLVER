**Scopo dell'esempio:** confermare il prelievo della merce su un ordine di spedizione GIÀ CREATO
(ad esempio con l'esempio `Crea - ordine di spedizione ... senza conferma del prelievo`).
Non crea un nuovo ordine: aggiorna quello esistente.

- `IDDOCUMENTO`: identificatore dell'ordine di spedizione da aggiornare (restituito da `ES_PSP/Crea`
  come `IdDocumento`, oppure leggibile con `ES_PSP/Leggi`).
- `Righe[].IDRIGA`: identificatore della riga dell'ordine di spedizione da confermare (si legge con
  `ES_PSP/Leggi`). È la riga dell'ordine di spedizione, non quella dell'ordine di vendita.
- `QTAPRELEVATA`: quantità effettivamente prelevata.
- `QTA2PRELEVATA`: quantità prelevata nella seconda unità di misura (0 se non usata).
- `PRELIEVOCONFERMATO`: 1 = prelievo confermato.
