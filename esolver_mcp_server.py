"""
Server MCP per ESOLVER: esegue codice Python con accesso ai servizi REST di ESOLVER.

Tool esposti
  - esegui_python      esegue un sorgente Python con un client ESOLVER già autenticato (`es`)
  - cerca_servizi      cerca nella specifica Swagger i servizi disponibili
  - descrivi_servizio  mostra campi di input/output e documentazione di un servizio
  - salva_programma    memorizza un programma con un nome univoco per riusarlo in seguito
  - riesegui_programma riesegue un programma memorizzato (senza nome: elenca quelli salvati)
  - elenco_programmi   elenca i programmi memorizzati con i parametri per richiamarli

Avvio
  python esolver_mcp_server.py                      # stdio (Claude Desktop / Claude Code)
  python esolver_mcp_server.py --http --port 8000   # HTTP streamable su /mcp (connettore remoto)

Configurazione tramite variabili d'ambiente o file .env (vedi .env.example).
"""
from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

QUI = Path(__file__).resolve().parent


# ---------------------------------------------------------------- .env loader
def carica_env(file: Path) -> None:
    if not file.exists():
        return
    for riga in file.read_text(encoding="utf-8").splitlines():
        riga = riga.strip()
        if not riga or riga.startswith("#") or "=" not in riga:
            continue
        k, v = riga.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


carica_env(Path(os.environ.get("ESOLVER_ENV_FILE", QUI / ".env")))

sys.path.insert(0, str(QUI))
from esolver_client import EsolverClient, EsolverError  # noqa: E402

try:  # SDK MCP 2.x
    from mcp.server.mcpserver import MCPServer as _Server
    MCP_V2 = True
except ImportError:  # SDK MCP 1.x
    from mcp.server.fastmcp import FastMCP as _Server
    MCP_V2 = False


# --------------------------------------------------------------- impostazioni
def _int(nome: str, default: int) -> int:
    try:
        return int(os.environ.get(nome, default))
    except ValueError:
        return default


TIMEOUT_DEFAULT = _int("ESOLVER_EXEC_TIMEOUT", 120)
TIMEOUT_MAX = _int("ESOLVER_EXEC_TIMEOUT_MAX", 600)
MAX_OUTPUT = _int("ESOLVER_MAX_OUTPUT_CHARS", 100_000)
CARTELLA_LAVORO = os.environ.get("ESOLVER_CARTELLA_LAVORO")  # se vuota: cartella temporanea per ogni esecuzione
# le sottocartelle di output più vecchie di questi giorni vengono eliminate (0 = mai)
OUTPUT_GIORNI = _int("ESOLVER_OUTPUT_GIORNI", 7)
PYTHON_ESECUZIONE = os.environ.get("ESOLVER_PYTHON", sys.executable)
# se impostata, il codice gira in un container Docker usa-e-getta basato su questa immagine
DOCKER_IMAGE = os.environ.get("ESOLVER_DOCKER_IMAGE", "").strip()
DOCKER_MEMORIA = os.environ.get("ESOLVER_DOCKER_MEMORIA", "512m")
DOCKER_CPU = os.environ.get("ESOLVER_DOCKER_CPU", "1")
DOCKER_RETE = os.environ.get("ESOLVER_DOCKER_RETE", "")  # vuota = rete bridge predefinita
SWAGGER_FILE = Path(os.environ.get("ESOLVER_SWAGGER", QUI / "esolver_swagger.json"))
# da dove scaricare la specifica aggiornata e ogni quante ore (0 = mai in automatico)
SWAGGER_URL = (os.environ.get("ESOLVER_SWAGGER_URL", "").strip()
               or os.environ.get("ESOLVER_BASE_URL", "").rstrip("/") + "/swagger/docs/1.0")
SWAGGER_ORE = _int("ESOLVER_SWAGGER_ORE", 24)
# richieste collaudate per i servizi più complessi (rilette a ogni chiamata: modificabili senza riavvio)
# struttura: esempi/<CODICE - descrizione>/<Operazione - descrizione>.json  -> servizio CODICE/Operazione
ESEMPI_DIR = Path(os.environ.get("ESOLVER_ESEMPI", QUI / "esempi"))
# programmi salvati con `salva_programma`: <nome>.py (codice) + <nome>.json (impostazioni)
PROGRAMMI_DIR = Path(os.environ.get("ESOLVER_PROGRAMMI", QUI / "programmi"))
# cartella condivisa tra le esecuzioni, per i file con nome fisso che un programma scrive e un altro
# legge (es. PianoDiSpedizione.xlsx); nel codice è os.environ["ESOLVER_CARTELLA_DATI"]
CARTELLA_DATI = Path(os.environ.get("ESOLVER_CARTELLA_DATI") or QUI / "dati").resolve()

# variabili d'ambiente di sistema passate al processo figlio (le credenziali NO)
ENV_DI_SISTEMA = (
    "PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR", "HOME",
    "USERPROFILE", "LANG", "LC_ALL", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy",
    "https_proxy", "no_proxy", "REQUESTS_CA_BUNDLE", "SSL_CERT_FILE", "VIRTUAL_ENV",
)
ENV_RISERVATE = ("ESOLVER_USER", "ESOLVER_PASSWORD", "ESOLVER_PASSWORD_SHA256", "ESOLVER_GRUPPO_PWD",
                 "MCP_AUTH_TOKEN")


