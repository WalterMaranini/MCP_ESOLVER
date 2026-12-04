import os, re, shutil
from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.formatting.rule import FormulaRule

# ---------------- parametri ----------------
pref_art  = parametri.get("prefisso_articoli", "MCP_")
# articoli da mettere a piano: [] = tutti quelli con il prefisso.
# Ogni voce e' "CODART" (tutte le varianti) oppure "CODART|VARIANTE" (solo quella variante).
articoli  = [str(a).strip() for a in parametri.get("articoli", []) if str(a).strip()]
magazzini = parametri.get("magazzini", [])          # [] = giacenza di tutti i magazzini
nome_base = parametri.get("nome_file", "PianoDiSpedizione")
solo_elenco = bool(parametri.get("solo_elenco_articoli", False))  # True = restituisce solo l'elenco articoli selezionabili

# ---------------- dati ----------------
giac = pd.DataFrame(es.report("GIACENZA_MCP", [filtro("CodArt", "inizia", pref_art)], take=0)["result"])
flu  = pd.DataFrame(es.report("FLUSSIATTESI_MCP", [filtro("CodArt", "inizia", pref_art)], take=0)["result"])
giac["VarianteArt"] = giac["VarianteArt"].fillna("")
flu["VarianteArt"]  = flu["VarianteArt"].fillna("")

# solo impegni cliente aperti (ordini di vendita, non saldati, non annullati, con residuo)
flu = flu[(flu.GruppoDoc == "ORV") & (flu.FlussoSaldato == 0) & (flu.StatoFlussoAtteso != 4)
          & (flu.QtOrdImpUmMag > 0)].copy()

if solo_elenco:
    # elenco per l'interfaccia di scelta: articolo/variante con giacenza e fabbisogno aperto
    g = giac.groupby(["CodArt", "VarianteArt"]).agg(DesArt=("DesArt", "first"), Giacenza=("QtaGiacUmMag", "sum")).reset_index()
    f = flu.groupby(["CodArt", "VarianteArt"]).agg(RigheAperte=("IdRigaDoc", "size"), Richiesto=("QtOrdImpUmMag", "sum")).reset_index()
    el = g.merge(f, on=["CodArt", "VarianteArt"], how="outer").fillna({"Giacenza": 0, "RigheAperte": 0, "Richiesto": 0, "DesArt": ""})
    risultato = {"articoli": el.sort_values(["CodArt", "VarianteArt"]).to_dict("records")}
    print(el.to_string(index=False))
