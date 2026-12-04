"""
Client minimale per i servizi REST di ESOLVER (Sistemi).

Usato in due modi:
  1. dal server MCP, per ottenere e rinnovare il token;
  2. dal codice Python eseguito dal tool `esegui_python`, dove un'istanza
     già autenticata è disponibile come variabile `es`.

Convenzioni delle API ESOLVER (dalla specifica Swagger):
  - autenticazione: POST /auth/App-{AppId}/Token  body {"User": ..., "Key": sha256(password)}
  - servizi:        POST /api/<SERVIZIO>/App-{AppId}/<Operazione>
  - report:         POST /report/App-{AppId}/RunReport/<nome>
  - sistema:        GET  /System/App-{AppId}/GetGruppi ...
  - header:         X-BC-Authorization (token), X-BC-Gruppo, X-BC-GruppoPwd (sha256), X-BC-Anno
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Iterable

import requests

# Operazioni che modificano dati: bloccate se sola_lettura=True
OPERAZIONI_SCRITTURA = (
    "crea", "aggiorna", "elimina", "inserisci", "archivia", "rendidefinitivo",
    "importa", "trasmetti", "conferma", "postjob", "upload", "createws",
    "inserimentomultiplo",
)

# Operatori dei filtri report
OP = {
    "=": 1, "!=": 2, "tra": 3, ">": 4, ">=": 5, "<": 6, "<=": 7,
    "inizia": 8, "finisce": 9, "contiene": 10, "in": 11, "non_in": 12,
}


def sha256(testo: str) -> str:
    return hashlib.sha256(testo.encode("utf-8")).hexdigest()


class EsolverError(Exception):
    def __init__(self, messaggio: str, status: int | None = None, dettaglio: Any = None):
        super().__init__(messaggio)
        self.status = status
        self.dettaglio = dettaglio


class EsolverClient:
    def __init__(
        self,
        base_url: str,
        app_id: str = "Sistemi",
        *,
        token: str | None = None,
        user: str | None = None,
        password: str | None = None,
        password_sha256: str | None = None,
        gruppo: str | None = None,
        gruppo_pwd_sha256: str | None = None,
        anno: str | int | None = None,
        timeout: float = 60,
        sola_lettura: bool = False,
        verify_ssl: bool | str = True,
    ):
        self.base_url = base_url.rstrip("/")
        self.app_id = app_id
        self.token = token
        self.user = user
        self._key = password_sha256 or (sha256(password) if password else None)
        self.gruppo = gruppo
        self.gruppo_pwd_sha256 = gruppo_pwd_sha256
        self.anno = str(anno) if anno else None
        self.timeout = timeout
        self.sola_lettura = sola_lettura
        self.session = requests.Session()
        self.session.verify = verify_ssl

    # ------------------------------------------------------------------ config
    @classmethod
    def from_env(cls, prefix: str = "ESOLVER_") -> "EsolverClient":
        e = lambda k, d=None: os.environ.get(prefix + k, d)  # noqa: E731
        gpwd = e("GRUPPO_PWD_SHA256") or (sha256(e("GRUPPO_PWD")) if e("GRUPPO_PWD") else None)
        verify: bool | str = True
        if e("CA_BUNDLE"):
            verify = e("CA_BUNDLE")
        elif e("VERIFY_SSL", "1") in ("0", "false", "False", "no"):
            verify = False
        return cls(
            base_url=e("BASE_URL", ""),
            app_id=e("APP_ID", "Sistemi"),
            token=e("TOKEN"),
            user=e("USER"),
            password=e("PASSWORD"),
            password_sha256=e("PASSWORD_SHA256"),
            gruppo=e("GRUPPO", "WM"),
            gruppo_pwd_sha256=gpwd,
            anno=e("ANNO"),
            timeout=float(e("HTTP_TIMEOUT", "60")),
            sola_lettura=e("SOLA_LETTURA", "0") in ("1", "true", "True", "si", "yes"),
            verify_ssl=verify,
        )

    # ------------------------------------------------------------ autenticazione
    def login(self) -> str:
        """Richiede un nuovo token con utente e password."""
        if not (self.user and self._key):
            raise EsolverError("Credenziali mancanti: impossibile richiedere il token")
        r = self.session.post(
            self._url("/auth/App-{AppId}/Token"),
            json={"User": self.user, "Key": self._key},
            timeout=self.timeout,
        )
        if r.status_code != 200:
            raise EsolverError(f"Login fallito (HTTP {r.status_code})", r.status_code, r.text[:2000])
        try:
            val = r.json()
        except ValueError:
            val = r.text
        if isinstance(val, dict):  # risposta con X-BC-JSON
            val = val.get("Token") or val.get("token") or next(iter(val.values()))
        self.token = str(val).strip().strip('"')
        return self.token

    def verifica_token(self) -> dict:
        """Restituisce {StartDate, EndDate, IsValid, MinuteRemaining}."""
        return self._request("POST", "/auth/App-{AppId}/CheckToken", {"Token": self.token}, auth=False)

    # ---------------------------------------------------------------- chiamate
    def servizio(
        self,
        servizio: str,
        dati: dict | list | None = None,
        *,
        gruppo: str | None = None,
        anno: str | int | None = None,
        controlla_esito: bool = False,
        headers: dict | None = None,
    ) -> Any:
        """
        Chiama un servizio ESOLVER.

        servizio: "ES_CLIENTE/LeggiElenco"  -> POST /api/ES_CLIENTE/App-{AppId}/LeggiElenco
                  oppure un percorso completo "/api/ES_ORV/App-{AppId}/Leggi"
        dati:     corpo JSON della richiesta
        controlla_esito: se True solleva EsolverError quando Risposta.Errori non è vuoto
        """
        path = self._path_servizio(servizio)
        self._controlla_scrittura(path)
        res = self._request("POST", path, dati or {}, gruppo=gruppo, anno=anno, extra_headers=headers)
        if controlla_esito:
            errori = errori_risposta(res)
            if errori:
                raise EsolverError(f"{servizio}: il servizio ha restituito errori", 200, errori)
        return res

    # alias brevi
    call = servizio

    def post(self, path: str, dati: Any = None, **kw) -> Any:
        """POST su un percorso qualsiasi (es. '/report/App-{AppId}/Info/NOME')."""
        self._controlla_scrittura(path)
        return self._request("POST", path, dati if dati is not None else {}, **kw)

    def get(self, path: str, **kw) -> Any:
        return self._request("GET", path, None, **kw)

    # ----------------------------------------------------------------- report
    def report(
        self,
        nome: str,
        filtri: Iterable[dict] | None = None,
        *,
        skip: int | None = 0,
        take: int | None = 0,
        digitati: dict | None = None,
        versione2: bool = True,
        gruppo: str | None = None,
        anno: str | int | None = None,
    ) -> Any:
        """
        Esegue un report abilitato per il Web.
        filtri: lista creata con filtro(...), es. [filtro("CodCliFor", "=", "90018010")]
        take=0 restituisce tutte le righe.
        """
        body: dict[str, Any] = {}
        if skip is not None:
            body["Skip"] = skip
        if take is not None:
            body["Take"] = take
        if filtri:
            body["Filters"] = list(filtri)
        if digitati:
            body["Digits"] = [{"Name": k, "Value": v} for k, v in digitati.items()]
        path = ("/report/App-{AppId}/RunReport/" if versione2 else "/report/App-{AppId}/") + nome
        return self._request("POST", path, body, gruppo=gruppo, anno=anno)

    def report_filtri(self, nome: str) -> Any:
        """Filtri e campi digitati disponibili per il report."""
        return self._request("GET", "/report/App-{AppId}/" + nome, None)

    def report_info(self, nome: str) -> Any:
        """Struttura (colonne) del report."""
        return self._request("GET", "/report/App-{AppId}/Info/" + nome, None)

    def report_pdf(self, nome: str, filtri: Iterable[dict] | None = None, file: str | None = None, **kw) -> bytes:
        """Esegue il report e restituisce il PDF (bytes); se `file` è indicato lo salva."""
        body: dict[str, Any] = {"Skip": 0, "Take": 0}
        if filtri:
            body["Filters"] = list(filtri)
        r = self._raw("POST", "/report/App-{AppId}/PrintReport/" + nome, body, **kw)
        contenuto = r.content
        # alcuni server restituiscono il PDF in base64 dentro un JSON
        if not contenuto.startswith(b"%PDF"):
            try:
                import base64
                val = r.json()
                if isinstance(val, dict):
                    val = next((v for v in val.values() if isinstance(v, str) and len(v) > 100), "")
                contenuto = base64.b64decode(val)
            except Exception:
                pass
        if file:
            with open(file, "wb") as f:
                f.write(contenuto)
        return contenuto

    # ---------------------------------------------------------------- sistema
    def gruppi(self) -> Any:
        return self.get("/System/App-{AppId}/GetGruppi")

    def anni(self) -> Any:
        return self.get("/System/App-{AppId}/GetAnni")

    def operatori(self) -> Any:
        return self.get("/System/App-{AppId}/GetOperatori")

    # ---------------------------------------------------------------- interni
    def _url(self, path: str) -> str:
        if not path.startswith("/"):
            path = "/" + path
        return self.base_url + path.replace("{AppId}", self.app_id)

    @staticmethod
    def _path_servizio(servizio: str) -> str:
        if servizio.startswith("/"):
            return servizio
        parti = servizio.strip("/").split("/")
        if len(parti) != 2:
            raise EsolverError(
                f"Servizio '{servizio}' non valido: usa 'SERVIZIO/Operazione', es. 'ES_CLIENTE/LeggiElenco'"
            )
        return f"/api/{parti[0]}/App-{{AppId}}/{parti[1]}"

    def _controlla_scrittura(self, path: str) -> None:
        if not self.sola_lettura:
            return
        op = path.rstrip("/").split("/")[-1].lower()
        if path.startswith("/report") or path.startswith("/auth"):
            return
        if any(op.startswith(w) for w in OPERAZIONI_SCRITTURA) or "aggiorna" in op:
            raise EsolverError(
                f"Operazione '{op}' bloccata: il server è configurato in sola lettura (ESOLVER_SOLA_LETTURA=1)"
            )

    def _headers(self, gruppo=None, anno=None, auth=True, extra=None) -> dict:
        h = {"Accept": "application/json"}
        if auth and self.token:
            h["X-BC-Authorization"] = self.token
        g = gruppo or self.gruppo
        if g:
            h["X-BC-Gruppo"] = g
            if self.gruppo_pwd_sha256:
                h["X-BC-GruppoPwd"] = self.gruppo_pwd_sha256
        a = anno or self.anno
        if a:
            h["X-BC-Anno"] = str(a)
        if extra:
            h.update(extra)
        return h

    def _raw(self, metodo, path, body, *, gruppo=None, anno=None, auth=True, extra_headers=None, _retry=True):
        r = self.session.request(
            metodo,
            self._url(path),
            json=body if metodo != "GET" else None,
            headers=self._headers(gruppo, anno, auth, extra_headers),
            timeout=self.timeout,
        )
        if r.status_code == 401 and _retry and self.user and self._key:
            self.login()
            return self._raw(metodo, path, body, gruppo=gruppo, anno=anno, auth=auth,
                             extra_headers=extra_headers, _retry=False)
        if r.status_code >= 400:
            try:
                det = r.json()
            except ValueError:
                det = r.text[:4000]
            raise EsolverError(f"{metodo} {path}: HTTP {r.status_code}", r.status_code, det)
        return r

    def _request(self, metodo, path, body, **kw) -> Any:
        r = self._raw(metodo, path, body, **kw)
        if not r.content:
            return None
        try:
            return r.json()
        except ValueError:
            return r.text


# ------------------------------------------------------------------- helper
def filtro(nome: str | None = None, op: str | int = "=", *valori, label: str | None = None) -> dict:
    """
    Crea un filtro per i report.
      filtro("CodCliFor", "=", "90018010")
      filtro("DataDoc", "tra", "20260101", "20261231")
      filtro(None, "in", "OCV", "OCX", label="Tipo documento")   # label in caso di omonimie
    Operatori: = != tra > >= < <= inizia finisce contiene in non_in  (oppure il codice numerico 1-12)
    """
    if len(valori) == 1 and isinstance(valori[0], (list, tuple)):
        valori = tuple(valori[0])
    f: dict[str, Any] = {"Operators": OP[op] if isinstance(op, str) else int(op),
                         "Values": [str(v) for v in valori]}
    if label:
        f["Label"] = label
    else:
        f["Name"] = nome
    return f


def errori_risposta(res: Any) -> list:
    """Estrae Risposta.Errori dalle risposte standard dei servizi ESOLVER."""
    if isinstance(res, dict):
        risp = res.get("Risposta") or {}
        if isinstance(risp, dict):
            return risp.get("Errori") or []
    return []