# ------------------------------------------------------------- gestione token
class GestoreToken:
    """Ottiene il token con le credenziali e lo riusa finché resta valido abbastanza a lungo."""

    def __init__(self) -> None:
        self.client = EsolverClient.from_env()
        self._scadenza = 0.0
        self._lock = threading.Lock()

    def token(self, minuti_necessari: float) -> str:
        with self._lock:
            if self.client.token and time.time() + minuti_necessari * 60 < self._scadenza:
                return self.client.token
            if not (self.client.user and self.client._key):
                if self.client.token:  # token statico fornito in ESOLVER_TOKEN
                    return self.client.token
                raise EsolverError("Configura ESOLVER_USER e ESOLVER_PASSWORD (o ESOLVER_TOKEN)")
            self.client.login()
            self._scadenza = time.time() + 20 * 60  # prudenziale se CheckToken non risponde
            try:
                info = self.client.verifica_token()
                if isinstance(info, dict):
                    if info.get("MinuteRemaining"):
                        self._scadenza = time.time() + float(info["MinuteRemaining"]) * 60
                    elif info.get("EndDate"):
                        fine = datetime.fromisoformat(str(info["EndDate"]).replace("Z", "+00:00"))
                        if fine.tzinfo is None:
                            fine = fine.astimezone()
                        self._scadenza = fine.timestamp()
            except Exception:  # noqa: BLE001
                pass
            return self.client.token


GESTORE = GestoreToken()


# ----------------------------------------------------------------- swagger
_swagger: dict | None = None
_swagger_lock = threading.Lock()
_swagger_ultimo_tentativo = 0.0
_swagger_in_corso = False


def scarica_swagger() -> dict:
    """Scarica la specifica da SWAGGER_URL, la verifica e sostituisce il file locale.

    La versione precedente resta in <nome>.prev.json. Se il download o la verifica falliscono,
    il file locale non viene toccato.
    """
    global _swagger
    import requests
    if not SWAGGER_URL.startswith("http"):
        raise ValueError("URL della specifica non configurato (ESOLVER_SWAGGER_URL o ESOLVER_BASE_URL)")
    r = requests.get(SWAGGER_URL, timeout=120, verify=GESTORE.client.session.verify)
    r.raise_for_status()
    nuovo = json.loads(r.content.decode("utf-8-sig"))
    if not (isinstance(nuovo, dict) and nuovo.get("swagger") and isinstance(nuovo.get("paths"), dict)
            and nuovo["paths"]):
        raise ValueError("la risposta non è una specifica Swagger valida")

    with _swagger_lock:
        vecchi = set()
        if SWAGGER_FILE.exists():
            try:
                vecchi = set(json.loads(SWAGGER_FILE.read_text(encoding="utf-8-sig")).get("paths", {}))
            except ValueError:
                pass
            shutil.copy2(SWAGGER_FILE, SWAGGER_FILE.with_suffix(".prev.json"))
        provvisorio = SWAGGER_FILE.with_suffix(".tmp")
        provvisorio.write_bytes(r.content)
        os.replace(provvisorio, SWAGGER_FILE)
        _swagger = nuovo
    nuovi = set(nuovo["paths"])
    return {"ok": True, "url": SWAGGER_URL, "file": str(SWAGGER_FILE), "servizi": len(nuovi),
            "aggiunti": sorted(_nome_breve(p) for p in nuovi - vecchi)[:100] if vecchi else [],
            "rimossi": sorted(_nome_breve(p) for p in vecchi - nuovi)[:100]}


def _swagger_scaduto() -> bool:
    if SWAGGER_ORE <= 0:
        return False
    if not SWAGGER_FILE.exists():
        return True
    return time.time() - SWAGGER_FILE.stat().st_mtime > SWAGGER_ORE * 3600


def aggiorna_swagger_in_background() -> None:
    """Avvia il download in un thread se il file è scaduto (al massimo un tentativo ogni 10 minuti)."""
    global _swagger_ultimo_tentativo, _swagger_in_corso
    if not _swagger_scaduto() or _swagger_in_corso or time.time() - _swagger_ultimo_tentativo < 600:
        return
    _swagger_ultimo_tentativo, _swagger_in_corso = time.time(), True

    def lavoro():
        global _swagger_in_corso
        try:
            esito = scarica_swagger()
            print(f"Specifica Swagger aggiornata: {esito['servizi']} servizi", file=sys.stderr)
        except Exception as e:  # noqa: BLE001  si continua con il file locale
            print(f"Aggiornamento Swagger non riuscito: {e}", file=sys.stderr)
        finally:
            _swagger_in_corso = False

    threading.Thread(target=lavoro, daemon=True, name="aggiorna-swagger").start()


def swagger() -> dict:
    global _swagger
    if _swagger is None:
        if not SWAGGER_FILE.exists() and SWAGGER_ORE > 0:
            try:
                scarica_swagger()  # primo avvio senza file: download sincrono
            except Exception as e:  # noqa: BLE001
                print(f"Download Swagger non riuscito: {e}", file=sys.stderr)
        if _swagger is None:
            if not SWAGGER_FILE.exists():
                raise FileNotFoundError(f"Specifica Swagger non trovata: {SWAGGER_FILE}")
            _swagger = json.loads(SWAGGER_FILE.read_text(encoding="utf-8-sig"))
    aggiorna_swagger_in_background()
    return _swagger


def _nome_breve(path: str) -> str:
    # /api/ES_CLIENTE/App-{AppId}/LeggiElenco -> ES_CLIENTE/LeggiElenco
    p = path.split("/")
    if len(p) == 5 and p[1] == "api" and p[3] == "App-{AppId}":
        return f"{p[2]}/{p[4]}"
    return path


