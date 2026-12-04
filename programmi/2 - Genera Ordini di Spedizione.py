import os, shutil, time
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

# Crea un ordine di spedizione (ES_PSP) per cliente con le righe confermate nel piano di spedizione.
# Le righe si leggono dal file con nome fisso <nome_file>.xlsx della cartella dati condivisa, scritto
# da PianoDiSpedizione: fogli cliente con intestazione in riga 4 e "Confermato" = "Sì" in colonna A.
# Le righe per cui l'ordine di spedizione è stato creato vengono marcate "Inviato" nel file,
# così una seconda esecuzione non le spedisce di nuovo.
# In alternativa (uso da Claude) le righe possono arrivare nel parametro righe_confermate:
#   lista di dict con cliente, id (IdDocumento), riga (IdRigaDoc), ass (qtà); facoltativi num, art, var.
righe = parametri.get("righe_confermate") or []
tipo_doc = int(parametri.get("cod_tipo_doc", 1))
nome_base = parametri.get("nome_file", "PianoDiSpedizione")
# report Excel degli ordini di spedizione generati: nome fisso nella cartella dati + copia storica in output
nome_report = parametri.get("nome_report", "OrdiniSpedizioneGenerati")
cartella_dati = os.environ.get("ESOLVER_CARTELLA_DATI") or "."
file_piano = os.path.join(cartella_dati, f"{nome_base}.xlsx")
da_excel = not righe
# dopo la creazione: rilascio dell'ordine di spedizione e conferma del prelievo di tutte le righe
rilascia = bool(parametri.get("rilascia", True))
conferma_prelievo = bool(parametri.get("conferma_prelievo", True))
STATI_SPEDIZIONE = {0: "Da rilasciare", 1: "Rilasciato", 2: "Prelevato", 3: "In spedizione", 4: "Spedito"}


def msg_errori(res):
    return [e.get("MSG") for e in ((res or {}).get("Risposta") or {}).get("Errori", []) if e.get("MSG")]


def leggi_psp(id_doc):
    """Legge l'ordine di spedizione. Subito dopo ES_PSP/Crea o ES_PSP/Aggiorna ESOLVER può restituirlo
    ancora vuoto (stato 0, nessuna riga) e rifiutare gli aggiornamenti con "Documento non esistente":
    si riprova finché il documento ha le sue righe (fino a circa 20 secondi)."""
    for tentativo in range(6):
        dati = (es.servizio("ES_PSP/Leggi", {"IdDocumento": id_doc}, controlla_esito=False) or {}).get("Dati") or {}
        if dati.get("Righe"):
            return dati
        time.sleep(1 + tentativo)
    return dati


def rilascia_e_preleva(id_doc):
    """Rilascia l'ordine di spedizione e conferma il prelievo (qtà prelevata = qtà da spedire).
    Restituisce (stato spedizione finale, prelievo confermato su tutte le righe, problemi)."""
    problemi = []
    dati = leggi_psp(id_doc)  # attende che l'ordine appena creato sia visibile
    if not dati.get("Righe"):
        return dati.get("STATOSPEDIZIONE"), False, ["l'ordine di spedizione non risulta ancora leggibile: "
                                                    "rilascio e conferma prelievo non eseguiti"]
    # di norma ESOLVER crea l'ordine di spedizione già rilasciato: si rilascia solo se è ancora "da rilasciare"
    if rilascia and dati.get("STATOSPEDIZIONE") == 0:
        res = es.servizio("ES_PSP/Aggiorna", {"Parametri": {"IDDOCUMENTO": id_doc, "STATOSPEDIZIONE": 1}},
                          controlla_esito=False)
        if (res.get("Risposta") or {}).get("Esito") == 2:
            problemi.append("rilascio: " + "; ".join(msg_errori(res) or ["errore senza messaggio"]))
        dati = leggi_psp(id_doc)
    if conferma_prelievo:
        righe_psp = [r for r in dati.get("Righe", []) if r.get("TIPORIGA", 1) == 1 and r.get("QTADASPEDIRE")]
        res = es.servizio("ES_PSP/Aggiorna", {"Parametri": {"IDDOCUMENTO": id_doc, "Righe": [
            {"IDRIGA": r["IDRIGA"], "QTAPRELEVATA": r["QTADASPEDIRE"], "QTA2PRELEVATA": r.get("QTA2DASPEDIRE") or 0,
             "PRELIEVOCONFERMATO": 1} for r in righe_psp]}}, controlla_esito=False)
        if (res.get("Risposta") or {}).get("Esito") == 2:
            problemi.append("conferma prelievo: " + "; ".join(msg_errori(res) or ["errore senza messaggio"]))
    finale = leggi_psp(id_doc)  # stato reale dopo gli aggiornamenti
    righe_fin = [r for r in finale.get("Righe", []) if r.get("TIPORIGA", 1) == 1]
    prelevato = bool(righe_fin) and all(r.get("PRELIEVOCONFERMATO") == 1 for r in righe_fin)
    return finale.get("STATOSPEDIZIONE"), prelevato, problemi