else:
    def selezionato(art, var):
        if not articoli:
            return True
        for s in articoli:
            a, _, v = s.partition("|")
            if a.strip() == art and (not v.strip() or v.strip() == var):
                return True
        return False

    if articoli:
        giac = giac[[selezionato(a, v) for a, v in zip(giac.CodArt, giac.VarianteArt)]]
        flu  = flu[[selezionato(a, v) for a, v in zip(flu.CodArt, flu.VarianteArt)]].copy()
    if magazzini:
        giac = giac[giac.CodMag.isin(magazzini)]
    if flu.empty:
        raise ValueError(f"Nessuna riga d'ordine aperta per gli articoli selezionati: {articoli or pref_art + '*'}")

    dv = pd.DataFrame(es.report("DOCVEN_MCP", [filtro("CodArt", "inizia", pref_art)], take=0)["result"])
    # dati documento: numero/data ordine, prezzo, descrizione
    dv = dv[dv.FaseCommerciale == "ORDINE"][["IdDocumento", "IdRigaDoc", "NumRegistraz", "DataRegistraz",
                                              "UdcPrezzo", "DesArt"]].drop_duplicates(["IdDocumento", "IdRigaDoc"])
    flu = flu.merge(dv, on=["IdDocumento", "IdRigaDoc"], how="left")
    des_art = giac.drop_duplicates("CodArt").set_index("CodArt")["DesArt"].to_dict()
    flu["DesArt"] = flu["DesArt"].fillna(flu.CodArt.map(des_art))
    flu["Cliente"] = flu.CliForRagSoc1.str.strip()

    # ---------------- giacenza disponibile per articolo/variante ----------------
    disp_ini = giac.groupby(["CodArt", "VarianteArt"])["QtaGiacUmMag"].sum().clip(lower=0)
    disp = disp_ini.to_dict()

    # ---------------- assegnazione per data consegna ----------------
    flu["DataConsegna"] = pd.to_datetime(flu.DataConsegna)
    flu = flu.sort_values(["DataConsegna", "DataRegistraz", "NumRegistraz", "IdRigaDoc"]).reset_index(drop=True)
    assegnate = []
    for r in flu.itertuples():
        k = (r.CodArt, r.VarianteArt)
        q = min(r.QtOrdImpUmMag, disp.get(k, 0))
        disp[k] = disp.get(k, 0) - q
        assegnate.append(q)
    flu["QtaAssegnata"] = assegnate
    flu["QtaMancante"] = flu.QtOrdImpUmMag - flu.QtaAssegnata
    flu["Stato"] = flu.apply(lambda r: "Completa" if r.QtaMancante == 0 else ("Parziale" if r.QtaAssegnata > 0 else "Non assegnata"), axis=1)
    flu["ValoreAssegnato"] = (flu.QtaAssegnata * flu.UdcPrezzo.fillna(0)).round(2)
    iso = flu.DataConsegna.dt.isocalendar()
    flu["Settimana"] = iso.year.astype(str) + "-W" + iso.week.astype(str).str.zfill(2)
    flu["LunediSett"] = (flu.DataConsegna - pd.to_timedelta(flu.DataConsegna.dt.day_of_week, unit="D")).dt.date
    flu["DataConsegna"] = flu.DataConsegna.dt.date
    flu["DataRegistraz"] = pd.to_datetime(flu.DataRegistraz).dt.date

    # ---------------- tabelle ----------------
    sint = (flu.groupby(["CodCliFor", "Cliente", "Settimana", "LunediSett"])
            .agg(Righe=("IdRigaDoc", "size"), RigheAssegnate=("QtaAssegnata", lambda s: int((s > 0).sum())),
                 QtaRichiesta=("QtOrdImpUmMag", "sum"), QtaAssegnata=("QtaAssegnata", "sum"),
                 QtaMancante=("QtaMancante", "sum"), ValoreAssegnato=("ValoreAssegnato", "sum"))
            .reset_index())
    sint["Copertura"] = (sint.QtaAssegnata / sint.QtaRichiesta).round(4)
    sint = sint.rename(columns={"CodCliFor": "Cod. cliente", "LunediSett": "Lunedì settimana",
                                "RigheAssegnate": "Righe assegnate", "QtaRichiesta": "Qtà richiesta",
                                "QtaAssegnata": "Qtà assegnata", "QtaMancante": "Qtà mancante",
                                "ValoreAssegnato": "Valore assegnato", "Copertura": "% copertura"})

    ass = flu[flu.QtaAssegnata > 0]
    if len(ass):
        pivot = ass.pivot_table(index=["CodCliFor", "Cliente"], columns="Settimana", values="QtaAssegnata",
                                aggfunc="sum", fill_value=0)
        pivot["TOTALE"] = pivot.sum(axis=1)
        pivot.loc[("", "TOTALE"), :] = pivot.sum()
        pivot = pivot.reset_index().rename(columns={"CodCliFor": "Cod. cliente"})
        pivot.columns.name = None
    else:
        pivot = pd.DataFrame({"Messaggio": ["Nessuna assegnazione: giacenza non disponibile"]})

    giac_out = disp_ini.reset_index().rename(columns={"QtaGiacUmMag": "Giacenza iniziale"})
    asg_art = flu.groupby(["CodArt", "VarianteArt"]).agg(Richiesto=("QtOrdImpUmMag", "sum"), Assegnato=("QtaAssegnata", "sum")).reset_index()
    giac_out = giac_out.merge(asg_art, on=["CodArt", "VarianteArt"], how="outer").fillna(0)
    giac_out["Giacenza residua"] = giac_out["Giacenza iniziale"] - giac_out["Assegnato"]
    giac_out["Fabbisogno scoperto"] = giac_out["Richiesto"] - giac_out["Assegnato"]
    giac_out.insert(2, "Descrizione", giac_out.CodArt.map(des_art))
    giac_out = giac_out.rename(columns={"CodArt": "Articolo", "VarianteArt": "Variante"})
    giac_mag = giac[["CodArt", "VarianteArt", "CodMag", "DesMagazzino", "QtaGiacUmMag"]].rename(
        columns={"CodArt": "Articolo", "VarianteArt": "Variante", "CodMag": "Magazzino",
                 "DesMagazzino": "Descrizione magazzino", "QtaGiacUmMag": "Giacenza"})

    det_cols = {"NumRegistraz": "N. ordine", "DataRegistraz": "Data ordine", "IdRigaDoc": "Riga",
                "CodArt": "Articolo", "VarianteArt": "Variante", "DesArt": "Descrizione",
                "DataConsegna": "Data consegna", "Settimana": "Settimana", "QtOrdImpUmMag": "Qtà richiesta",
                "QtaAssegnata": "Qtà assegnata", "QtaMancante": "Qtà mancante", "Stato": "Stato",
                "UdcPrezzo": "Prezzo", "ValoreAssegnato": "Valore assegnato", "IdDocumento": "Id documento"}

    # ---------------- Excel ----------------
    ts = datetime.now(ZoneInfo("Europe/Rome"))
    # il piano si genera nella cartella di output (resta come storico) e si copia con nome FISSO
    # nella cartella dati condivisa, dove lo legge ConfermaSpedizioni
    nome_file = f"{nome_base}_{ts:%Y%m%d_%H%M%S}.xlsx"
    cartella_dati = os.environ.get("ESOLVER_CARTELLA_DATI") or "."
    file_fisso = os.path.join(cartella_dati, f"{nome_base}.xlsx")
    HDR = PatternFill("solid", fgColor="1F4E78"); HFONT = Font(bold=True, color="FFFFFF")
    FILL = {"Completa": "C6EFCE", "Parziale": "FFEB9C", "Non assegnata": "FFC7CE"}

    def formatta(ws, df, start_row=1, num_cols=(), int_cols=(), pct_cols=(), date_cols=(), filtro_auto=True):
        for c in range(1, len(df.columns) + 1):
            cell = ws.cell(row=start_row, column=c)
            cell.fill, cell.font = HDR, HFONT
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        for i, col in enumerate(df.columns, 1):
            L = get_column_letter(i)
            w = max([len(str(col))] + [len(str(v)) for v in df[col].head(500)]) + 2
            ws.column_dimensions[L].width = min(max(w, 9), 45)
            fmt = ("#,##0.00" if col in num_cols else "#,##0" if col in int_cols else
                   "0.0%" if col in pct_cols else "dd/mm/yyyy" if col in date_cols else None)
            if fmt:
                for row in ws.iter_rows(min_row=start_row + 1, max_row=start_row + len(df), min_col=i, max_col=i):
                    row[0].number_format = fmt
        ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
        if filtro_auto:
            ws.auto_filter.ref = f"A{start_row}:{get_column_letter(len(df.columns))}{start_row + len(df)}"

    def nome_foglio(cod, rag, usati):
        base = re.sub(r"[\[\]\*\?/\\:]", "", f"{cod} {rag}")[:31].strip()
        n, i = base, 2
        while n in usati:
            n = f"{base[:28]}_{i}"; i += 1
        usati.add(n); return n

    info = pd.DataFrame([
        ("Generato il", ts.strftime("%d/%m/%Y %H:%M:%S")),
        ("Articoli", ", ".join(articoli) if articoli else f"{pref_art}* (tutti)"),
        ("Magazzini giacenza", ", ".join(magazzini) if magazzini else "tutti"),
        ("Criterio", "Giacenza fisica assegnata alle righe d'ordine aperte in ordine di data consegna (a parità: data/numero ordine, riga)"),
        ("Righe ordine elaborate", len(flu)),
        ("Righe completamente assegnate", int((flu.Stato == "Completa").sum())),
        ("Righe parzialmente assegnate", int((flu.Stato == "Parziale").sum())),
        ("Righe non assegnate", int((flu.Stato == "Non assegnata").sum())),
        ("Qtà richiesta totale", float(flu.QtOrdImpUmMag.sum())),
        ("Qtà assegnata totale", float(flu.QtaAssegnata.sum())),
        ("Valore assegnato totale", round(float(flu.ValoreAssegnato.sum()), 2)),
    ], columns=["Voce", "Valore"])

    usati = {"Sintesi", "Pivot settimane", "Giacenze", "Info"}
    clienti_fogli = []
    with pd.ExcelWriter(nome_file, engine="openpyxl") as xw:
        sint.to_excel(xw, sheet_name="Sintesi", index=False)
        pivot.to_excel(xw, sheet_name="Pivot settimane", index=False)
        giac_out.to_excel(xw, sheet_name="Giacenze", index=False)
        giac_mag.to_excel(xw, sheet_name="Giacenze", index=False, startrow=len(giac_out) + 3)
        for (cod, rag), dfc in flu.groupby(["CodCliFor", "Cliente"]):
            d = dfc[list(det_cols)].rename(columns=det_cols)
            d.insert(0, "Confermato", "No")      # colonna di conferma, default = No
            sh = nome_foglio(cod, rag, usati)
            d.to_excel(xw, sheet_name=sh, index=False, startrow=3)
            clienti_fogli.append((sh, cod, rag, d))
        info.to_excel(xw, sheet_name="Info", index=False)

        wb = xw.book
        ws = wb["Sintesi"]
        formatta(ws, sint, int_cols=("Righe", "Righe assegnate", "Qtà richiesta", "Qtà assegnata", "Qtà mancante"),
                 num_cols=("Valore assegnato",), pct_cols=("% copertura",), date_cols=("Lunedì settimana",))
        ws = wb["Pivot settimane"]
        formatta(ws, pivot, int_cols=tuple(c for c in pivot.columns if c not in ("Cod. cliente", "Cliente")), filtro_auto=False)
        ws.column_dimensions["B"].width = 40
        for c in ws[ws.max_row]: c.font = Font(bold=True)
        ws = wb["Giacenze"]
        formatta(ws, giac_out, int_cols=("Giacenza iniziale", "Richiesto", "Assegnato", "Giacenza residua", "Fabbisogno scoperto"), filtro_auto=False)
        r0 = len(giac_out) + 4
        for c in range(1, len(giac_mag.columns) + 1):
            ws.cell(row=r0, column=c).fill = HDR; ws.cell(row=r0, column=c).font = HFONT
        ws.cell(row=r0 - 1, column=1, value="Dettaglio giacenza per magazzino").font = Font(bold=True)
        ws = wb["Info"]; formatta(ws, info, filtro_auto=False); ws.column_dimensions["B"].width = 100

        for sh, cod, rag, d in clienti_fogli:
            ws = wb[sh]
            stato_col = list(d.columns).index("Stato")
            ultima = 4 + len(d)
            ws["A1"] = f"Piano di spedizione - {cod} {rag}"; ws["A1"].font = Font(bold=True, size=14)
            ws["A2"] = (f"Righe: {len(d)}  |  Richiesto: {d['Qtà richiesta'].sum():,.0f}  |  "
                        f"Assegnato: {d['Qtà assegnata'].sum():,.0f}  |  Valore assegnato: € {d['Valore assegnato'].sum():,.2f}")
            formatta(ws, d, start_row=4, int_cols=("Qtà richiesta", "Qtà assegnata", "Qtà mancante"),
                     num_cols=("Prezzo", "Valore assegnato"), date_cols=("Data ordine", "Data consegna"))
            for row in ws.iter_rows(min_row=5, max_row=ultima):
                row[stato_col].fill = PatternFill("solid", fgColor=FILL[row[stato_col].value])
                row[0].alignment = Alignment(horizontal="center")
            # [Confermato]: elenco a discesa Sì/No (default No), verde quando confermato
            ws.column_dimensions["A"].width = 13
            val = DataValidation(type="list", formula1='"Sì,No"', allow_blank=False, showDropDown=False,
                                 showErrorMessage=True, errorTitle="Confermato", error="Scegliere Sì oppure No")
            ws.add_data_validation(val)
            val.add(f"A5:A{ultima}")
            ws.conditional_formatting.add(f"A5:A{ultima}", FormulaRule(formula=['$A5="Sì"'],
                                          fill=PatternFill("solid", fgColor="92D050"), font=Font(bold=True)))
            ws["H2"] = "Righe confermate:"; ws["H2"].font = Font(bold=True)
            ws["I2"] = f'=COUNTIF(A5:A{ultima},"Sì")'; ws["I2"].font = Font(bold=True)

    # il piano precedente (con le eventuali conferme) resta come copia nella cartella di output
    if os.path.exists(file_fisso):
        shutil.copyfile(file_fisso, f"{nome_base}_precedente.xlsx")
    try:
        shutil.copyfile(nome_file, file_fisso)
    except PermissionError:
        raise RuntimeError(f"{nome_base}.xlsx è aperto in Excel: chiudilo e rilancia il piano di spedizione")

    print(info.to_string(index=False))
    print(f"\nPiano da confermare: {nome_base}.xlsx nella cartella dati (copia storica: {nome_file})")
    risultato = {"file": f"{nome_base}.xlsx (cartella dati)", "copia_storica": nome_file,
                 "apri_file": f"{nome_base}.xlsx",  # il gestore programmi lo apre a fine esecuzione
                 "articoli": articoli or "tutti",
                 "fogli": ["Sintesi", "Pivot settimane", "Giacenze"] + [c[0] for c in clienti_fogli] + ["Info"]}
