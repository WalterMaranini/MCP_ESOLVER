import os, shutil
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

# MRP a primo livello (sola lettura verso ESOLVER):
#   fabbisogni   = righe aperte degli ordini di vendita (ORV), per data consegna
#   disponibilita' = giacenza di magazzino + approvvigionamenti gia' in corso (flussi attesi in carico)
#   proposte     = fabbisogno netto lotto per lotto, raggruppato per giorno o settimana,
#                  con data di rilascio = data fabbisogno - lead time
#   pegging      = per ogni riga d'ordine di vendita, da cosa e' coperta (giacenza, ordine in corso, proposta)

# ---------------- parametri ----------------
pref_art   = parametri.get("prefisso_articoli", "MCP_")
articoli   = [str(a).strip() for a in parametri.get("articoli", []) if str(a).strip()]   # [] = tutti; "ART" o "ART|VAR"
magazzini  = parametri.get("magazzini", [])                  # [] = giacenza di tutti i magazzini
lt_default = int(parametri.get("lead_time_giorni", 0) or 0)   # lead time se l'articolo non e' in lead_time_articoli
lt_art     = {str(k): int(v) for k, v in (parametri.get("lead_time_articoli") or {}).items()}
raggr      = str(parametri.get("raggruppamento", "settimana")).lower()   # "giorno" | "settimana"
incl_corso = bool(parametri.get("includi_approvvigionamenti_in_corso", True))
nome_base  = parametri.get("nome_file", "MRP")

oggi = datetime.now(ZoneInfo("Europe/Rome")).date()

def selezionato(art, var):
    if not articoli:
        return True
    for s in articoli:
        a, _, v = s.partition("|")
        if a.strip() == art and (not v.strip() or v.strip() == var):
            return True
    return False

# ---------------- dati ----------------
f_art = [filtro("CodArt", "inizia", pref_art)] if pref_art else []
giac = pd.DataFrame(es.report("GIACENZA_MCP", f_art, take=0)["result"])
flu  = pd.DataFrame(es.report("FLUSSIATTESI_MCP", f_art, take=0)["result"])
ana  = pd.DataFrame(es.report("ARTELENCO_MCP", f_art, take=0)["result"])
if giac.empty:
    giac = pd.DataFrame(columns=["CodArt", "VarianteArt", "CodMag", "DesArt", "QtaGiacUmMag"])
giac["VarianteArt"] = giac["VarianteArt"].fillna("")
flu["VarianteArt"] = flu["VarianteArt"].fillna("")
if magazzini:
    giac = giac[giac.CodMag.isin(magazzini)]

aperti = flu[(flu.FlussoSaldato == 0) & (flu.StatoFlussoAtteso != 4) & (flu.QtOrdImpUmMag > 0)].copy()
dom = aperti[aperti.GruppoDoc == "ORV"].copy()                                     # fabbisogni
sup = aperti[(aperti.TipoflussoAtteso == 0) & (aperti.GruppoDoc != "ORV")].copy()  # entrate attese
if not incl_corso:
    sup = sup.iloc[0:0]
if articoli:
    giac = giac[[selezionato(a, v) for a, v in zip(giac.CodArt, giac.VarianteArt)]]
    dom = dom[[selezionato(a, v) for a, v in zip(dom.CodArt, dom.VarianteArt)]].copy()
    sup = sup[[selezionato(a, v) for a, v in zip(sup.CodArt, sup.VarianteArt)]].copy()
if dom.empty:
    raise ValueError(f"Nessuna riga d'ordine di vendita aperta per gli articoli: {articoli or (pref_art or '') + '*'}")

# numero/data ordine di vendita
dv = pd.DataFrame(es.report("DOCVEN_MCP", f_art, take=0)["result"])
dv = dv[dv.FaseCommerciale == "ORDINE"][["IdDocumento", "IdRigaDoc", "NumRegistraz", "DataRegistraz"]] \
       .drop_duplicates(["IdDocumento", "IdRigaDoc"])