def _file_esempi() -> list[tuple[str, str, Path]]:
    """Elenca gli esempi come (servizio, titolo, file).

    Cartella: il nome inizia con il codice del gruppo ("ES_ORV - Ordini di vendita").
    File .json: il nome inizia con l'operazione ("Crea - ordine con agente.json"), il contenuto
    è il corpo della richiesta.
    """
    if not ESEMPI_DIR.is_dir():
        return []
    elenco = []
    for cartella in sorted(ESEMPI_DIR.iterdir()):
        if not cartella.is_dir() or not cartella.name.split():
            continue
        codice = cartella.name.split()[0]
        for f in sorted(cartella.glob("*.json")):
            parti = f.stem.split(" - ", 1)
            titolo = parti[1].strip() if len(parti) > 1 else f.stem
            elenco.append((f"{codice}/{parti[0].strip()}", titolo, f))
    return elenco


def esempi(servizio: str) -> list[dict]:
    """Richieste collaudate per un servizio (nome breve, es. "ES_ORV/Crea")."""
    trovati = []
    for nome, titolo, f in _file_esempi():
        if nome.lower() != servizio.lower():
            continue
        try:
            richiesta = json.loads(f.read_text(encoding="utf-8-sig"))
        except ValueError as e:
            print(f"Esempio non leggibile ({f}): {e}", file=sys.stderr)
            continue
        voce: dict[str, Any] = {"titolo": titolo}
        note = f.with_suffix(".md")  # facoltativo: spiegazioni sui campi, accanto al .json
        if note.exists():
            voce["note"] = note.read_text(encoding="utf-8-sig").strip()
        voce["richiesta"] = richiesta
        trovati.append(voce)
    return trovati


def _istruzioni_esempi() -> str:
    """Indice degli esempi da inserire nelle istruzioni del server (letto all'avvio)."""
    elenco = _file_esempi()
    if not elenco:
        return ""
    righe = "\n".join(f"  - {nome}: {titolo}" for nome, titolo, _ in elenco)
    return ("\n\nEsempi collaudati disponibili (richieste complete e funzionanti, restituite da "
            "`descrivi_servizio` nel campo `esempi`). Per questi servizi chiama sempre "
            "`descrivi_servizio` e costruisci la richiesta partendo dall'esempio, sostituendo solo i "
            "valori indicati dall'utente. Se l'esempio ha delle `note`, rispettale: descrivono il "
            "formato dei campi:\n" + righe)


def _schema(schema: dict | None, profondita: int = 0, max_prof: int = 3, visti: tuple = ()) -> Any:
    """Riduce uno schema Swagger a una forma compatta e leggibile."""
    if not schema:
        return None
    defs = swagger().get("definitions", {})
    if "$ref" in schema:
        nome = schema["$ref"].split("/")[-1]
        if nome in visti or profondita > max_prof:
            return f"<{nome.split('.')[-1]}>"
        return _schema(defs.get(nome, {}), profondita, max_prof, visti + (nome,))
    t = schema.get("type")
    if t == "array":
        return [_schema(schema.get("items"), profondita + 1, max_prof, visti)]
    if t == "object" or "properties" in schema:
        props = schema.get("properties") or {}
        if not props:
            return "object"
        req = set(schema.get("required") or [])
        out = {}
        for k, v in props.items():
            if "$ref" in v or v.get("type") in ("array", "object"):
                out[k + (" (obbligatorio)" if k in req else "")] = _schema(v, profondita + 1, max_prof, visti)
            else:
                s = v.get("type", "?") + (f"/{v['format']}" if v.get("format") else "")
                if k in req:
                    s += " (obbligatorio)"
                if v.get("maxLength"):
                    s += f" max {v['maxLength']}"
                if v.get("description"):
                    s += " — " + " ".join(str(v["description"]).split())[:200]
                out[k] = s
        return out
    return t or "?"


# ------------------------------------------------------------------ server
ISTRUZIONI = (
    "Server per interagire con l'ERP ESOLVER. Usa `cerca_servizi` e `descrivi_servizio` per trovare "
    "il servizio giusto e i nomi esatti dei campi, poi `esegui_python` per chiamarlo. Se "
    "`descrivi_servizio` restituisce degli `esempi`, parti da quelli: sono richieste collaudate "
    "e gli altri campi vanno aggiunti solo se l'utente li chiede. Il gruppo "
    f"predefinito è {os.environ.get('ESOLVER_GRUPPO', 'WM')}. "
    "Un programma che funziona può essere memorizzato con `salva_programma` (chiedi sempre "
    "all'utente il nome, che deve essere univoco) e rieseguito con `riesegui_programma`; "
    "`elenco_programmi` mostra i programmi salvati e i parametri con cui richiamarli."
) + _istruzioni_esempi()

mcp = _Server("esolver-python", instructions=ISTRUZIONI)


