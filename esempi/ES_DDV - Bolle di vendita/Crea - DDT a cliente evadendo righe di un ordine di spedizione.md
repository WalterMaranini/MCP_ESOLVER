**Scopo dell'esempio:** creare un DDT (bolla di vendita) a cliente evadendo una o più righe di un
ordine di spedizione (`ES_PSP`) già esistente. Una riga del DDT per ogni riga di ordine di
spedizione da evadere.

`RiferimRigaDaEvadere` è una stringa a lunghezza fissa di 13 caratteri (9 + 4):
- primi 9 caratteri: `IdDocumento` (IDD) dell'ordine di spedizione da evadere, riempito a sinistra con zeri;
- ultimi 4 caratteri: `IdRigaDoc` (IDR) della riga da evadere, riempito a sinistra con zeri.

Usare l'identificativo della riga, NON `NumProgrRiga` (il numero progressivo della riga).
Entrambi i valori si ottengono leggendo l'ordine di spedizione (`ES_PSP/Leggi`): identificativo
del documento in testata, identificativo della riga in ciascun elemento di `Righe`.
L'`IdDocumento` è anche quello restituito da `ES_PSP/Crea`.

Esempio: IdDocumento 589345, IdRigaDoc 1 -> "000589345" + "0001" = "0005893450001".
In Python: f"{id_documento:09d}{id_riga_doc:04d}".

- `GruppoDocRigaDaEvad`: tipo di documento da evadere, qui "PSP" = ordine di spedizione.
- `CodTipoDoc`: tipo documento del DDT (88 nell'esempio).
- `TipoAnagrafica`: 1 = cliente; `CodCliFor` è il codice del cliente, lo stesso dell'ordine di spedizione.
- `CodArt` / `VarianteArt`: articolo e variante della riga da evadere (`VarianteArt` vuota se l'articolo non ha varianti).
