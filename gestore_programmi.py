"""
Gestore dei programmi ESOLVER salvati con `salva_programma`.

Mostra l'elenco dei programmi della cartella `programmi/` (o di ESOLVER_PROGRAMMI), con descrizione
e parametri, e permette di eseguirli con i parametri predefiniti o modificati. L'esecuzione usa
lo stesso motore del server MCP (`riesegui_programma`): stesso .env, stesso token, stessa cartella
di output, stessi limiti di tempo.

Uso
  python gestore_programmi.py                                   # finestra grafica
  python gestore_programmi.py --elenco [testo]                  # elenco a riga di comando
  python gestore_programmi.py --esegui NOME [--parametri JSON]  # esecuzione a riga di comando
        [--gruppo XX] [--anno 2026] [--timeout 300]

Se un programma restituisce "apri_file" nel dict `risultato` (nome di un file della cartella dati),
la finestra lo apre a fine esecuzione con il programma predefinito di Windows.

Va tenuto nella stessa cartella di esolver_mcp_server.py.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading
from pathlib import Path


def _prepara_eseguibile() -> None:
    """Nell'eseguibile (PyInstaller) i file del server non sono accanto al codice: si usano quelli
    della cartella dell'.exe (o di ESOLVER_HOME), che deve essere la cartella di esolver_mcp_server.py."""
    if sys.stdout is None:  # eseguibile senza console: print() non deve fallire
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if not getattr(sys, "frozen", False):
        return
    base = Path(os.environ.get("ESOLVER_HOME") or Path(sys.executable).resolve().parent)
    file_env = Path(os.environ.get("ESOLVER_ENV_FILE", base / ".env"))
    os.environ["ESOLVER_ENV_FILE"] = str(file_env)
    if file_env.exists():  # prima il .env, così i suoi valori prevalgono sui percorsi predefiniti
        for riga in file_env.read_text(encoding="utf-8").splitlines():
            riga = riga.strip()
            if riga and not riga.startswith("#") and "=" in riga:
                k, v = riga.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    os.environ.setdefault("ESOLVER_PROGRAMMI", str(base / "programmi"))
    os.environ.setdefault("ESOLVER_SWAGGER", str(base / "esolver_swagger.json"))
    os.environ.setdefault("ESOLVER_ESEMPI", str(base / "esempi"))
    os.environ.setdefault("ESOLVER_CARTELLA_DATI", str(base / "dati"))
    # senza Docker il codice gira col Python del progetto, non con l'.exe
    python_venv = base / ".venv" / "Scripts" / "python.exe"
    os.environ.setdefault("ESOLVER_PYTHON", str(python_venv if python_venv.exists() else "python"))
    if os.name == "nt":  # niente finestre nere quando partono docker.exe o python.exe
        import subprocess
        originale = asyncio.create_subprocess_exec

        def senza_finestra(*args, **kwargs):
            kwargs.setdefault("creationflags", subprocess.CREATE_NO_WINDOW)
            return originale(*args, **kwargs)

        asyncio.create_subprocess_exec = senza_finestra


_prepara_eseguibile()
sys.path.insert(0, str(Path(__file__).resolve().parent))
import esolver_mcp_server as srv  # noqa: E402  (carica anche il .env)


# ------------------------------------------------------------ funzioni comuni
def elenco(testo: str = "") -> list[dict]:
    """Programmi salvati con parametri predefiniti, parametri letti dal codice e obbligatori."""
    return srv._elenco_programmi(testo, completo=True)


def esegui(nome: str, parametri: dict | None = None, gruppo: str | None = None,
           anno: int | None = None, timeout: int | None = None) -> dict:
    """Esegue un programma salvato come `riesegui_programma` del server MCP."""
    prog = srv._programmi().get(nome.strip().lower())
    if not prog:
        return {"ok": False, "errore": f"nessun programma di nome '{nome}'"}
    codice = Path(prog["file"]).read_text(encoding="utf-8-sig")
    valori = {**(prog.get("parametri") or {}), **(parametri or {})}
    esito = asyncio.run(srv._esegui(codice, gruppo or prog.get("gruppo"), anno or prog.get("anno"),
                                    timeout or prog.get("timeout_secondi"), valori))
    return {"programma": prog["nome"], "parametri_usati": valori, **esito}


