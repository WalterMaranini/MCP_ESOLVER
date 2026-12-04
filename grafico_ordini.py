"""Grafico dell'andamento degli ordini di vendita ESOLVER negli ultimi N giorni.

Uso:
    python grafico_ordini.py                      # ultimi 30 giorni, gruppo da .env (default WM)
    python grafico_ordini.py --giorni 60 --gruppo XX --output ordini.png --mostra

Legge gli ordini con ES_ORV/LeggiElenco filtrando per data di registrazione,
somma per giorno il numero di ordini e l'importo delle righe (ImportoValuta)
e salva un grafico PNG con due pannelli: importo giornaliero e numero di ordini.
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

QUI = Path(__file__).resolve().parent
sys.path.insert(0, str(QUI))
from esolver_client import EsolverClient  # noqa: E402

PAGINA = 200


def carica_env(file: Path) -> None:
    if not file.exists():
        return
    for riga in file.read_text(encoding="utf-8").splitlines():
        riga = riga.strip()
        if not riga or riga.startswith("#") or "=" not in riga:
            continue
        k, v = riga.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def leggi_ordini(es: EsolverClient, da: date, a: date, gruppo: str | None) -> list[dict]:
    """Legge tutti gli ordini nel periodo, paginando; interroga ogni anno di lavoro coinvolto."""
    ordini: list[dict] = []
    for anno in range(da.year, a.year + 1):
        inizio, fine = max(da, date(anno, 1, 1)), min(a, date(anno, 12, 31))
        skip = 0
        while True:
            r = es.servizio("ES_ORV/LeggiElenco", {
                "DataRegistrazioneDa": f"{inizio:%Y-%m-%d}T00:00:00",
                "DataRegistrazioneA": f"{fine:%Y-%m-%d}T23:59:59",
                "Skip": skip,
                "Take": PAGINA,
            }, gruppo=gruppo, anno=anno, controlla_esito=True)
            dati = r.get("Dati") or []
            ordini += dati
            if len(dati) < PAGINA:
                break
            skip += PAGINA
    return ordini


def aggrega_per_giorno(ordini: list[dict], da: date, a: date) -> tuple[list[date], list[int], list[float]]:
    conteggi: dict[date, int] = defaultdict(int)
    importi: dict[date, float] = defaultdict(float)
    for o in ordini:
        giorno = datetime.fromisoformat(o["DataRegistrazione"][:10]).date()
        conteggi[giorno] += 1
        importi[giorno] += sum(r.get("ImportoValuta") or 0 for r in (o.get("Righe") or []))
    giorni = [da + timedelta(days=i) for i in range((a - da).days + 1)]
    return giorni, [conteggi[g] for g in giorni], [importi[g] for g in giorni]


def formato_euro(v: float) -> str:
    return f"€ {v:,.0f}".replace(",", ".")


def disegna(giorni, conteggi, importi, titolo: str, file: Path, mostra: bool) -> None:
    import matplotlib
    if not mostra:
        matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    colore, griglia, testo = "#2f6db5", "#e3e6ea", "#3a3f45"
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 7), sharex=True,
                                   gridspec_kw={"height_ratios": [3, 2]})
    fig.suptitle(titolo, x=0.06, ha="left", fontsize=14, fontweight="bold", color=testo)

    ax1.bar(giorni, importi, width=0.8, color=colore)
    ax1.set_ylabel("Importo ordinato", color=testo)
    ax1.yaxis.set_major_formatter(FuncFormatter(lambda v, _: formato_euro(v)))
    picco = max(range(len(importi)), key=importi.__getitem__) if any(importi) else None
    if picco is not None:
        ax1.annotate(formato_euro(importi[picco]), (giorni[picco], importi[picco]),
                     xytext=(0, 4), textcoords="offset points", ha="center", fontsize=9, color=testo)

    ax2.bar(giorni, conteggi, width=0.8, color=colore, alpha=0.55)
    ax2.set_ylabel("N. ordini", color=testo)
    ax2.yaxis.set_major_locator(MaxNLocator(integer=True))

    for ax in (ax1, ax2):
        ax.grid(axis="y", color=griglia)
        ax.set_axisbelow(True)
        for lato in ("top", "right"):
            ax.spines[lato].set_visible(False)
        ax.tick_params(colors=testo)
    ax2.xaxis.set_major_locator(mdates.WeekdayLocator(byweekday=mdates.MO))
    ax2.xaxis.set_minor_locator(mdates.DayLocator())
    ax2.xaxis.set_major_formatter(mdates.DateFormatter("%d/%m"))

    totale = (f"Totale: {sum(conteggi)} ordini · {formato_euro(sum(importi))} "
              f"· media {formato_euro(sum(importi) / max(sum(conteggi), 1))} per ordine")
    fig.text(0.06, 0.92, totale, fontsize=10, color=testo)
    fig.tight_layout(rect=(0, 0, 1, 0.91))
    fig.savefig(file, dpi=150)
    print(f"Grafico salvato in {file}")
    if mostra:
        plt.show()


def main() -> None:
    ap = argparse.ArgumentParser(description="Grafico andamento ordini di vendita ESOLVER")
    ap.add_argument("--giorni", type=int, default=30, help="ampiezza del periodo (default 30)")
    ap.add_argument("--fino-a", help="ultimo giorno del periodo AAAA-MM-GG (default oggi)")
    ap.add_argument("--gruppo", help="gruppo ESOLVER (default da .env / WM)")
    ap.add_argument("--output", default="andamento_ordini.png", help="file PNG di output")
    ap.add_argument("--mostra", action="store_true", help="apre anche la finestra del grafico")
    a = ap.parse_args()

    carica_env(Path(os.environ.get("ESOLVER_ENV_FILE", QUI / ".env")))
    es = EsolverClient.from_env()
    if not es.token:
        es.login()

    fine = date.fromisoformat(a.fino_a) if a.fino_a else date.today()
    inizio = fine - timedelta(days=a.giorni - 1)
    ordini = leggi_ordini(es, inizio, fine, a.gruppo)
    giorni, conteggi, importi = aggrega_per_giorno(ordini, inizio, fine)

    print(f"Ordini dal {inizio:%d/%m/%Y} al {fine:%d/%m/%Y}: {len(ordini)}")
    for g, n, imp in zip(giorni, conteggi, importi):
        if n:
            print(f"  {g:%d/%m/%Y}  {n:3d} ordini  {formato_euro(imp):>14}")

    gruppo = a.gruppo or es.gruppo
    titolo = f"Ordini di vendita · gruppo {gruppo} · {inizio:%d/%m/%Y} – {fine:%d/%m/%Y}"
    disegna(giorni, conteggi, importi, titolo, Path(a.output), a.mostra)


if __name__ == "__main__":
    main()