dom = dom.merge(dv, on=["IdDocumento", "IdRigaDoc"], how="left")

# anagrafica: descrizione, tipo articolo, UM, fornitore abituale
ana = ana.drop_duplicates("CodArt").set_index("CodArt") if not ana.empty else pd.DataFrame()
des_art = {**giac.drop_duplicates("CodArt").set_index("CodArt")["DesArt"].to_dict(),
           **(ana["DesArt"].to_dict() if len(ana) else {})}

def info_art(cod, campo, default=""):
    try:
        v = ana.at[cod, campo]
        return default if pd.isna(v) else v
    except (KeyError, ValueError):
        return default

def tipo_proposta(cod):
    t = str(info_art(cod, "DesTipoArt", "")).upper()
    return "Produzione" if ("FINITO" in t or "SEMILAV" in t) else "Acquisto"

def bucket(d):
    if raggr == "giorno":
        return d, d.strftime("%d/%m/%Y")
    lun = d - timedelta(days=d.weekday())
    y, w, _ = d.isocalendar()
    return lun, f"{y}-W{w:02d}"

dom["DataConsegna"] = pd.to_datetime(dom.DataConsegna).dt.date
dom["DataRegistraz"] = pd.to_datetime(dom.DataRegistraz).dt.date
sup["DataConsegna"] = pd.to_datetime(sup.DataConsegna).dt.date
dom = dom.sort_values(["CodArt", "VarianteArt", "DataConsegna", "DataRegistraz", "NumRegistraz", "IdRigaDoc"])

# ---------------- netting e pegging ----------------
giac_k = giac.groupby(["CodArt", "VarianteArt"])["QtaGiacUmMag"].sum().clip(lower=0).to_dict()
pegging, proposte_acc, corso_out = [], {}, []

for (art, var), dk in dom.groupby(["CodArt", "VarianteArt"], sort=True):
    # fonti di copertura in ordine di disponibilita': prima la giacenza, poi gli ordini in corso per data
    fonti = []
    if giac_k.get((art, var), 0) > 0:
        fonti.append({"tipo": "Giacenza", "rif": "Giacenza di magazzino", "data": None, "qta": giac_k[(art, var)]})
    for s in sup[(sup.CodArt == art) & (sup.VarianteArt == var)].sort_values("DataConsegna").itertuples():
        f = {"tipo": "Ordine in corso", "rif": f"{s.GruppoDoc} id {s.IdDocumento} riga {s.IdRigaDoc}",
             "data": s.DataConsegna, "qta": float(s.QtOrdImpUmMag), "iniz": float(s.QtOrdImpUmMag),
             "forn": str(s.CliForRagSoc1 or "").strip(), "gruppo": s.GruppoDoc, "id": s.IdDocumento, "riga": s.IdRigaDoc}
        fonti.append(f)
    lt = lt_art.get(art, lt_default)
    for r in dk.itertuples():
        resto = float(r.QtOrdImpUmMag)
        base = {"N. ordine vendita": r.NumRegistraz, "Data ordine": r.DataRegistraz, "Riga": r.IdRigaDoc,
                "Cod. cliente": r.CodCliFor, "Cliente": str(r.CliForRagSoc1 or "").strip(),
                "Articolo": art, "Variante": var, "Descrizione": des_art.get(art, ""),
                "Data consegna": r.DataConsegna, "Qtà riga": float(r.QtOrdImpUmMag)}
        for f in fonti:
            if resto <= 0:
                break
            if f["qta"] <= 0:
                continue
            q = min(resto, f["qta"]); f["qta"] -= q; resto -= q
            rit = (f["data"] - r.DataConsegna).days if f["data"] and f["data"] > r.DataConsegna else 0
            pegging.append({**base, "Qtà coperta": q, "Coperta da": f["tipo"], "Riferimento": f["rif"],
                            "Data disponibilità": f["data"] or oggi,
                            "Nota": f"Disponibile {rit} gg dopo la data consegna" if rit else ""})
        if resto > 0:
            lun, etich = bucket(r.DataConsegna)
            k = (art, var, lun)
            p = proposte_acc.setdefault(k, {"art": art, "var": var, "bucket": etich, "lun": lun,
                                            "data_fab": r.DataConsegna, "qta": 0.0, "righe": 0, "lt": lt, "peg": []})
            p["qta"] += resto; p["righe"] += 1
            p["data_fab"] = min(p["data_fab"], r.DataConsegna)
            p["peg"].append(len(pegging))
            pegging.append({**base, "Qtà coperta": resto, "Coperta da": "Proposta", "Riferimento": None,
                            "Data disponibilità": None, "Nota": ""})
    for f in fonti:
        if f["tipo"] == "Ordine in corso":
            corso_out.append({"Articolo": art, "Variante": var, "Descrizione": des_art.get(art, ""),
                              "Tipo doc.": f["gruppo"], "Id documento": f["id"], "Riga": f["riga"],
                              "Fornitore": f["forn"], "Data consegna": f["data"], "Qtà attesa": f["iniz"],
                              "Qtà impegnata": f["iniz"] - f["qta"], "Qtà libera": f["qta"]})

