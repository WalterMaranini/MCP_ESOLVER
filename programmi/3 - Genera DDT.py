import os, shutil, time
from datetime import datetime
from zoneinfo import ZoneInfo
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

# Crea un DDT di vendita (ES_DDV) per ogni ordine di spedizione elencato nel foglio "Riepilogo" del file
# con nome fisso <nome_file_ordini>.xlsx della cartella dati, scritto da "2 - Genera Ordini di Spedizione".
# Ogni DDT evade tutte le righe articolo del suo ordine di spedizione (GruppoDocRigaDaEvad = "PSP").
# Il tipo documento del DDT è 88 (parametro cod_tipo_doc): quello previsto dall'ordine di spedizione (1)
# viene rifiutato da ESOLVER. Si saltano gli ordini già spediti (stato 4), quelli con prelievo non confermato
# e quelli che nel file hanno già il numero di DDT, così una seconda esecuzione non crea DDT doppi.
# Il numero di DDT viene scritto nella colonna "N. DDT" del Riepilogo.
# In alternativa (uso da Claude) gli Id degli ordini di spedizione possono arrivare in id_ordini_spedizione.
nome_ordini = parametri.get("nome_file_ordini", "OrdiniSpedizioneGenerati")
nome_report = parametri.get("nome_report", "DDTGenerati")
tipo_doc = int(parametri.get("cod_tipo_doc") or 88)  # tipo documento del DDT
id_forzati = [int(x) for x in (parametri.get("id_ordini_spedizione") or [])]
cartella_dati = os.environ.get("ESOLVER_CARTELLA_DATI") or "."
file_ordini = os.path.join(cartella_dati, f"{nome_ordini}.xlsx")
da_excel = not id_forzati
STATI_SPEDIZIONE = {0: "Da rilasciare", 1: "Rilasciato", 2: "Prelevato", 3: "In spedizione", 4: "Spedito"}


def msg_errori(res):
    return [e.get("MSG") for e in ((res or {}).get("Risposta") or {}).get("Errori", []) if e.get("MSG")]


def testo_eccezione(e):
    """Messaggio dell'eccezione (es. "POST ...: HTTP 500") più l'eventuale dettaglio restituito da ESOLVER."""
    det = getattr(e, "dettaglio", None)
    return (f"{e}" + (f" - {det}" if det not in (None, "", {}, []) else ""))[:800]


def leggi_psp(id_doc, deve_avere_righe=True):
    """Legge l'ordine di spedizione; subito dopo un aggiornamento ESOLVER può restituirlo ancora
    vuoto (nessuna riga), quindi si riprova per qualche secondo."""
    for tentativo in range(6):
        dati = (es.servizio("ES_PSP/Leggi", {"IdDocumento": id_doc}, controlla_esito=False) or {}).get("Dati") or {}
        if dati.get("Righe") or not deve_avere_righe:
            return dati
        time.sleep(1 + tentativo)
    return dati


def attendi_spedito(id_doc, secondi=20):
    """True se entro qualche secondo l'ordine di spedizione risulta spedito (stato 4): ESOLVER aggiorna
    lo stato con un leggero ritardo rispetto alla creazione del DDT."""
    fine = time.monotonic() + secondi
    while True:
        try:
            if leggi_psp(id_doc).get("STATOSPEDIZIONE") == 4:
                return True
        except Exception:
            pass
        if time.monotonic() >= fine:
            return False
        time.sleep(2)


def numero_ddt(id_ddt):
    """Numero di registrazione del DDT; None se ES_DDV non riesce a restituirlo (va verificato in ESOLVER)."""
    if not id_ddt:
        return None
    try:
        r = es.servizio("ES_DDV/LeggiElenco", {"ElencoIdDocumento": str(id_ddt)}, controlla_esito=False)
        for d in r.get("Dati") or []:
            for k, v in d.items():
                if k.upper() == "NUMREGISTRAZ" and v:
                    return v
    except Exception:
        pass
    return None