@mcp.tool()
async def esegui_python(codice: str, gruppo: str | None = None, anno: int | None = None,
                        timeout_secondi: int | None = None, parametri: dict | None = None) -> dict:
    """Esegue un sorgente Python con accesso ai servizi REST di ESOLVER e restituisce output e risultato.

    Nel codice sono già disponibili:
      es               client ESOLVER autenticato
      filtro(...)      crea un filtro per i report
      errori_risposta(res)  restituisce Risposta.Errori di una risposta
      EsolverError     eccezione per errori HTTP (attributi .status e .dettaglio)
      json
      parametri        dict con i valori passati nell'argomento `parametri` ({} se non indicato)

    Metodi di `es`:
      es.servizio("ES_CLIENTE/LeggiElenco", {"ElencoCodCliFor": "90018010"})
          -> POST /api/ES_CLIENTE/App-{AppId}/LeggiElenco ; parametri opzionali gruppo=, anno=, controlla_esito=True
      es.report("NOME_REPORT", [filtro("CodCliFor", "=", "90018010")], skip=0, take=0)   # take=0: tutte le righe
      es.report_filtri("NOME_REPORT")   es.report_info("NOME_REPORT")
      es.report_pdf("NOME_REPORT", filtri, file="out.pdf")
      es.gruppi()   es.anni()   es.operatori()
      es.get(path) / es.post(path, dati)   per qualsiasi altro percorso (es. "/System/App-{AppId}/GetDomini")
    Operatori di filtro(): = != tra > >= < <= inizia finisce contiene in non_in

    Per restituire dati strutturati assegna la variabile `risultato` (deve essere serializzabile in JSON);
    tutto ciò che viene stampato con print() torna in `stdout`. Restituisci solo i campi che servono:
    le risposte di ESOLVER possono essere molto grandi.

    File prodotti (grafici, PDF, CSV, Excel...): la cartella corrente è una cartella di output dedicata
    a questa esecuzione (disponibile anche come CARTELLA_OUTPUT). Salva con un nome relativo, es.
    plt.savefig("ordini.png") oppure es.report_pdf(..., file="stampa.pdf"). Nella risposta, `file`
    elenca ogni file creato con `percorso` (percorso completo sul server), `nome` e `dimensione_byte`.
    Librerie disponibili per i grafici: matplotlib (usa il backend "Agg"), seaborn, plotly, pandas, numpy;
    openpyxl per i file Excel (es. df.to_excel("dati.xlsx", index=False)).
    I file vengono eliminati dopo alcuni giorni (ESOLVER_OUTPUT_GIORNI, default 7).

    Args:
        codice: sorgente Python da eseguire.
        gruppo: gruppo ESOLVER (header X-BC-Gruppo); se omesso usa quello configurato (default WM).
        anno: anno di lavoro (header X-BC-Anno); se omesso usa quello configurato.
        timeout_secondi: tempo massimo di esecuzione (default 120).
        parametri: valori a disposizione del codice nella variabile `parametri`. Usali per i dati
            che cambiano da un'esecuzione all'altra (codici cliente, date...) se il programma
            potrebbe essere salvato con `salva_programma` e rieseguito con valori diversi.
    """
    return await _esegui(codice, gruppo, anno, timeout_secondi, parametri)


