**Scopo dell'esempio:** creare un DDT (bolla di vendita) a cliente con righe inserite direttamente,
senza evadere ordini di vendita o di spedizione. Collaudato il 24/11/2026 (DDT n. 21, IdDocumento 589930).

- Le righe NON hanno `GruppoDocRigaDaEvad` / `RiferimRigaDaEvadere`: sono righe libere.
- `CodTipoDoc`: tipo documento del DDT (88 nell'esempio).
- `TipoAnagrafica`: 1 = cliente; `CodCliFor`, `AnagrSpedCod` e `AnagrFattCod` sono il codice del cliente.
- I dati anagrafici e di spedizione in testata (`CliFor*`, `DatiSped*`) ripetono quelli del cliente.
- `GruppoDocumentoDer`: "FTV" = il DDT verrà fatturato con fattura di vendita.
- `Vettori`: elenco dei vettori, numerati con `NumProgrVett` (1, 2, ...).
- Riga `TipoRiga` 1 = articolo: `QtaDaImputare` / `Quantita` / `QtaUmMag` e `UnitaMisura` / `UdmDaImputare`
  coerenti; `CodMagPrincipale` è il magazzino di scarico (STOC nell'esempio).
- `Agenti` di riga: con `ProvvigioneVariata` = 1 la `PercProvvigione` indicata sostituisce quella calcolata.
- `ParametriStampa.TipoSalvataggio` = 2: solo memorizzazione, nessuna stampa/email/esportazione/archiviazione.
- Le date (`ListinoDataRif`, `DatiIndDataPeriodoDa/A`) vanno aggiornate alla data del documento.