def leggi_piano(file):
    """Righe con Confermato = Sì; per ognuna anche foglio e numero di riga Excel, per marcarla dopo."""
    wb = load_workbook(file, read_only=True, data_only=True)
    trovate = []
    try:
        for ws in wb.worksheets:
            intest = next(ws.iter_rows(min_row=4, max_row=4, values_only=True), None)
            if not intest or intest[0] != "Confermato":
                continue
            col = {str(n).strip(): i for i, n in enumerate(intest) if n is not None}
            cliente = int(str(ws.title).split()[0])  # il nome del foglio inizia col codice cliente
            # ragione sociale completa dal titolo in A1 ("Piano di spedizione - <cod> <ragione sociale>")
            a1 = str(next(ws.iter_rows(min_row=1, max_row=1, values_only=True))[0] or "")
            ragsoc = a1.split(f"{cliente} ", 1)[1].strip() if f"{cliente} " in a1 else str(ws.title).split(" ", 1)[-1]
            for n, r in enumerate(ws.iter_rows(min_row=5, values_only=True), start=5):
                if not r or str(r[0] or "").strip().lower() not in ("sì", "si", "sí"):
                    continue
                if r[col["Id documento"]] is None:
                    continue
                trovate.append({"cliente": cliente, "id": int(r[col["Id documento"]]), "riga": int(r[col["Riga"]]),
                                "ass": float(r[col["Qtà assegnata"]] or 0), "num": r[col["N. ordine"]],
                                "art": r[col["Articolo"]], "var": r[col["Variante"]] or "",
                                "des": r[col["Descrizione"]] if "Descrizione" in col else "",
                                "cons": r[col["Data consegna"]] if "Data consegna" in col else None,
                                "ragsoc": ragsoc, "_foglio": ws.title, "_riga_excel": n})
    finally:
        wb.close()
    return trovate


if da_excel:
    if not os.path.exists(file_piano):
        raise FileNotFoundError(f"{nome_base}.xlsx non trovato nella cartella dati: esegui prima \"1 - Elabora Piano di Spedizione\"")
    righe = leggi_piano(file_piano)
    print(f"{nome_base}.xlsx: {len(righe)} righe confermate")

creati, errori, saltate = [], [], []
if not righe:
    print("Nessuna riga con Confermato = Sì: nessun ordine di spedizione creato.")
