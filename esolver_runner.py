"""
Processo figlio che esegue il codice ricevuto dal tool `esegui_python`.

Uso interno: python -I esolver_runner.py <file_codice.py> <file_risultato.json>

Il codice gira con queste variabili già pronte:
  es               EsolverClient autenticato (token passato dal server, nessuna password)
  filtro           helper per i filtri dei report
  errori_risposta  estrae Risposta.Errori da una risposta
  EsolverError     eccezione sollevata in caso di errore HTTP
  json             modulo json
  CARTELLA_OUTPUT  cartella (corrente) in cui salvare i file da restituire
Se il codice assegna la variabile `risultato`, il suo valore viene restituito come JSON.
"""
import json
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from esolver_client import EsolverClient, EsolverError, errori_risposta, filtro  # noqa: E402


def main() -> int:
    file_codice, file_risultato = sys.argv[1], sys.argv[2]
    with open(file_codice, encoding="utf-8") as f:
        codice = f.read()

    es = EsolverClient.from_env()
    ns = {
        "__name__": "__main__",
        "es": es,
        "filtro": filtro,
        "errori_risposta": errori_risposta,
        "EsolverError": EsolverError,
        "json": json,
        "CARTELLA_OUTPUT": os.environ.get("ESOLVER_CARTELLA_OUTPUT", os.getcwd()),
    }
    esito = {"ok": True}
    try:
        exec(compile(codice, "<codice>", "exec"), ns)
    except SystemExit as e:
        if e.code not in (None, 0):
            esito = {"ok": False, "errore": f"SystemExit({e.code})"}
    except EsolverError as e:
        esito = {"ok": False, "errore": str(e), "status_http": e.status, "dettaglio": e.dettaglio,
                 "traceback": traceback.format_exc(limit=5)}
    except BaseException as e:  # noqa: BLE001
        esito = {"ok": False, "errore": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc(limit=8)}

    if "risultato" in ns:
        esito["risultato"] = ns["risultato"]
    sys.stdout.flush()
    with open(file_risultato, "w", encoding="utf-8") as f:
        json.dump(esito, f, ensure_ascii=False, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