# ---------------- proposte ----------------
prop_rows = []
for i, p in enumerate(sorted(proposte_acc.values(), key=lambda x: (x["data_fab"], x["art"], x["var"])), 1):
    pid = f"P{i:04d}"
    rilascio = p["data_fab"] - timedelta(days=p["lt"])
    urg = rilascio < oggi
    cod_for = info_art(p["art"], "AcqCodForAbituale", 0)
    prop_rows.append({
        "Id proposta": pid, "Tipo proposta": tipo_proposta(p["art"]),
        "Articolo": p["art"], "Variante": p["var"], "Descrizione": des_art.get(p["art"], ""),
        "UM": info_art(p["art"], "MagUm", ""), "Periodo": p["bucket"],
        "Qtà proposta": p["qta"], "Data fabbisogno": p["data_fab"], "Lead time gg": p["lt"],
        "Data rilascio": max(rilascio, oggi), "Urgenza": "IN RITARDO" if urg else "",
        "Righe ordine coperte": p["righe"],
        "Fornitore abituale": (f"{cod_for} {str(info_art(p['art'], 'RagSocFornitoreAbit', '')).strip()}"
                               if cod_for else ""),
        "Costo standard": float(info_art(p["art"], "CostoStandard", 0) or 0),
    })
    prop_rows[-1]["Valore stimato"] = round(prop_rows[-1]["Costo standard"] * p["qta"], 2)
    for j in p["peg"]:
        pegging[j]["Riferimento"] = pid
        pegging[j]["Data disponibilità"] = p["data_fab"]
        if urg:
            pegging[j]["Nota"] = f"Proposta da rilasciare entro il {rilascio:%d/%m/%Y}: già in ritardo"

prop = pd.DataFrame(prop_rows, columns=["Id proposta", "Tipo proposta", "Articolo", "Variante", "Descrizione", "UM",
                                        "Periodo", "Qtà proposta", "Data fabbisogno", "Lead time gg", "Data rilascio",
                                        "Urgenza", "Righe ordine coperte", "Fornitore abituale", "Costo standard",
                                        "Valore stimato"])
peg = pd.DataFrame(pegging)
corso = pd.DataFrame(corso_out, columns=["Articolo", "Variante", "Descrizione", "Tipo doc.", "Id documento", "Riga",
                                         "Fornitore", "Data consegna", "Qtà attesa", "Qtà impegnata", "Qtà libera"])