else:
    per_cli = defaultdict(list)
    for r in righe:
        if float(r.get("ass") or 0) <= 0:
            saltate.append({k: v for k, v in r.items() if not k.startswith("_")} | {"motivo": "quantità assegnata = 0"})
            print(f"Saltata: ordine {r.get('num')} riga {r['riga']} {r.get('art')} (quantità assegnata = 0)")
        else:
            per_cli[int(r["cliente"])].append(r)

    for cli, rr in per_cli.items():
        req = {"Parametri": {
            "CodTipoDoc": tipo_doc, "CodCliFor": cli, "TipoAnagrafica": 1, "RestituisciDocumento": 1,
            "Righe": [{"GruppoDocRigaDaEvad": "ORV",
                       "RiferimRigaDaEvadere": f"{int(r['id']):09d}{int(r['riga']):04d}",
                       "QtaDaSpedire": float(r["ass"])} for r in rr]}}
        try:
            res = es.servizio("ES_PSP/Crea", req, controlla_esito=False)
        except Exception as e:
            errori.append({"cliente": cli, "errori": [str(getattr(e, "dettaglio", e))[:800]], "_righe": rr})
            print(f"Cliente {cli}: ERRORE {errori[-1]['errori']}")
            continue
        risp = res.get("Risposta") or {}
        doc = res.get("Documento") or {}
        if risp.get("Esito") == 2 or not res.get("IdDocumento"):
            errori.append({"cliente": cli, "errori": [e.get("MSG") for e in risp.get("Errori", []) if e.get("MSG")],
                           "_righe": rr})
            print(f"Cliente {cli}: ERRORE {errori[-1]['errori']}")
            continue
        creati.append({"cliente": cli, "ragsoc": rr[0].get("ragsoc", ""),
                       "IdDocumento": res["IdDocumento"], "NumRegistraz": doc.get("NUMREGISTRAZ"),
                       "righe": [{"ordine": r.get("num"), "riga": r["riga"], "art": r.get("art"),
                                  "var": r.get("var", ""), "qta": r["ass"],
                                  "_des": r.get("des", ""), "_cons": r.get("cons"),
                                  "_foglio": r.get("_foglio"), "_riga_excel": r.get("_riga_excel")} for r in rr],
                       "avvisi": [e.get("MSG") for e in risp.get("Errori", []) if e.get("MSG")]})
        print(f"Cliente {cli}: ordine di spedizione n. {doc.get('NUMREGISTRAZ')} (Id {res['IdDocumento']}), righe {len(rr)}")
        # rilascio e conferma prelievo: un errore qui non annulla l'ordine creato, viene segnalato nel report
        try:
            stato, prelevato, problemi = rilascia_e_preleva(res["IdDocumento"])
        except Exception as e:
            stato, prelevato, problemi = None, False, [f"{type(e).__name__}: {str(getattr(e, 'dettaglio', e))[:500]}"]
        creati[-1].update(stato_spedizione=STATI_SPEDIZIONE.get(stato, stato), prelievo_confermato=prelevato,
                          problemi=problemi)
        print(f"   stato: {STATI_SPEDIZIONE.get(stato, stato)}, prelievo confermato: {'sì' if prelevato else 'NO'}"
              + (f"  ATTENZIONE: {'; '.join(problemi)}" if problemi else ""))

# marca "Inviato" nel piano le righe spedite (prima ne salva una copia nella cartella di output)
avviso_marcatura = None
if da_excel and creati:
    try:
        shutil.copyfile(file_piano, f"{nome_base}_confermato.xlsx")
        wb = load_workbook(file_piano)
        for c in creati:
            for r in c["righe"]:
                wb[r["_foglio"]].cell(row=r["_riga_excel"], column=1).value = "Inviato"
        wb.save(file_piano)
        print(f"Righe marcate 'Inviato' in {nome_base}.xlsx")
    except Exception as e:
        avviso_marcatura = (f"Ordini di spedizione creati, ma non è stato possibile marcare le righe in "
                            f"{nome_base}.xlsx ({type(e).__name__}: {e}). NON rieseguire senza aver "
                            f"rimesso a 'No' le righe già spedite.")
        print("ATTENZIONE: " + avviso_marcatura)



# ---------------- report Excel degli ordini di spedizione generati ----------------
def scrivi_foglio(ws, intestazioni, righe_foglio, larghezze):
    ws.append(intestazioni)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E78")
    for r in righe_foglio:
        ws.append(r)
    for i, w in enumerate(larghezze, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for col, intest in enumerate(intestazioni, 1):  # formato delle colonne di date e quantità
        fmt = "dd/mm/yyyy hh:mm" if intest == "Data creazione" else "dd/mm/yyyy" if "Data" in intest else ("#,##0.###" if "Qtà" in intest else None)
        if fmt:
            for (cella,) in ws.iter_rows(min_row=2, min_col=col, max_col=col):
                cella.number_format = fmt
    ws.freeze_panes = "A2"
    if righe_foglio:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(intestazioni))}{len(righe_foglio) + 1}"