async def _esegui(codice: str, gruppo: str | None, anno: int | None, timeout_secondi: int | None,
                  parametri: dict | None) -> dict:
    """Esegue il codice nel processo figlio (o nel container); comune a esegui_python e riesegui_programma."""
    timeout = max(5, min(int(timeout_secondi or TIMEOUT_DEFAULT), TIMEOUT_MAX))
    try:
        # una sola riga in testa, così i numeri di riga degli errori slittano solo di 1
        intestazione = f"parametri = json.loads({json.dumps(parametri or {}, ensure_ascii=False, default=str)!r})\n"
    except (TypeError, ValueError) as e:
        return {"ok": False, "errore": f"`parametri` non serializzabile in JSON: {e}"}
    codice = intestazione + codice
    try:
        token = await asyncio.to_thread(GESTORE.token, timeout / 60 + 2)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "errore": f"Autenticazione ESOLVER fallita: {e}",
                "dettaglio": getattr(e, "dettaglio", None)}

    env = {k: os.environ[k] for k in ENV_DI_SISTEMA if k in os.environ}
    env.update({k: v for k, v in os.environ.items() if k.startswith("ESOLVER_") and k not in ENV_RISERVATE})
    env["ESOLVER_TOKEN"] = token
    if GESTORE.client.gruppo_pwd_sha256:
        env["ESOLVER_GRUPPO_PWD_SHA256"] = GESTORE.client.gruppo_pwd_sha256
    if gruppo:
        env["ESOLVER_GRUPPO"] = gruppo
    if anno:
        env["ESOLVER_ANNO"] = str(anno)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"

    try:
        await asyncio.to_thread(pulisci_output_vecchi)
    except Exception:  # noqa: BLE001  la pulizia non deve mai bloccare l'esecuzione
        pass

    tmp = Path(tempfile.mkdtemp(prefix="esolver_run_"))
    # ogni esecuzione scrive in una propria sottocartella della cartella fissa: niente sovrascritture
    # tra esecuzioni diverse, e alla fine si sa esattamente quali file sono stati prodotti
    if CARTELLA_LAVORO:
        cwd = Path(CARTELLA_LAVORO).resolve() / f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    else:
        cwd = tmp / "work"
    cwd.mkdir(parents=True, exist_ok=True)
    env["ESOLVER_CARTELLA_OUTPUT"] = "/work" if DOCKER_IMAGE else str(cwd)
    CARTELLA_DATI.mkdir(parents=True, exist_ok=True)
    env["ESOLVER_CARTELLA_DATI"] = "/dati" if DOCKER_IMAGE else str(CARTELLA_DATI)
    file_codice, file_risultato = tmp / "codice.py", tmp / "risultato.json"
    file_codice.write_text(codice, encoding="utf-8")

    inizio = time.monotonic()
    nome_container = None
    if DOCKER_IMAGE:
        nome_container = f"esolver_{uuid.uuid4().hex[:12]}"
        cmd = ["docker", "run", "--rm", "-i", "--name", nome_container,
               "--read-only", "--tmpfs", "/tmp:size=64m",
               "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
               "--memory", DOCKER_MEMORIA, "--cpus", DOCKER_CPU, "--pids-limit", "128",
               "-v", f"{tmp}:/job", "-v", f"{cwd}:/work", "-v", f"{CARTELLA_DATI}:/dati", "-w", "/work"]
        if DOCKER_RETE:
            cmd += ["--network", DOCKER_RETE]
        # solo i NOMI delle variabili: i valori (token compreso) non compaiono sulla riga di comando
        for k in env:
            if k.startswith(("ESOLVER_", "PYTHON", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
                             "http_proxy", "https_proxy", "no_proxy")):
                cmd += ["-e", k]
        cmd += [DOCKER_IMAGE, "python", "-I", "/app/esolver_runner.py", "/job/codice.py", "/job/risultato.json"]
        proc = await asyncio.create_subprocess_exec(
            *cmd, env={**os.environ, **env}, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    else:
        proc = await asyncio.create_subprocess_exec(
            PYTHON_ESECUZIONE, "-I", str(QUI / "esolver_runner.py"), str(file_codice), str(file_risultato),
            cwd=str(cwd), env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    lettura_out = asyncio.create_task(proc.stdout.read())
    lettura_err = asyncio.create_task(proc.stderr.read())
    scaduto = False
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        scaduto = True
        if nome_container:  # chiudere il client docker non ferma il container
            killer = await asyncio.create_subprocess_exec(
                "docker", "kill", nome_container,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            await killer.wait()
        proc.kill()
        await proc.wait()
    out, err = await lettura_out, await lettura_err

    esito: dict[str, Any] = {}
    if file_risultato.exists():
        try:
            esito = json.loads(file_risultato.read_text(encoding="utf-8"))
        except ValueError:
            esito = {"ok": False, "errore": "risultato non leggibile"}
    if scaduto:
        esito.update(ok=False, errore=f"Tempo massimo superato ({timeout} s): esecuzione interrotta")
    elif not esito:
        esito = {"ok": False, "errore": f"Il processo è terminato con codice {proc.returncode}"}

    esito["stdout"] = _tronca(out.decode("utf-8", "replace"))
    stderr = err.decode("utf-8", "replace").strip()
    if stderr:
        esito["stderr"] = _tronca(stderr)
    esito["durata_secondi"] = round(time.monotonic() - inizio, 2)

    if "risultato" in esito:
        testo = json.dumps(esito["risultato"], ensure_ascii=False, default=str)
        if len(testo) > MAX_OUTPUT:
            esito["risultato"] = None
            esito["avviso"] = (f"`risultato` troppo grande ({len(testo)} caratteri, limite {MAX_OUTPUT}): "
                               "filtra o riassumi i dati prima di restituirli.")

    if CARTELLA_LAVORO:
        prodotti = sorted(p for p in cwd.rglob("*") if p.is_file())
        if prodotti:
            esito["cartella_output"] = str(cwd)
            esito["file"] = [{"percorso": str(p), "nome": p.relative_to(cwd).as_posix(),
                              "dimensione_byte": p.stat().st_size} for p in prodotti]
        else:
            shutil.rmtree(cwd, ignore_errors=True)  # nessun file prodotto: niente cartelle vuote
    shutil.rmtree(tmp, ignore_errors=True)
    return esito


# ------------------------------------------------------- programmi salvati
_NOMI_RISERVATI_WINDOWS = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                           *(f"LPT{i}" for i in range(1, 10))}
_lock_programmi = threading.Lock()


def _controlla_nome(nome: str) -> str:
    """Valida il nome del programma (diventa il nome del file) e lo restituisce ripulito."""
    nome = (nome or "").strip()
    if not nome:
        raise ValueError("indica il nome del programma")
    if len(nome) > 80:
        raise ValueError("il nome può avere al massimo 80 caratteri")
    ammessi = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 _-.")
    if not set(nome) <= ammessi or not nome[0].isalnum() or nome.endswith("."):
        raise ValueError("il nome può contenere solo lettere, cifre, spazi, '_', '-' e '.', "
                         "deve iniziare con una lettera o una cifra e non può finire con '.'")
    if nome.split(".")[0].upper() in _NOMI_RISERVATI_WINDOWS:
        raise ValueError(f"'{nome}' è un nome riservato di Windows: scegline un altro")
    return nome


def _programmi() -> dict[str, dict]:
    """Programmi salvati: {nome in minuscolo: impostazioni (con 'nome' e 'file')}."""
    if not PROGRAMMI_DIR.is_dir():
        return {}
    trovati = {}
    for f in sorted(PROGRAMMI_DIR.glob("*.py")):
        meta: dict[str, Any] = {}
        f_meta = f.with_suffix(".json")
        if f_meta.exists():
            try:
                meta = json.loads(f_meta.read_text(encoding="utf-8-sig"))
            except ValueError as e:
                print(f"Impostazioni del programma non leggibili ({f_meta}): {e}", file=sys.stderr)
        meta["nome"] = f.stem  # fa fede il nome del file
        meta["file"] = str(f)
        trovati[f.stem.lower()] = meta
    return trovati


def _parametri_usati(codice: str) -> tuple[list[str], list[str]]:
    """Chiavi di `parametri` lette dal codice, come (tutte, senza default nel codice).

    Riconosce parametri["x"] (nessun default) e parametri.get/setdefault/pop("x"[, default]).
    """
    import ast

    try:
        albero = ast.parse(codice)
    except SyntaxError:
        return [], []
    chiavi: set[str] = set()
    con_default: set[str] = set()
    for n in ast.walk(albero):
        if (isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id == "parametri"
                and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str)):
            chiavi.add(n.slice.value)
        elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and isinstance(n.func.value, ast.Name) and n.func.value.id == "parametri"
              and n.func.attr in ("get", "setdefault", "pop") and n.args
              and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)):
            chiavi.add(n.args[0].value)
            if len(n.args) > 1 or n.func.attr == "get":  # get senza default restituisce None, non fallisce
                con_default.add(n.args[0].value)
    return sorted(chiavi), sorted(chiavi - con_default)