def testo_esito(esito: dict) -> str:
    """Esito leggibile: stato, errore, stdout, risultato e file prodotti."""
    righe = []
    stato = "OK" if esito.get("ok") else "ERRORE"
    righe.append(f"Esito: {stato}   durata: {esito.get('durata_secondi', '?')} s")
    if esito.get("errore"):
        righe.append(f"Errore: {esito['errore']}")
    if esito.get("dettaglio"):
        righe.append(f"Dettaglio: {esito['dettaglio']}")
    if esito.get("traceback"):
        righe += ["", "--- traceback ---", esito["traceback"].rstrip()]
    if esito.get("stdout"):
        righe += ["", "--- output ---", esito["stdout"].rstrip()]
    if esito.get("stderr"):
        righe += ["", "--- stderr ---", esito["stderr"].rstrip()]
    if "risultato" in esito:
        righe += ["", "--- risultato ---",
                  json.dumps(esito["risultato"], ensure_ascii=False, indent=2, default=str)]
    if esito.get("avviso"):
        righe += ["", f"Avviso: {esito['avviso']}"]
    if esito.get("file"):
        righe += ["", f"--- file prodotti in {esito.get('cartella_output')} ---"]
        righe += [f"{f['nome']}  ({f['dimensione_byte']:,} byte)" for f in esito["file"]]
    return "\n".join(righe)


# ------------------------------------------------------------- riga di comando
def main_cli(a: argparse.Namespace) -> int:
    for flusso in (sys.stdout, sys.stderr):  # accenti corretti anche nella console di Windows
        try:
            flusso.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    if a.elenco is not None:
        for p in elenco(a.elenco):
            print(f"\n== {p['nome']}  (aggiornato {p.get('aggiornato') or '-'})")
            if p["descrizione"]:
                print(f"   {p['descrizione']}")
            print(f"   parametri: {json.dumps(p['parametri_predefiniti'], ensure_ascii=False)}")
            if p["parametri_obbligatori"]:
                print(f"   obbligatori: {', '.join(p['parametri_obbligatori'])}")
        return 0
    try:
        parametri = json.loads(a.parametri) if a.parametri else {}
    except ValueError as e:
        print(f"--parametri non è un JSON valido: {e}", file=sys.stderr)
        return 2
    esito = esegui(a.esegui, parametri, a.gruppo, a.anno, a.timeout)
    print(testo_esito(esito))
    return 0 if esito.get("ok") else 1


# ---------------------------------------------------------- finestra grafica
def elimina_programma(nome: str) -> Path:
    """Toglie un programma dall'elenco spostando .py e .json in programmi/_eliminati
    (con data e ora nel nome): si può recuperare rimettendo i file nella cartella programmi."""
    prog = srv._programmi().get(nome.strip().lower())
    if not prog:
        raise FileNotFoundError(f"nessun programma di nome '{nome}'")
    import shutil
    from datetime import datetime
    f_py = Path(prog["file"])
    cestino = f_py.parent / "_eliminati"
    cestino.mkdir(exist_ok=True)
    suffisso = datetime.now().strftime("%Y%m%d_%H%M%S")
    for f in (f_py, f_py.with_suffix(".json")):
        if f.exists():
            shutil.move(str(f), str(cestino / f"{f.stem}__{suffisso}{f.suffix}"))
    return cestino