# ---------------- sintesi per articolo ----------------
chiavi = sorted(set(map(tuple, dom[["CodArt", "VarianteArt"]].values)))   # solo articoli in ordine
sint_rows = []
for art, var in chiavi:
    pk = peg[(peg.Articolo == art) & (peg.Variante == var)] if len(peg) else peg
    cop = lambda t: float(pk.loc[pk["Coperta da"] == t, "Qtà coperta"].sum()) if len(pk) else 0.0
    ent = float(sup[(sup.CodArt == art) & (sup.VarianteArt == var)].QtOrdImpUmMag.sum())
    fab = float(dom[(dom.CodArt == art) & (dom.VarianteArt == var)].QtOrdImpUmMag.sum())
    g0 = float(giac_k.get((art, var), 0))
    scop = pk[pk["Coperta da"] == "Proposta"] if len(pk) else pk
    sint_rows.append({"Articolo": art, "Variante": var, "Descrizione": des_art.get(art, ""),
                      "Tipo proposta": tipo_proposta(art), "Giacenza": g0, "Ordini in corso": ent,
                      "Fabbisogno ordini vendita": fab, "Coperto da giacenza": cop("Giacenza"),
                      "Coperto da ordini in corso": cop("Ordine in corso"), "Da proporre": cop("Proposta"),
                      "Giacenza residua": g0 - cop("Giacenza"), "Ordini in corso liberi": ent - cop("Ordine in corso"),
                      "Prima data scoperta": scop["Data consegna"].min() if len(scop) else None,
                      "N. proposte": int(((prop.Articolo == art) & (prop.Variante == var)).sum())})
sint = pd.DataFrame(sint_rows)

# ---------------- disponibilita' proiettata per periodo ----------------
ev = []
for r in dom.itertuples():
    ev.append((r.CodArt, r.VarianteArt, bucket(r.DataConsegna), "Fabbisogno", float(r.QtOrdImpUmMag)))
for s in sup.itertuples():
    ev.append((s.CodArt, s.VarianteArt, bucket(s.DataConsegna), "Entrate attese", float(s.QtOrdImpUmMag)))
for p in proposte_acc.values():
    ev.append((p["art"], p["var"], bucket(p["data_fab"]), "Proposte", p["qta"]))
evd = pd.DataFrame([(a, v, b[0], b[1], t, q) for a, v, b, t, q in ev],
                   columns=["Articolo", "Variante", "Inizio", "Periodo", "Tipo", "Qta"])
proi = (evd.pivot_table(index=["Articolo", "Variante", "Inizio", "Periodo"], columns="Tipo", values="Qta",
                        aggfunc="sum", fill_value=0).reset_index())
proi.columns.name = None
for c in ("Fabbisogno", "Entrate attese", "Proposte"):
    if c not in proi:
        proi[c] = 0.0
proi = proi.sort_values(["Articolo", "Variante", "Inizio"])
proi.insert(4, "Giacenza iniziale", [giac_k.get((a, v), 0.0) if i == 0 else None for i, (a, v) in
            zip(proi.groupby(["Articolo", "Variante"]).cumcount(), zip(proi.Articolo, proi.Variante))])
proi["Netto senza proposte"] = (proi.groupby(["Articolo", "Variante"])["Entrate attese"].cumsum()
                                - proi.groupby(["Articolo", "Variante"])["Fabbisogno"].cumsum()
                                + proi.apply(lambda r: giac_k.get((r.Articolo, r.Variante), 0.0), axis=1))
proi["Disponibile proiettato"] = proi["Netto senza proposte"] + proi.groupby(["Articolo", "Variante"])["Proposte"].cumsum()
proi = proi[["Articolo", "Variante", "Periodo", "Inizio", "Giacenza iniziale", "Fabbisogno", "Entrate attese",
             "Proposte", "Netto senza proposte", "Disponibile proiettato"]]

# ---------------- Excel ----------------
ts = datetime.now(ZoneInfo("Europe/Rome"))
nome_file = f"{nome_base}_{ts:%Y%m%d_%H%M%S}.xlsx"
cartella_dati = os.environ.get("ESOLVER_CARTELLA_DATI") or "."
file_fisso = os.path.join(cartella_dati, f"{nome_base}.xlsx")
HDR = PatternFill("solid", fgColor="1F4E78"); HFONT = Font(bold=True, color="FFFFFF")
FILL_FONTE = {"Giacenza": "C6EFCE", "Ordine in corso": "DDEBF7", "Proposta": "FFEB9C"}
ROSSO = PatternFill("solid", fgColor="FFC7CE")