file_report = avviso_report = None
if creati or errori or saltate:
    ora = datetime.now(ZoneInfo("Europe/Rome"))
    wb = Workbook()
    ws = wb.active
    ws.title = "Riepilogo"
    scrivi_foglio(ws, ["N. ordine spedizione", "Id documento", "Data creazione", "Cod. cliente", "Cliente",
                       "Righe", "Qtà totale", "Stato spedizione", "Prelievo confermato", "Avvisi ESOLVER"],
                  [[c["NumRegistraz"], c["IdDocumento"], ora.replace(tzinfo=None), c["cliente"], c["ragsoc"],
                    len(c["righe"]), sum(float(r["qta"]) for r in c["righe"]), c.get("stato_spedizione"),
                    "Sì" if c.get("prelievo_confermato") else "No",
                    "; ".join(c["avvisi"] + c.get("problemi", []))]
                   for c in creati],
                  (20, 14, 17, 13, 34, 8, 12, 17, 12, 60))
    for (cella,) in ws.iter_rows(min_row=2, min_col=9, max_col=9):  # prelievo non confermato in rosso
        if cella.value == "No":
            cella.fill = PatternFill("solid", fgColor="FFC7CE")
    scrivi_foglio(wb.create_sheet("Dettaglio righe"),
                  ["N. ordine spedizione", "Cod. cliente", "Cliente", "N. ordine vendita", "Riga",
                   "Articolo", "Variante", "Descrizione", "Data consegna", "Qtà spedita"],
                  [[c["NumRegistraz"], c["cliente"], c["ragsoc"], r["ordine"], r["riga"], r["art"], r["var"],
                    r["_des"], r["_cons"], float(r["qta"])] for c in creati for r in c["righe"]],
                  (20, 13, 34, 17, 7, 18, 12, 45, 14, 12))
    non_spedite = [[r.get("cliente"), r.get("ragsoc", ""), r.get("num"), r.get("riga"), r.get("art"),
                    r.get("var", ""), float(r.get("ass") or 0), "Saltata", r["motivo"]] for r in saltate]
    non_spedite += [[e["cliente"], r.get("ragsoc", ""), r.get("num"), r["riga"], r.get("art"), r.get("var", ""),
                     float(r["ass"]), "Errore", "; ".join(map(str, e["errori"]))] for e in errori for r in e["_righe"]]
    scrivi_foglio(wb.create_sheet("Non spedite"),
                  ["Cod. cliente", "Cliente", "N. ordine vendita", "Riga", "Articolo", "Variante",
                   "Qtà assegnata", "Esito", "Motivo"], non_spedite, (13, 34, 17, 7, 18, 12, 13, 10, 70))

    file_storico = f"{nome_report}_{ora:%Y%m%d_%H%M%S}.xlsx"
    wb.save(file_storico)                       # copia storica nella cartella di output
    try:
        shutil.copyfile(file_storico, os.path.join(cartella_dati, f"{nome_report}.xlsx"))
        file_report = f"{nome_report}.xlsx"
        print(f"Report: {file_report} nella cartella dati (copia storica: {file_storico})")
    except PermissionError:
        avviso_report = (f"{nome_report}.xlsx è aperto in Excel e non è stato aggiornato: "
                         f"il report di questa esecuzione è {file_storico} nella cartella di output.")
        print("ATTENZIONE: " + avviso_report)

for c in creati:  # campi interni: non vanno nel risultato
    for r in c["righe"]:
        for k in ("_foglio", "_riga_excel", "_des", "_cons"):
            r.pop(k, None)
for e in errori:
    e.pop("_righe", None)
risultato = {"creati": creati, "errori": errori, "saltate": saltate}
if file_report:
    risultato["apri_file"] = file_report  # il gestore programmi lo apre a fine esecuzione
avvisi = [a for a in (avviso_marcatura, avviso_report) if a]
if avvisi:
    risultato["avviso"] = " ".join(avvisi)