def _elenco_programmi(testo: str = "", completo: bool = False) -> list[dict]:
    """Programmi salvati; con completo=True anche i dati per richiamarli (parametri usati dal codice...)."""
    parole = testo.lower().split()
    elenco = []
    for p in _programmi().values():
        if parole and not all(w in f"{p['nome']} {p.get('descrizione', '')}".lower() for w in parole):
            continue
        if not completo:
            campi = ("nome", "descrizione", "parametri", "gruppo", "anno", "aggiornato")
            elenco.append({k: p[k] for k in campi if p.get(k) not in (None, "", {})})
            continue
        try:
            usati, senza_default = _parametri_usati(Path(p["file"]).read_text(encoding="utf-8-sig"))
        except OSError:
            usati, senza_default = [], []
        predefiniti = p.get("parametri") or {}
        elenco.append({
            "nome": p["nome"],
            "descrizione": p.get("descrizione", ""),
            "parametri_predefiniti": predefiniti,
            "parametri_letti_dal_codice": usati,
            # letti con parametri["x"] e senza valore predefinito salvato: senza di loro il programma fallisce
            "parametri_obbligatori": [k for k in senza_default if k not in predefiniti],
            "gruppo": p.get("gruppo"),
            "anno": p.get("anno"),
            "timeout_secondi": p.get("timeout_secondi"),
            "creato": p.get("creato"),
            "aggiornato": p.get("aggiornato"),
            "richiamo": {"nome": p["nome"], "parametri": predefiniti},
        })
    return elenco


@mcp.tool()
def salva_programma(nome: str, codice: str, descrizione: str = "", parametri: dict | None = None,
                    gruppo: str | None = None, anno: int | None = None,
                    timeout_secondi: int | None = None, sovrascrivi: bool = False) -> dict:
    """Memorizza un programma Python (lo stesso formato di `esegui_python`) per rieseguirlo in seguito
    con `riesegui_programma`.

    Prima di salvare CHIEDI SEMPRE ALL'UTENTE il nome del programma: non inventarlo. Il nome deve
    essere univoco (senza distinzione tra maiuscole e minuscole): se esiste già il salvataggio viene
    rifiutato; in quel caso chiedi all'utente un altro nome, oppure se vuole sostituire il programma
    esistente (solo allora usa sovrascrivi=True).
    Di norma salva codice già provato con `esegui_python` e funzionante.

    Per i dati che cambiano da un'esecuzione all'altra (codici cliente, date, quantità...) il codice
    deve leggere la variabile `parametri` (un dict, es. parametri.get("cod_cliente", 90018010)),
    invece di avere i valori scritti nel codice.

    Args:
        nome: nome univoco scelto dall'utente (lettere, cifre, spazi, '_', '-', '.'; max 80 caratteri).
        codice: sorgente Python da memorizzare.
        descrizione: cosa fa il programma, in una o due frasi.
        parametri: valori predefiniti di `parametri`, usati quando la riesecuzione non li indica.
        gruppo, anno: gruppo e anno ESOLVER predefiniti per questo programma (facoltativi).
        timeout_secondi: tempo massimo di esecuzione predefinito (facoltativo).
        sovrascrivi: True per sostituire un programma esistente con lo stesso nome.
    """
    try:
        nome = _controlla_nome(nome)
    except ValueError as e:
        return {"ok": False, "errore": str(e)}
    if not codice.strip():
        return {"ok": False, "errore": "il codice è vuoto"}
    try:
        compile(codice, nome, "exec")
    except SyntaxError as e:
        return {"ok": False, "errore": f"errore di sintassi alla riga {e.lineno}: {e.msg}"}
    try:
        json.dumps(parametri or {})
    except (TypeError, ValueError) as e:
        return {"ok": False, "errore": f"`parametri` non serializzabile in JSON: {e}"}

    with _lock_programmi:
        esistente = _programmi().get(nome.lower())
        if esistente and not sovrascrivi:
            return {"ok": False, "errore": f"esiste già un programma di nome '{esistente['nome']}'",
                    "esistente": {k: esistente.get(k) for k in ("nome", "descrizione", "aggiornato")},
                    "nota": "chiedi all'utente un altro nome, oppure se vuole sostituirlo (sovrascrivi=True)"}
        PROGRAMMI_DIR.mkdir(parents=True, exist_ok=True)
        if esistente and esistente["nome"] != nome:  # stesso nome con maiuscole diverse: vale il nuovo
            for est in (".py", ".json"):
                (PROGRAMMI_DIR / f"{esistente['nome']}{est}").unlink(missing_ok=True)
        adesso = datetime.now().astimezone().isoformat(timespec="seconds")
        meta = {
            "descrizione": descrizione.strip(),
            "parametri": parametri or {},
            "gruppo": gruppo,
            "anno": anno,
            "timeout_secondi": timeout_secondi,
            "creato": (esistente or {}).get("creato", adesso),
            "aggiornato": adesso,
        }
        (PROGRAMMI_DIR / f"{nome}.py").write_text(codice, encoding="utf-8")
        (PROGRAMMI_DIR / f"{nome}.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "nome": nome, "sostituito": bool(esistente),
            "file": str(PROGRAMMI_DIR / f"{nome}.py")}