# ---------------- ordini di spedizione da evadere ----------------
ordini, gia_fatti = [], []   # gia_fatti: righe del file con N. DDT già valorizzato
col_ddt = riga_excel = None
if da_excel:
    if not os.path.exists(file_ordini):
        raise FileNotFoundError(f"{nome_ordini}.xlsx non trovato nella cartella dati: "
                                "esegui prima \"2 - Genera Ordini di Spedizione\"")
    wb = load_workbook(file_ordini, read_only=True, data_only=True)
    try:
        ws = wb["Riepilogo"]
        intest = [str(c).strip() if c is not None else "" for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]
        col = {n: i for i, n in enumerate(intest) if n}
        if "Id documento" not in col:
            raise ValueError(f"{nome_ordini}.xlsx: nel foglio Riepilogo manca la colonna 'Id documento'")
        for n, r in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            if not r or r[col["Id documento"]] in (None, ""):
                continue
            o = {"id": int(r[col["Id documento"]]), "_riga_excel": n,
                 "num": r[col["N. ordine spedizione"]] if "N. ordine spedizione" in col else None,
                 "cliente": r[col["Cod. cliente"]] if "Cod. cliente" in col else None,
                 "ragsoc": r[col["Cliente"]] if "Cliente" in col else ""}
            ddt = r[col["N. DDT"]] if "N. DDT" in col and col["N. DDT"] < len(r) else None
            (gia_fatti if ddt not in (None, "") else ordini).append(o | ({"ddt": ddt} if ddt not in (None, "") else {}))
    finally:
        wb.close()
    print(f"{nome_ordini}.xlsx: {len(ordini)} ordini di spedizione da evadere"
          + (f", {len(gia_fatti)} già con DDT" if gia_fatti else ""))
else:
    ordini = [{"id": i, "num": None, "cliente": None, "ragsoc": ""} for i in id_forzati]

# ---------------- creazione dei DDT ----------------
creati, saltati = [], [{"id": o["id"], "num": o["num"], "cliente": o["cliente"], "ragsoc": o["ragsoc"],
                         "esito": "Saltato", "motivo": ("DDT già generato (numero da verificare in ESOLVER)"
                                                        if o["ddt"] == "da verificare" else f"DDT n. {o['ddt']} già generato")}
           for o in gia_fatti]
