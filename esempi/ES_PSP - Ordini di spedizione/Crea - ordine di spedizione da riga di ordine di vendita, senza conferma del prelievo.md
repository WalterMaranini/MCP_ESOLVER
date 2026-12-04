**Scopo dell'esempio:** ordinare la spedizione di una certa quantità di merce di una riga d'ordine
(`QtaDaSpedire`) SENZA confermarne ancora il prelievo. Per questo `QtaPrelevata` non è indicata:
il prelievo verrà confermato in un secondo momento.

`RiferimRigaDaEvadere` è una stringa a lunghezza fissa di 13 caratteri (9 + 4):
- primi 9 caratteri: `IdDocumento` del documento da evadere, riempito a sinistra con zeri;
- ultimi 4 caratteri: `IdRigaDoc` della riga da evadere, riempito a sinistra con zeri.

Usare `IdRigaDoc`, NON `NumProgrRiga` (il numero progressivo della riga).
Entrambi i valori si ottengono leggendo l'ordine (es. `ES_ORV/Leggi`): `IdDocumento` in testata,
`IdRigaDoc` in ciascun elemento di `Righe`.

Esempio: IdDocumento 588063, IdRigaDoc 1 -> "000588063" + "0001" = "0005880630001".
In Python: f"{id_documento:09d}{id_riga_doc:04d}".

`GruppoDocRigaDaEvad` indica il tipo di documento da evadere (qui "ORV" = ordine di vendita).