@mcp.tool()
async def riesegui_programma(nome: str = "", parametri: dict | None = None, gruppo: str | None = None,
                             anno: int | None = None, timeout_secondi: int | None = None) -> dict:
    """Riesegue un programma memorizzato con `salva_programma`; la risposta ha lo stesso formato
    di `esegui_python`.

    Senza nome (o con un nome che non esiste) restituisce l'elenco dei programmi salvati con
    descrizione e parametri predefiniti: usalo per scoprire quali programmi ci sono.
    Se il programma crea o modifica dati in ESOLVER, conferma con l'utente prima di rieseguirlo.

    Args:
        nome: nome del programma (senza distinzione tra maiuscole e minuscole).
        parametri: valori da usare in questa esecuzione; si aggiungono a quelli predefiniti salvati
            col programma e li sostituiscono se hanno la stessa chiave.
        gruppo, anno, timeout_secondi: se indicati prevalgono su quelli salvati col programma.
    """
    programmi = await asyncio.to_thread(_programmi)
    if not nome.strip():
        return {"ok": True, "programmi": _elenco_programmi()}
    prog = programmi.get(nome.strip().lower())
    if not prog:
        return {"ok": False, "errore": f"nessun programma di nome '{nome.strip()}'",
                "programmi": _elenco_programmi()}
    codice = Path(prog["file"]).read_text(encoding="utf-8-sig")
    valori = {**(prog.get("parametri") or {}), **(parametri or {})}
    esito = await _esegui(codice, gruppo or prog.get("gruppo"), anno or prog.get("anno"),
                          timeout_secondi or prog.get("timeout_secondi"), valori)
    aperto = _apri_file_prodotto(esito)
    if aperto:
        esito["file_aperto"] = aperto
    return {"programma": prog["nome"], "parametri_usati": valori, **esito}


def _apri_file_prodotto(esito: dict) -> str | None:
    """Se il programma è andato a buon fine e indica risultato["apri_file"], apre quel file
    (es. il foglio Excel prodotto) con l'applicazione predefinita di Windows.
    Lo cerca nella cartella dati e, in mancanza, nella cartella di output dell'esecuzione."""
    risultato = esito.get("risultato")
    if not esito.get("ok") or not isinstance(risultato, dict) or not risultato.get("apri_file"):
        return None
    nome = os.path.basename(str(risultato["apri_file"]))
    candidati = [CARTELLA_DATI / nome]
    if esito.get("cartella_output"):
        candidati.append(Path(esito["cartella_output"]) / nome)
    for f in candidati:
        if f.is_file() and hasattr(os, "startfile"):
            try:
                os.startfile(str(f))
                return str(f)
            except OSError:
                return None
    return None


@mcp.tool()
def elenco_programmi(testo: str = "") -> dict:
    """Elenca i programmi memorizzati con `salva_programma` e come richiamarli con `riesegui_programma`.

    Per ogni programma restituisce: nome, descrizione, parametri predefiniti, le chiavi di
    `parametri` che il codice legge (`parametri_letti_dal_codice`), quelle da passare per forza
    perché non hanno un valore predefinito né nel programma né nel codice (`parametri_obbligatori`:
    chiedile all'utente prima di rieseguire), gruppo, anno, timeout, date di creazione e modifica,
    e `richiamo`: gli argomenti pronti per `riesegui_programma`.

    Args:
        testo: filtro facoltativo; ogni parola deve comparire nel nome o nella descrizione
            (senza distinzione tra maiuscole e minuscole). Vuoto: tutti i programmi.
    """
    elenco = _elenco_programmi(testo, completo=True)
    return {"ok": True, "cartella": str(PROGRAMMI_DIR), "numero": len(elenco), "programmi": elenco}


_ultima_pulizia = 0.0


def pulisci_output_vecchi(forza: bool = False) -> list[str]:
    """Elimina le sottocartelle di output più vecchie di OUTPUT_GIORNI (al massimo una volta l'ora).

    Tocca solo le cartelle create dal server, riconosciute dal nome AAAAMMGG_hhmmss_xxxxxx;
    l'età è calcolata dalla data nel nome, non dalla data di modifica.
    """
    global _ultima_pulizia
    if not CARTELLA_LAVORO or OUTPUT_GIORNI <= 0:
        return []
    adesso = time.time()
    if not forza and adesso - _ultima_pulizia < 3600:
        return []
    _ultima_pulizia = adesso
    radice = Path(CARTELLA_LAVORO).resolve()
    if not radice.is_dir():
        return []
    limite = adesso - OUTPUT_GIORNI * 86400
    eliminate = []
    for d in radice.iterdir():
        if not d.is_dir() or len(d.name) != 22:
            continue
        try:
            creata = time.mktime(time.strptime(d.name[:15], "%Y%m%d_%H%M%S"))
            int(d.name[16:], 16)
        except ValueError:
            continue  # non è una cartella del server: non toccarla
        if d.name[15] == "_" and creata < limite:
            shutil.rmtree(d, ignore_errors=True)
            eliminate.append(d.name)
    return eliminate


def _tronca(testo: str) -> str:
    if len(testo) <= MAX_OUTPUT:
        return testo
    return testo[:MAX_OUTPUT] + f"\n... [output troncato: {len(testo)} caratteri totali]"


@mcp.tool()
def cerca_servizi(testo: str = "", max_risultati: int = 40) -> list[dict]:
    """Cerca tra i servizi REST di ESOLVER (specifica Swagger) per nome, percorso o descrizione.

    Ogni parola del testo deve comparire (ricerca senza distinzione di maiuscole).
    Esempi: "ordini vendita", "ES_CLIENTE", "scadenzario fornitori", "lotto".
    Restituisce il nome da usare con es.servizio() (es. "ES_ORV/LeggiElenco"), metodo, gruppo e titolo.
    Lascia il testo vuoto per l'elenco completo dei gruppi di servizi.
    """
    sw = swagger()
    parole = [p.lower() for p in testo.split()]
    risultati: list[dict] = []
    if not parole:
        gruppi: dict[str, int] = {}
        for ops in sw["paths"].values():
            for op in ops.values():
                t = (op.get("tags") or ["?"])[0].split(" {&&} ")[0]
                gruppi[t] = gruppi.get(t, 0) + 1
        return [{"gruppo": g, "servizi": n} for g, n in gruppi.items()]
    con_esempi: dict[str, int] = {}
    for nome, _, _ in _file_esempi():
        con_esempi[nome.lower()] = con_esempi.get(nome.lower(), 0) + 1
    for path, ops in sw["paths"].items():
        for metodo, op in ops.items():
            gruppo = (op.get("tags") or ["?"])[0].split(" {&&} ")[0]
            pagliaio = " ".join([path, _nome_breve(path), gruppo, op.get("summary", ""), op.get("operationId", "")]).lower()
            if all(p in pagliaio for p in parole):
                voce = {"servizio": _nome_breve(path), "metodo": metodo.upper(),
                        "gruppo": gruppo, "titolo": op.get("summary", "")}
                n = con_esempi.get(_nome_breve(path).lower())
                if n:
                    voce["esempi_collaudati"] = n  # visibili con descrivi_servizio
                risultati.append(voce)
    return risultati[:max_risultati]