for o in ordini:
    try:
        psp = leggi_psp(o["id"])
    except Exception as e:
        saltati.append(o | {"esito": "Errore", "motivo": f"lettura ordine di spedizione: {testo_eccezione(e)}"})
        continue
    o["num"] = psp.get("NUMREGISTRAZ") or o["num"]
    o["cliente"] = psp.get("CODCLIFOR") or o["cliente"]
    o["ragsoc"] = o["ragsoc"] or psp.get("SPEDRAGSOC1", "")
    righe_psp = [r for r in psp.get("Righe", []) if r.get("TIPORIGA", 1) == 1]
    if not psp.get("IDDOCUMENTO"):
        saltati.append(o | {"esito": "Errore", "motivo": "ordine di spedizione non trovato"})
        continue
    if psp.get("STATOSPEDIZIONE") == 4:
        saltati.append(o | {"esito": "Saltato", "motivo": "ordine di spedizione già spedito"})
        continue
    if not righe_psp:
        saltati.append(o | {"esito": "Saltato", "motivo": "ordine di spedizione senza righe articolo"})
        continue
    if any(r.get("PRELIEVOCONFERMATO") != 1 for r in righe_psp):
        saltati.append(o | {"esito": "Saltato", "motivo": "prelievo non confermato"})
        continue

    # richiesta come nell'esempio collaudato (senza RestituisciDocumento)
    req = {"Parametri": {
        "CodTipoDoc": tipo_doc, "TipoAnagrafica": psp.get("TIPOANAGRAFICA") or 1, "CodCliFor": o["cliente"],
        "Righe": [{"CodArt": r["CODART"], "VarianteArt": r.get("VARIANTEART") or "", "GruppoDocRigaDaEvad": "PSP",
                   "RiferimRigaDaEvadere": f"{int(o['id']):09d}{int(r['IDRIGA']):04d}"} for r in righe_psp]}}
    avvisi = []
    try:
        res = es.servizio("ES_DDV/Crea", req, controlla_esito=False)
    except Exception as e:
        # ES_DDV può andare in errore (HTTP 500) DOPO aver salvato il DDT: se l'ordine di spedizione
        # diventa spedito, il DDT esiste; si registra come creato, con il numero da verificare
        if not attendi_spedito(o["id"]):
            saltati.append(o | {"esito": "Errore", "motivo": testo_eccezione(e)})
            print(f"Ordine di spedizione n. {o['num']}: ERRORE {saltati[-1]['motivo']}")
            continue
        res = {}
        avvisi.append(f"ESOLVER ha risposto con un errore ({testo_eccezione(e)}) ma ha creato il DDT "
                      "(l'ordine di spedizione risulta spedito): verificare il numero del DDT in ESOLVER")
    else:
        risp = res.get("Risposta") or {}
        if risp.get("Esito") == 2 or not res.get("IdDocumento"):
            saltati.append(o | {"esito": "Errore", "motivo": "; ".join(msg_errori(res) or ["errore senza messaggio"])})
            print(f"Ordine di spedizione n. {o['num']}: ERRORE {saltati[-1]['motivo']}")
            continue
        avvisi += msg_errori(res)
    doc = res.get("Documento") or {}
    num_ddt = doc.get("NumRegistraz") or doc.get("NUMREGISTRAZ") or numero_ddt(res.get("IdDocumento")) or "da verificare"
    attendi_spedito(o["id"], secondi=10)
    try:  # stato dell'ordine di spedizione dopo l'evasione
        stato_psp = STATI_SPEDIZIONE.get(leggi_psp(o["id"]).get("STATOSPEDIZIONE"), "?")
    except Exception:
        stato_psp = "?"
    creati.append({"num_ddt": num_ddt, "id_ddt": res.get("IdDocumento"), "tipo_doc": tipo_doc, "ordine": o,
                   "stato_psp": stato_psp, "avvisi": avvisi,
                   "righe": [{"riga": r["IDRIGA"], "art": r["CODART"], "var": r.get("VARIANTEART") or "",
                              "des": r.get("DESART", ""), "qta": float(r.get("QTAPRELEVATA") or r.get("QTADASPEDIRE") or 0)}
                             for r in righe_psp]})
    print(f"Ordine di spedizione n. {o['num']} ({o['ragsoc']}): DDT n. {num_ddt} (Id {res.get('IdDocumento') or '?'}), "
          f"righe {len(righe_psp)}, ordine di spedizione: {stato_psp}" + (f"  AVVISO: {avvisi[0]}" if avvisi else ""))

# ---------------- numero DDT nel file degli ordini di spedizione ----------------
avviso_marcatura = None
if da_excel and creati:
    try:
        shutil.copyfile(file_ordini, f"{nome_ordini}_prima_dei_DDT.xlsx")  # copia nella cartella di output
        wb = load_workbook(file_ordini)
        ws = wb["Riepilogo"]
        intest = [c.value for c in ws[1]]
        if "N. DDT" in intest:
            col_ddt = intest.index("N. DDT") + 1
        else:
            col_ddt = len(intest) + 1
            cella = ws.cell(row=1, column=col_ddt, value="N. DDT")
            cella.font = Font(bold=True, color="FFFFFF")
            cella.fill = PatternFill("solid", fgColor="1F4E78")
            ws.column_dimensions[get_column_letter(col_ddt)].width = 10
        for c in creati:
            ws.cell(row=c["ordine"]["_riga_excel"], column=col_ddt, value=c["num_ddt"])
        wb.save(file_ordini)
        print(f"Numeri DDT scritti in {nome_ordini}.xlsx")
    except Exception as e:
        avviso_marcatura = (f"DDT creati, ma non è stato possibile scrivere i numeri in {nome_ordini}.xlsx "
                            f"({type(e).__name__}: {e}). Gli ordini evasi risultano comunque spediti in ESOLVER.")
        print("ATTENZIONE: " + avviso_marcatura)