def formatta(ws, df, int_cols=(), num_cols=(), date_cols=(), filtro_auto=True):
    for c in range(1, len(df.columns) + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill, cell.font = HDR, HFONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for i, col in enumerate(df.columns, 1):
        L = get_column_letter(i)
        w = max([len(str(col))] + [len(str(v)) for v in df[col].head(500)]) + 2
        ws.column_dimensions[L].width = min(max(w, 9), 45)
        fmt = ("#,##0" if col in int_cols else "#,##0.00" if col in num_cols else
               "dd/mm/yyyy" if col in date_cols else None)
        if fmt:
            for row in ws.iter_rows(min_row=2, max_row=1 + len(df), min_col=i, max_col=i):
                row[0].number_format = fmt
    ws.freeze_panes = "A2"
    if filtro_auto and len(df.columns):
        ws.auto_filter.ref = f"A1:{get_column_letter(len(df.columns))}{1 + len(df)}"

info = pd.DataFrame([
    ("Generato il", ts.strftime("%d/%m/%Y %H:%M:%S")),
    ("Articoli", ", ".join(articoli) if articoli else f"{pref_art or ''}* (tutti)"),
    ("Magazzini giacenza", ", ".join(magazzini) if magazzini else "tutti"),
    ("Fabbisogni", "Righe aperte degli ordini di vendita (ORV): non saldate, non annullate, con residuo"),
    ("Disponibilità", "Giacenza attuale" + (" + approvvigionamenti in corso (flussi attesi in carico: ORA, ORL, ...)"
                                           if incl_corso else " (approvvigionamenti in corso esclusi)")),
    ("Livello", "Primo livello: nessuna esplosione della distinta base"),
    ("Lotto", f"Lotto per lotto, raggruppato per {raggr}"),
    ("Lead time", f"{lt_default} gg (predefinito)" + (f"; per articolo: {lt_art}" if lt_art else "")),
    ("Tipo proposta", "Produzione per prodotti finiti/semilavorati, Acquisto per gli altri articoli"),
    ("Pegging", "Le righe d'ordine sono coperte in ordine di data consegna: prima dalla giacenza, poi dagli ordini in corso, infine dalle proposte"),
    ("Righe ordine di vendita", len(dom)),
    ("Fabbisogno totale", float(dom.QtOrdImpUmMag.sum())),
    ("Coperto da giacenza", float(peg.loc[peg["Coperta da"] == "Giacenza", "Qtà coperta"].sum())),
    ("Coperto da ordini in corso", float(peg.loc[peg["Coperta da"] == "Ordine in corso", "Qtà coperta"].sum())),
    ("Da proporre", float(prop["Qtà proposta"].sum())),
    ("Proposte", len(prop)),
    ("Proposte in ritardo", int((prop.Urgenza == "IN RITARDO").sum())),
], columns=["Voce", "Valore"])

peg_cols = ["N. ordine vendita", "Data ordine", "Riga", "Cod. cliente", "Cliente", "Articolo", "Variante",
            "Descrizione", "Data consegna", "Qtà riga", "Qtà coperta", "Coperta da", "Riferimento",
            "Data disponibilità", "Nota"]
peg = peg[peg_cols]

with pd.ExcelWriter(nome_file, engine="openpyxl") as xw:
    prop.to_excel(xw, sheet_name="Proposte", index=False)
    peg.to_excel(xw, sheet_name="Pegging", index=False)
    sint.to_excel(xw, sheet_name="Sintesi articoli", index=False)
    proi.to_excel(xw, sheet_name="Disponibilità proiettata", index=False)
    corso.to_excel(xw, sheet_name="Ordini in corso", index=False)
    info.to_excel(xw, sheet_name="Info", index=False)
    wb = xw.book

    ws = wb["Proposte"]
    formatta(ws, prop, int_cols=("Qtà proposta", "Lead time gg", "Righe ordine coperte"),
             num_cols=("Costo standard", "Valore stimato"), date_cols=("Data fabbisogno", "Data rilascio"))
    c_urg = list(prop.columns).index("Urgenza")
    for row in ws.iter_rows(min_row=2, max_row=1 + len(prop)):
        if row[c_urg].value:
            row[c_urg].fill = ROSSO; row[c_urg].font = Font(bold=True, color="9C0006")

    ws = wb["Pegging"]
    formatta(ws, peg, int_cols=("Qtà riga", "Qtà coperta"), date_cols=("Data ordine", "Data consegna", "Data disponibilità"))
    c_fonte = peg_cols.index("Coperta da"); c_nota = peg_cols.index("Nota")
    for row in ws.iter_rows(min_row=2, max_row=1 + len(peg)):
        row[c_fonte].fill = PatternFill("solid", fgColor=FILL_FONTE.get(row[c_fonte].value, "FFFFFF"))
        if row[c_nota].value:
            row[c_nota].font = Font(color="9C0006")
    # collegamento dal pegging alla riga della proposta
    riga_prop = {pid: i + 2 for i, pid in enumerate(prop["Id proposta"])}
    c_rif = peg_cols.index("Riferimento")
    for row in ws.iter_rows(min_row=2, max_row=1 + len(peg)):
        cell = row[c_rif]
        if cell.value in riga_prop:
            cell.hyperlink = f"#'Proposte'!A{riga_prop[cell.value]}"
            cell.font = Font(color="0563C1", underline="single")

    ws = wb["Sintesi articoli"]
    formatta(ws, sint, int_cols=tuple(c for c in sint.columns if c not in
                                      ("Articolo", "Variante", "Descrizione", "Tipo proposta", "Prima data scoperta")),
             date_cols=("Prima data scoperta",))
    c_dp = list(sint.columns).index("Da proporre")
    for row in ws.iter_rows(min_row=2, max_row=1 + len(sint)):
        if row[c_dp].value and row[c_dp].value > 0:
            row[c_dp].fill = PatternFill("solid", fgColor="FFEB9C"); row[c_dp].font = Font(bold=True)

    ws = wb["Disponibilità proiettata"]
    formatta(ws, proi, int_cols=("Giacenza iniziale", "Fabbisogno", "Entrate attese", "Proposte",
                                 "Netto senza proposte", "Disponibile proiettato"), date_cols=("Inizio",))
    c_net = list(proi.columns).index("Netto senza proposte")
    for row in ws.iter_rows(min_row=2, max_row=1 + len(proi)):
        if row[c_net].value is not None and row[c_net].value < 0:
            row[c_net].font = Font(color="9C0006")

    ws = wb["Ordini in corso"]
    formatta(ws, corso, int_cols=("Qtà attesa", "Qtà impegnata", "Qtà libera"), date_cols=("Data consegna",))
    if corso.empty:
        ws["A2"] = "Nessun approvvigionamento in corso per gli articoli analizzati"

    ws = wb["Info"]; formatta(ws, info, filtro_auto=False); ws.column_dimensions["B"].width = 110

if os.path.exists(file_fisso):
    shutil.copyfile(file_fisso, f"{nome_base}_precedente.xlsx")
try:
    shutil.copyfile(nome_file, file_fisso)
except PermissionError:
    raise RuntimeError(f"{nome_base}.xlsx è aperto in Excel: chiudilo e rilancia l'MRP")

print(info.to_string(index=False))
print(f"\nFile: {nome_base}.xlsx nella cartella dati (copia storica: {nome_file})")
risultato = {"file": f"{nome_base}.xlsx (cartella dati)", "copia_storica": nome_file,
             "apri_file": f"{nome_base}.xlsx",
             "proposte": len(prop), "proposte_in_ritardo": int((prop.Urgenza == "IN RITARDO").sum()),
             "qta_da_proporre": float(prop["Qtà proposta"].sum()), "righe_pegging": len(peg)}