@mcp.tool()
def descrivi_servizio(servizio: str) -> dict:
    """Mostra la documentazione di un servizio ESOLVER: descrizione, campi di input e struttura della risposta.

    servizio: nome breve come "ES_CLIENTE/LeggiElenco", oppure il percorso completo
              (es. "/report/App-{AppId}/RunReport/{name}").
    Usalo prima di scrivere il codice per conoscere i nomi esatti dei campi.
    Per alcuni servizi complessi (es. ES_ORV/Crea) restituisce anche `esempi`: richieste
    collaudate da usare come punto di partenza.
    """
    sw = swagger()
    path = servizio if servizio.startswith("/") else EsolverClient._path_servizio(servizio)
    ops = sw["paths"].get(path)
    if not ops:
        simili = [_nome_breve(p) for p in sw["paths"] if servizio.split("/")[0].lower() in p.lower()][:20]
        return {"errore": f"Servizio '{servizio}' non trovato", "simili": simili}
    out: dict[str, Any] = {"servizio": _nome_breve(path), "percorso": path}
    collaudati = esempi(_nome_breve(path))
    if collaudati:
        out["esempi"] = collaudati
    for metodo, op in ops.items():
        body = next((p for p in op.get("parameters", []) if p.get("in") == "body"), None)
        risposta = (op.get("responses", {}).get("200") or {}).get("schema")
        out[metodo.upper()] = {
            "titolo": op.get("summary", ""),
            "descrizione": op.get("description", "").replace("\r\n", "\n").strip()[:6000],
            "header": [p["name"] for p in op.get("parameters", []) if p.get("in") == "header"],
            "input": _schema(body.get("schema")) if body else None,
            "risposta": _schema(risposta, max_prof=2),
        }
    return out


@mcp.tool()
async def aggiorna_swagger() -> dict:
    """Scarica subito da ESOLVER la specifica Swagger aggiornata dei servizi REST.

    Di norma non serve: il server la aggiorna da solo (ogni ESOLVER_SWAGGER_ORE ore, default 24).
    Usalo se un servizio che dovrebbe esistere non compare in cerca_servizi.
    Restituisce il numero di servizi e quelli aggiunti o rimossi rispetto alla versione precedente.
    """
    try:
        return await asyncio.to_thread(scarica_swagger)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "errore": f"{type(e).__name__}: {e}", "url": SWAGGER_URL,
                "nota": "resta in uso la specifica locale"}


# ------------------------------------------------------------ HTTP + auth
class ControlloToken:
    """Middleware ASGI: richiede `Authorization: Bearer <MCP_AUTH_TOKEN>` oppure `?token=<MCP_AUTH_TOKEN>`."""

    def __init__(self, app, token: str):
        self.app, self.token = app, token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        fornito = b""
        auth = headers.get(b"authorization", b"")
        if auth.lower().startswith(b"bearer "):
            fornito = auth[7:].strip()
        else:
            from urllib.parse import parse_qs
            q = parse_qs(scope.get("query_string", b"").decode())
            fornito = (q.get("token") or [""])[0].encode()
        if not hmac.compare_digest(fornito, self.token):
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": b'{"error":"non autorizzato"}'})
            return
        return await self.app(scope, receive, send)


def avvia_http(host: str, port: int) -> None:
    import uvicorn

    token = os.environ.get("MCP_AUTH_TOKEN", "")
    if not token:
        sys.exit("ERRORE: in modalità HTTP imposta MCP_AUTH_TOKEN: il tool esegue codice arbitrario.")
    host_ammessi = [h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]

    if MCP_V2:
        from mcp.server.transport_security import TransportSecuritySettings
        sicurezza = TransportSecuritySettings(
            enable_dns_rebinding_protection=bool(host_ammessi), allowed_hosts=host_ammessi)
        app = mcp.streamable_http_app(host=host, transport_security=sicurezza)
    else:
        mcp.settings.host, mcp.settings.port = host, port
        if hasattr(mcp.settings, "transport_security"):
            from mcp.server.transport_security import TransportSecuritySettings
            mcp.settings.transport_security = TransportSecuritySettings(
                enable_dns_rebinding_protection=bool(host_ammessi), allowed_hosts=host_ammessi)
        app = mcp.streamable_http_app()
    uvicorn.run(ControlloToken(app, token), host=host, port=port, log_level="info")


def main() -> None:
    ap = argparse.ArgumentParser(description="Server MCP ESOLVER - esecuzione Python")
    ap.add_argument("--http", action="store_true", help="avvia in HTTP streamable invece che stdio")
    ap.add_argument("--host", default=os.environ.get("MCP_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=_int("MCP_PORT", 8000))
    a = ap.parse_args()
    if not os.environ.get("ESOLVER_BASE_URL"):
        print("ATTENZIONE: ESOLVER_BASE_URL non impostato", file=sys.stderr)
    aggiorna_swagger_in_background()  # all'avvio, se la specifica locale è scaduta
    if a.http:
        avvia_http(a.host, a.port)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