# ---------------- report Excel dei DDT generati ----------------
def scrivi_foglio(ws, intestazioni, righe_foglio, larghezze):
    ws.append(intestazioni)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E78")
    for r in righe_foglio:
        ws.append(r)
    for i, w in enumerate(larghezze, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for col, intest in enumerate(intestazioni, 1):
        fmt = "dd/mm/yyyy hh:mm" if intest == "Data creazione" else ("#,##0.###" if "Qtà" in intest else None)
        if fmt:
            for (cella,) in ws.iter_rows(min_row=2, min_col=col, max_col=col):
                cella.number_format = fmt
    ws.freeze_panes = "A2"
    if righe_foglio:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(intestazioni))}{len(righe_foglio) + 1}"


file_report = avviso_report = None
if creati or saltati:
    ora = datetime.now(ZoneInfo("Europe/Rome"))
    wb = Workbook()
    ws = wb.active
    ws.title = "Riepilogo"
    scrivi_foglio(ws, ["N. DDT", "Id DDT", "Tipo doc.", "Data creazione", "Cod. cliente", "Cliente",
                       "N. ordine spedizione", "Righe", "Qtà totale", "Stato ordine spedizione", "Avvisi ESOLVER"],
                  [[c["num_ddt"], c["id_ddt"], c["tipo_doc"], ora.replace(tzinfo=None), c["ordine"]["cliente"],
                    c["ordine"]["ragsoc"], c["ordine"]["num"], len(c["righe"]), sum(r["qta"] for r in c["righe"]),
                    c["stato_psp"], "; ".join(c["avvisi"])] for c in creati],
                  (9, 11, 9, 17, 13, 34, 20, 8, 12, 22, 60))
    scrivi_foglio(wb.create_sheet("Dettaglio righe"),
                  ["N. DDT", "Cod. cliente", "Cliente", "N. ordine spedizione", "Riga ord. sped.", "Articolo",
                   "Variante", "Descrizione", "Qtà"],
                  [[c["num_ddt"], c["ordine"]["cliente"], c["ordine"]["ragsoc"], c["ordine"]["num"], r["riga"],
                    r["art"], r["var"], r["des"], r["qta"]] for c in creati for r in c["righe"]],
                  (9, 13, 34, 20, 14, 18, 12, 45, 12))
    scrivi_foglio(wb.create_sheet("Non generati"),
                  ["N. ordine spedizione", "Id ordine spedizione", "Cod. cliente", "Cliente", "Esito", "Motivo"],
                  [[s.get("num"), s["id"], s.get("cliente"), s.get("ragsoc", ""), s["esito"], s["motivo"]] for s in saltati],
                  (20, 20, 13, 34, 10, 80))
    file_storico = f"{nome_report}_{ora:%Y%m%d_%H%M%S}.xlsx"
    wb.save(file_storico)
    try:
        shutil.copyfile(file_storico, os.path.join(cartella_dati, f"{nome_report}.xlsx"))
        file_report = f"{nome_report}.xlsx"
        print(f"Report: {file_report} nella cartella dati (copia storica: {file_storico})")
    except PermissionError:
        avviso_report = (f"{nome_report}.xlsx è aperto in Excel e non è stato aggiornato: "
                         f"il report di questa esecuzione è {file_storico} nella cartella di output.")
        print("ATTENZIONE: " + avviso_report)
else:
    print("Nessun ordine di spedizione da evadere: nessun DDT creato.")

for s in saltati:
    s.pop("_riga_excel", None)
risultato = {"creati": [{"num_ddt": c["num_ddt"], "id_ddt": c["id_ddt"], "ordine_spedizione": c["ordine"]["num"],
                         "cliente": c["ordine"]["cliente"], "righe": len(c["righe"]), "stato_ordine_spedizione": c["stato_psp"]}
                        for c in creati],
             "non_generati": saltati}
if file_report:
    risultato["apri_file"] = file_report  # il gestore programmi lo apre a fine esecuzione
avvisi = [a for a in (avviso_marcatura, avviso_report) if a]
if avvisi:
    risultato["avviso"] = " ".join(avvisi)