def main_gui() -> None:
    import time
    import tkinter as tk
    from tkinter import font as tkfont, messagebox, ttk
    from tkinter.scrolledtext import ScrolledText

    # ----------------------------------------------------- colori stile ESOLVER
    BIANCO = "#FFFFFF"
    RIBBON = "#F5F6F7"          # sfondo della ribbon
    BORDO = "#D5DFE5"           # bordi e separatori
    TAB_SEL = "#DCE6F4"         # scheda selezionata
    BLU = "#2B579A"             # testo scheda / titoli
    SOPRA, PREMUTO = "#E5F1FB", "#CCE4F7"
    GRIGIO_TESTO = "#6D6D6D"
    INTEST = "#F0F0F0"          # intestazioni di griglia
    SEL_RIGA = "#CCE8FF"
    FONT = ("Segoe UI", 9)

    root = tk.Tk()
    root.title(f"Programmi personalizzati - Gruppo: {os.environ.get('ESOLVER_GRUPPO', 'WM')}")
    root.geometry("1100x520")
    root.minsize(720, 320)
    root.configure(bg=BIANCO)
    stile = ttk.Style()
    stile.theme_use("clam")
    stile.configure(".", font=FONT, background=BIANCO)
    stile.configure("Griglia.Treeview", rowheight=19, font=FONT, background=BIANCO, fieldbackground=BIANCO,
                    bordercolor=BORDO, borderwidth=1)
    stile.map("Griglia.Treeview", background=[("selected", SEL_RIGA)], foreground=[("selected", "black")])
    stile.configure("Griglia.Treeview.Heading", font=FONT, background=INTEST, foreground="black",
                    bordercolor="#C8C8C8", relief="flat", padding=(4, 3))
    stile.map("Griglia.Treeview.Heading", background=[("active", "#E3E3E3")])
    stile.configure("TEntry", fieldbackground=BIANCO, bordercolor="#ABADB3", padding=2)
    stile.configure("TButton", background="#E1E1E1", bordercolor="#ADADAD", padding=(10, 1))
    stile.map("TButton", background=[("active", SOPRA)])
    stile.configure("Vertical.TScrollbar", background="#E8E8E8", troughcolor="#F4F4F4", bordercolor="#E8E8E8",
                    arrowcolor="#606060")
    stile.configure("TProgressbar", background="#06B025", troughcolor="#E6E6E6", bordercolor="#BCBCBC")

    stato = {"programmi": [], "in_corso": False}
    font_icone = "Segoe MDL2 Assets" if "Segoe MDL2 Assets" in tkfont.families() else None

    # ------------------------------------------------------------ schede
    schede = tk.Frame(root, bg=BIANCO)
    schede.pack(fill="x")
    tk.Label(schede, text="AZIONI", bg=TAB_SEL, fg=BLU, font=FONT, padx=14, pady=4,
             highlightthickness=1, highlightbackground="#A9C1E3").pack(side="left", padx=(14, 0), pady=(6, 0))

    # ------------------------------------------------------------ ribbon
    class PulsanteRibbon(tk.Frame):
        """Pulsante grande da ribbon ESOLVER: icona colorata sopra, testo (e tasto) sotto."""

        def __init__(self, padre, icona_mdl2, icona_riserva, colore, testo, comando):
            super().__init__(padre, bg=RIBBON, padx=6, pady=2, cursor="hand2",
                             highlightthickness=1, highlightbackground=RIBBON)
            self.comando, self.attivo, self.colore = comando, True, colore
            self.icona = tk.Label(self, text=icona_mdl2 if font_icone else icona_riserva, bg=RIBBON,
                                  fg=colore, font=(font_icone or "Segoe UI Symbol", 20))
            self.testo = tk.Label(self, text=testo, bg=RIBBON, font=FONT, justify="center")
            self.icona.pack(pady=(2, 0))
            self.testo.pack()
            for w in (self, self.icona, self.testo):
                w.bind("<Enter>", lambda e: self._colore(SOPRA, "#A9C9E8"))
                w.bind("<Leave>", lambda e: self._colore(RIBBON, RIBBON))
                w.bind("<ButtonPress-1>", lambda e: self._colore(PREMUTO, "#7DA2CE"))
                w.bind("<ButtonRelease-1>", self._clic)

        def _colore(self, c, bordo):
            if self.attivo:
                for w in (self, self.icona, self.testo):
                    w.configure(bg=c)
                self.configure(highlightbackground=bordo)

        def _clic(self, e):
            self._colore(SOPRA, "#A9C9E8")
            if self.attivo:
                self.comando()

        def abilita(self, si: bool):
            self.attivo = si
            for w in (self, self.icona, self.testo):
                w.configure(bg=RIBBON)
            self.configure(highlightbackground=RIBBON, cursor="hand2" if si else "arrow")
            self.icona.configure(fg=self.colore if si else "#BDBDBD")
            self.testo.configure(fg="black" if si else "#A0A0A0")

    ribbon = tk.Frame(root, bg=RIBBON, highlightthickness=1, highlightbackground=BORDO)
    ribbon.pack(fill="x")

    def gruppo_ribbon(titolo):
        g = tk.Frame(ribbon, bg=RIBBON)
        g.pack(side="left", padx=(6, 0), pady=(4, 0), fill="y")
        comandi = tk.Frame(g, bg=RIBBON)
        comandi.pack(side="top")
        tk.Label(g, text=titolo, bg=RIBBON, fg=GRIGIO_TESTO, font=FONT).pack(side="bottom", pady=(2, 3))
        tk.Frame(ribbon, bg=BORDO, width=1).pack(side="left", fill="y", pady=6, padx=(6, 0))
        return comandi

    g_ese = gruppo_ribbon("Esecuzione")
    btn_esegui = PulsanteRibbon(g_ese, "", "▶", "#2E8B2E", "Esegui\n(Invio)", lambda: avvia())
    btn_esegui.pack(side="left")
    g_ges = gruppo_ribbon("Gestione")
    btn_elimina = PulsanteRibbon(g_ges, "", "✖", "#C42B1C", "Elimina\n(Canc)", lambda: elimina())
    btn_elimina.pack(side="left")
    btn_aggiorna = PulsanteRibbon(g_ges, "", "⟳", "#1F6FC5", "Aggiorna\n(F5)", lambda: aggiorna())
    btn_aggiorna.pack(side="left")
    g_cart = gruppo_ribbon("Cartelle")
    btn_cartella = PulsanteRibbon(g_cart, "", "📂", "#D9A400", "Apri\ncartella", lambda: apri_cartella())
    btn_cartella.pack(side="left")

    # ------------------------------------------------------------ barra di stato
    barra = tk.Frame(root, bg="#F0F0F0", highlightthickness=1, highlightbackground=BORDO)
    barra.pack(fill="x", side="bottom")
    barra_stato = tk.Label(barra, text="", anchor="w", bg="#F0F0F0", font=FONT, padx=8, pady=2)
    barra_stato.pack(side="left", fill="x", expand=True)
    utente = (os.environ.get("ESOLVER_USER") or "").upper()
    tk.Label(barra, text=f"ProgPersESOLVER  |  {utente}  |  {os.environ.get('ESOLVER_GRUPPO', 'WM')}",
             bg="#F0F0F0", font=FONT, padx=10).pack(side="right")

    # ------------------------------------------------------------ titolo pagina
    tk.Label(root, text="Elenco programmi", bg=BIANCO, font=("Segoe UI", 13, "bold"),
             anchor="w", padx=6, pady=4).pack(fill="x")

    # ------------------------------------------------------------ griglia programmi
    p_griglia = tk.Frame(root, bg=BIANCO, highlightthickness=1, highlightbackground=BORDO)
    p_griglia.pack(fill="both", expand=True, padx=4, pady=(0, 4))
    barra_griglia = tk.Frame(p_griglia, bg=BIANCO)
    barra_griglia.pack(fill="x")
    lbl_righe = tk.Label(barra_griglia, text="Righe: 0", bg=BIANCO, font=FONT, padx=8, pady=2)
    lbl_righe.pack(side="right")
    tk.Frame(p_griglia, bg=BORDO, height=1).pack(fill="x")
    cont_g = tk.Frame(p_griglia, bg=BIANCO)
    cont_g.pack(fill="both", expand=True)
    colonne = ("programma", "descrizione", "gruppo", "aggiornato")
    griglia = ttk.Treeview(cont_g, style="Griglia.Treeview", columns=colonne, show="headings", selectmode="browse")
    for c, t, w, st in (("programma", "Programma", 250, False), ("descrizione", "Descrizione", 520, True),
                        ("gruppo", "Gruppo", 70, False), ("aggiornato", "Aggiornato", 125, False)):
        griglia.heading(c, text=t, anchor="w", command=lambda c=c: ordina(c))
        griglia.column(c, width=w, stretch=st, anchor="w")
    sc_g = ttk.Scrollbar(cont_g, orient="vertical", command=griglia.yview)
    griglia.configure(yscrollcommand=sc_g.set)
    griglia.pack(side="left", fill="both", expand=True)
    sc_g.pack(side="right", fill="y")
    griglia.tag_configure("pari", background="#FFFFFF")
    griglia.tag_configure("dispari", background="#F7F9FC")

    # descrizione completa al passaggio del mouse
    suggerimento = {"finestra": None, "riga": None}

    def nascondi_suggerimento(*_):
        if suggerimento["finestra"]:
            suggerimento["finestra"].destroy()
        suggerimento.update(finestra=None, riga=None)

    def mostra_suggerimento(e):
        riga = griglia.identify_row(e.y)
        if riga == suggerimento["riga"]:
            return
        nascondi_suggerimento()
        p = next((x for x in stato["programmi"] if x["nome"] == riga), None)
        if not p or not p.get("descrizione"):
            return
        tw = tk.Toplevel(root)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{e.x_root + 16}+{e.y_root + 12}")
        tk.Label(tw, text=p["descrizione"], justify="left", wraplength=520, bg="#FFFFE1", relief="solid",
                 borderwidth=1, font=FONT, padx=6, pady=4).pack()
        suggerimento.update(finestra=tw, riga=riga)

    griglia.bind("<Motion>", mostra_suggerimento)
    griglia.bind("<Leave>", nascondi_suggerimento)

    # ------------------------------------------------------------ dati
    ordine = {"col": "programma", "inverso": False}

    def visibili():
        chiave = {"programma": lambda p: p["nome"].lower(), "descrizione": lambda p: (p.get("descrizione") or "").lower(),
                  "gruppo": lambda p: str(p.get("gruppo") or ""), "aggiornato": lambda p: p.get("aggiornato") or ""}
        return sorted(stato["programmi"], key=chiave[ordine["col"]], reverse=ordine["inverso"])

    def ordina(col):
        ordine["inverso"] = not ordine["inverso"] if ordine["col"] == col else False
        ordine["col"] = col
        for c, t in zip(colonne, ("Programma", "Descrizione", "Gruppo", "Aggiornato")):
            griglia.heading(c, text=t + (("  ▼" if ordine["inverso"] else "  ▲") if c == col else ""))
        riempi()

    def carica():
        try:
            stato["programmi"] = elenco()
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Errore", f"Impossibile leggere i programmi:\n{e}")
            return
        riempi()

    def riempi(seleziona: str | None = None):
        prima = seleziona or (griglia.selection()[0] if griglia.selection() else None)
        griglia.delete(*griglia.get_children())
        el = visibili()
        for i, p in enumerate(el):
            descr = " ".join((p.get("descrizione") or "").split())
            descr = descr if len(descr) <= 160 else descr[:157] + "…"
            agg = (p.get("aggiornato") or "")[:16].replace("T", " ")
            if len(agg) >= 10:
                agg = f"{agg[8:10]}/{agg[5:7]}/{agg[0:4]}{agg[10:]}"
            gruppo = p.get("gruppo") or os.environ.get("ESOLVER_GRUPPO", "WM")
            griglia.insert("", "end", iid=p["nome"], values=(p["nome"], descr, gruppo, agg),
                           tags=("dispari" if i % 2 else "pari",))
        lbl_righe.configure(text=f"Righe: {len(el)}")
        if el:
            scelta = prima if prima in griglia.get_children() else el[0]["nome"]
            griglia.selection_set(scelta)
            griglia.focus(scelta)
            griglia.see(scelta)
        aggiorna_pulsanti()
        barra_stato.configure(text=f"{len(stato['programmi'])} programmi in {srv.PROGRAMMI_DIR}")

    def selezionato():
        sel = griglia.selection()
        return next((x for x in stato["programmi"] if sel and x["nome"] == sel[0]), None)

    def aggiorna_pulsanti(*_):
        c = bool(selezionato()) and not stato["in_corso"]
        btn_esegui.abilita(c)
        btn_elimina.abilita(c)

    # ------------------------------------------------------------- comandi
    def aggiorna():
        """Rilegge dalla cartella i programmi disponibili (aggiunti, modificati o eliminati)."""
        if stato["in_corso"]:
            return
        carica()
        barra_stato.configure(text=f"Elenco aggiornato: {len(stato['programmi'])} programmi in {srv.PROGRAMMI_DIR}")

    def apri_cartella():
        """Apre sempre la cartella dati (piano di spedizione, report degli ordini...)."""
        srv.CARTELLA_DATI.mkdir(parents=True, exist_ok=True)
        os.startfile(srv.CARTELLA_DATI)

    def elimina():
        p = selezionato()
        if not p or stato["in_corso"]:
            return
        if not messagebox.askyesno(
                "Elimina programma",
                f"Eliminare il programma «{p['nome']}»?\n\nNon comparirà più nell'elenco. I suoi file vengono "
                f"spostati nella cartella\n{srv.PROGRAMMI_DIR / '_eliminati'}\ne si possono recuperare.",
                icon="warning", default="no"):
            return
        try:
            elimina_programma(p["nome"])
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Elimina programma", f"Impossibile eliminare «{p['nome']}»:\n{e}")
            return
        el = visibili()
        idx = next((i for i, x in enumerate(el) if x["nome"] == p["nome"]), 0)
        vicino = el[idx + 1]["nome"] if idx + 1 < len(el) else (el[idx - 1]["nome"] if idx > 0 else None)
        carica()
        if vicino and vicino in griglia.get_children():
            riempi(vicino)
        barra_stato.configure(text=f"Programma «{p['nome']}» eliminato (file in programmi\\_eliminati)")

    def avvia():
        p = selezionato()
        if not p or stato["in_corso"]:
            return
        if p["parametri_obbligatori"]:
            messagebox.showerror("Parametri mancanti", f"'{p['nome']}' richiede i parametri: "
                                 + ", ".join(p["parametri_obbligatori"]))
            return
        stato["in_corso"] = True
        aggiorna_pulsanti()
        dialogo, ferma = mostra_avanzamento(p["nome"])
        barra_stato.configure(text=f"Esecuzione di {p['nome']} in corso...")

        def lavoro():
            try:
                esito = esegui(p["nome"])
            except Exception as e:  # noqa: BLE001
                esito = {"programma": p["nome"], "ok": False, "errore": f"{type(e).__name__}: {e}"}
            root.after(0, lambda: fine(esito, dialogo, ferma))

        threading.Thread(target=lavoro, daemon=True).start()

    def mostra_avanzamento(nome):
        """Finestra modale con barra di avanzamento indeterminata e tempo trascorso."""
        d = tk.Toplevel(root)
        d.title("Esecuzione in corso")
        d.configure(bg=BIANCO)
        d.resizable(False, False)
        d.transient(root)
        d.protocol("WM_DELETE_WINDOW", lambda: None)  # non si chiude finché il programma gira
        cornice = tk.Frame(d, bg=BIANCO, padx=18, pady=16)
        cornice.pack(fill="both", expand=True)
        tk.Label(cornice, text=f"Esecuzione di «{nome}» in corso...", bg=BIANCO, fg=BLU,
                 font=("Segoe UI", 10, "bold")).pack(anchor="w")
        barra_av = ttk.Progressbar(cornice, mode="indeterminate", length=380)
        barra_av.pack(pady=12, fill="x")
        barra_av.start(12)
        lbl_tempo = tk.Label(cornice, text="Tempo trascorso: 0:00", bg=BIANCO, font=FONT)
        lbl_tempo.pack(anchor="w")
        tk.Label(cornice, text="Attendere: alcuni programmi impiegano qualche minuto.", bg=BIANCO,
                 fg=GRIGIO_TESTO, font=FONT).pack(anchor="w", pady=(4, 0))
        d.update_idletasks()
        x = root.winfo_rootx() + (root.winfo_width() - d.winfo_width()) // 2
        y = root.winfo_rooty() + (root.winfo_height() - d.winfo_height()) // 3
        d.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        d.grab_set()
        inizio, attivo = time.monotonic(), {"si": True}

        def tic():
            if attivo["si"]:
                s = int(time.monotonic() - inizio)
                lbl_tempo.configure(text=f"Tempo trascorso: {s // 60}:{s % 60:02d}")
                d.after(1000, tic)

        tic()

        def ferma():
            attivo["si"] = False
            barra_av.stop()

        return d, ferma

    def fine(esito, dialogo, ferma):
        ferma()
        dialogo.grab_release()
        dialogo.destroy()
        stato["in_corso"] = False
        aggiorna_pulsanti()
        nome = esito.get("programma", "")
        barra_stato.configure(text=f"{nome}: {'completato' if esito.get('ok') else 'ERRORE'} "
                                   f"in {esito.get('durata_secondi', '?')} s")
        if not apri_file_prodotto(esito):
            mostra_esito(esito)  # errore, oppure nessun file da aprire: si mostra l'esito

    def apri_file_prodotto(esito) -> bool:
        """Apre il file indicato in risultato["apri_file"] (cartella dati); True se l'ha aperto."""
        ris = esito.get("risultato")
        if not esito.get("ok") or not isinstance(ris, dict) or not ris.get("apri_file"):
            return False
        file = srv.CARTELLA_DATI / Path(str(ris["apri_file"])).name  # solo file della cartella dati
        if not file.is_file():
            return False
        try:
            os.startfile(file)
        except OSError:
            return False
        if ris.get("avviso"):  # gli avvisi non vanno persi anche se si apre il file
            messagebox.showwarning(esito.get("programma", ""), ris["avviso"])
        return True

    def mostra_esito(esito):
        f = tk.Toplevel(root)
        f.title(f"Esito - {esito.get('programma', '')}")
        f.geometry("820x480")
        f.configure(bg=BIANCO)
        f.transient(root)
        ok = esito.get("ok")
        tk.Label(f, text=("✔  Completato" if ok else "✖  Errore") + f"  in {esito.get('durata_secondi', '?')} s",
                 fg="#2E7D32" if ok else "#C62828", bg=BIANCO, font=("Segoe UI", 11, "bold"),
                 padx=10, pady=8).pack(anchor="w")
        testo = ScrolledText(f, wrap="none", font=("Consolas", 10), relief="solid", borderwidth=1)
        testo.pack(fill="both", expand=True, padx=10)
        testo.insert("1.0", testo_esito(esito))
        testo.configure(state="disabled")
        piede = tk.Frame(f, bg=BIANCO, padx=10, pady=10)
        piede.pack(fill="x")
        ttk.Button(piede, text="Chiudi", command=f.destroy).pack(side="right")
        if esito.get("cartella_output"):
            ttk.Button(piede, text="Apri cartella",
                       command=lambda: os.startfile(esito["cartella_output"])).pack(side="right", padx=6)

    griglia.bind("<<TreeviewSelect>>", aggiorna_pulsanti)
    griglia.bind("<Double-1>", lambda e: avvia() if griglia.identify_region(e.x, e.y) == "cell" else None)
    griglia.bind("<Return>", lambda e: avvia())
    griglia.bind("<Delete>", lambda e: elimina())
    root.bind("<F5>", lambda e: aggiorna())  # rilegge l'elenco (programmi aggiunti o modificati)
    carica()
    griglia.focus_set()
    root.mainloop()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Elenco ed esecuzione dei programmi ESOLVER salvati")
    ap.add_argument("--elenco", nargs="?", const="", metavar="TESTO", help="elenca i programmi (filtro facoltativo)")
    ap.add_argument("--esegui", metavar="NOME", help="esegue il programma indicato")
    ap.add_argument("--parametri", metavar="JSON", help='es. \'{"num_ordini": 3}\'')
    ap.add_argument("--gruppo")
    ap.add_argument("--anno", type=int)
    ap.add_argument("--timeout", type=int)
    args = ap.parse_args()
    if args.elenco is not None or args.esegui:
        sys.exit(main_cli(args))
    main_gui()
