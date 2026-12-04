# esolver-mcp — server MCP per eseguire Python sui servizi REST di ESOLVER

Il server espone questi tool:

| Tool | Cosa fa |
|---|---|
| `esegui_python` | Riceve un sorgente Python e lo esegue in un processo separato, con un client ESOLVER già autenticato (`es`). Restituisce `stdout`, eventuale errore e la variabile `risultato`. |
| `cerca_servizi` | Cerca nella specifica Swagger (`esolver_swagger.json`) i servizi disponibili. |
| `descrivi_servizio` | Mostra descrizione, campi di input e struttura della risposta di un servizio. |
| `aggiorna_swagger` | Riscarica subito la specifica da ESOLVER e indica i servizi aggiunti o rimossi. |
| `salva_programma` | Memorizza un programma con un nome univoco (scelto dall'utente) per riusarlo in seguito. |
| `riesegui_programma` | Riesegue un programma memorizzato, eventualmente con `parametri` diversi; senza nome elenca i programmi salvati. |
| `elenco_programmi` | Elenca i programmi memorizzati (filtrabili per testo) con parametri predefiniti, chiavi di `parametri` lette dal codice, gruppo, anno e gli argomenti pronti per `riesegui_programma`. |

### Programmi salvati

Ogni programma è salvato in `programmi/` (o nella cartella `ESOLVER_PROGRAMMI`) come due file:
`<nome>.py` con il codice e `<nome>.json` con descrizione, `parametri` predefiniti, gruppo, anno e
timeout. Il nome è univoco senza distinzione tra maiuscole e minuscole: un nome già usato viene
rifiutato, a meno di chiedere esplicitamente di sostituirlo (`sovrascrivi=True`).

Nel codice la variabile `parametri` (un dict) contiene i valori passati all'esecuzione, uniti a quelli
predefiniti del programma: così lo stesso programma si riesegue con clienti, date o quantità diverse.
La variabile esiste anche in `esegui_python`, che accetta lo stesso argomento `parametri`.
I file si possono modificare a mano e vengono riletti a ogni chiamata.

## File

- `esolver_mcp_server.py`: il server MCP (stdio oppure HTTP)
- `esolver_runner.py`: il processo figlio che esegue il codice
- `esolver_client.py`: il client REST ESOLVER, usabile anche da solo nei tuoi script
- `esolver_swagger.json`: la specifica delle API. Si aggiorna da sola: all'avvio e poi ogni
  `ESOLVER_SWAGGER_ORE` ore (default 24, `0` = mai) il server la riscarica da
  `ESOLVER_BASE_URL/swagger/docs/1.0` (oppure da `ESOLVER_SWAGGER_URL`), in background. La versione
  precedente resta in `esolver_swagger.prev.json`; se il download fallisce resta in uso quella locale.
- `.env.example`: la configurazione

## Installazione

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows   (Linux/macOS: source .venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env          # poi compila ESOLVER_BASE_URL, ESOLVER_USER, ESOLVER_PASSWORD
```

Funziona con Python 3.10+ e con la libreria `mcp` sia 1.x sia 2.x.

## Uso con Claude Desktop o Claude Code (stdio, sul tuo PC)

In `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "esolver-python": {
      "command": "C:\\esolver-mcp\\.venv\\Scripts\\python.exe",
      "args": ["C:\\esolver-mcp\\esolver_mcp_server.py"]
    }
  }
}
```

Con Claude Code: `claude mcp add esolver-python -- C:\esolver-mcp\.venv\Scripts\python.exe C:\esolver-mcp\esolver_mcp_server.py`

## Uso come connettore remoto (HTTP)

```bash
python esolver_mcp_server.py --http --host 0.0.0.0 --port 8000
```

- L'endpoint è `/mcp`.
- `MCP_AUTH_TOKEN` è **obbligatorio**: senza, il server non parte. Il client lo invia come `Authorization: Bearer <token>`, oppure nell'URL: `https://mcp.miodominio.it/mcp?token=<token>`. L'URL serve per i client che non permettono di impostare header, come i connettori personalizzati di claude.ai.
- Pubblicalo **solo in HTTPS**, dietro un reverse proxy (IIS, nginx, Caddy), e imposta `MCP_ALLOWED_HOSTS` con il nome pubblico.

## Cosa può fare il codice

```python
# servizio REST: "SERVIZIO/Operazione" -> POST /api/SERVIZIO/App-{AppId}/Operazione
r = es.servizio("ES_CLIENTE/LeggiElenco", {"ElencoCodCliFor": "90018010, 90017945"})
risultato = [{"cod": c["CodCliFor"], "ragsoc": c["RagSoc1"]} for c in r["Dati"]]

# gruppo/anno diversi solo per una chiamata
es.servizio("ES_ORV/LeggiElenco", {...}, gruppo="XX", anno=2025)

# solleva un'eccezione se Risposta.Errori non è vuoto
es.servizio("ES_ORV/Crea", ordine, controlla_esito=True)

# report abilitati per il Web
righe = es.report("NOME_REPORT", [filtro("DataDoc", "tra", "20260101", "20261231"),
                                  filtro("CodCliFor", "in", "90018010", "90017945")], take=0)
es.report_filtri("NOME_REPORT")     # filtri disponibili
es.report_pdf("NOME_REPORT", file="stampa.pdf")

# sistema e percorsi liberi
es.gruppi(); es.anni(); es.operatori()
es.get("/System/App-{AppId}/GetDomini")
```

### File prodotti (grafici, PDF, CSV...)

Con `ESOLVER_CARTELLA_LAVORO` impostata, ogni esecuzione gira in una propria sottocartella
(`<cartella>\AAAAMMGG_hhmmss_<id>\`), disponibile nel codice anche come `CARTELLA_OUTPUT`.
Basta salvare con un nome relativo:

```python
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
plt.bar(["gen", "feb"], [3, 5]); plt.savefig("ordini.png")
```

La risposta di `esegui_python` contiene `cartella_output` e `file`, cioè l'elenco dei file creati con
`percorso` (completo, sul server), `nome` e `dimensione_byte`. Se l'esecuzione non crea file, la
sottocartella viene eliminata. Senza `ESOLVER_CARTELLA_LAVORO` i file finiscono in una cartella
temporanea e vengono cancellati.

Le sottocartelle più vecchie di `ESOLVER_OUTPUT_GIORNI` giorni (default 7, `0` = mai) vengono eliminate
automaticamente, al massimo una volta l'ora, all'avvio di un'esecuzione. Vengono toccate solo le cartelle
con il nome creato dal server; l'età si calcola dalla data nel nome.

Librerie nell'immagine Docker: matplotlib, seaborn, plotly, pandas, numpy, openpyxl (Excel).

Operatori di `filtro()`: `=` `!=` `tra` `>` `>=` `<` `<=` `inizia` `finisce` `contiene` `in` `non_in`.

## Sicurezza: leggere prima di metterlo in produzione

Il tool esegue **codice arbitrario** con i permessi dell'utente che fa girare il server, e con un token ESOLVER valido.

- **Credenziali:** utente e password ESOLVER restano nel processo del server. Il codice eseguito riceve solo il token, il gruppo e l'anno, e non vede `ESOLVER_PASSWORD` né `MCP_AUTH_TOKEN`.
- **Limiti di esecuzione:** il codice gira in un processo separato con timeout (default 120 s, massimo 600 s). L'output oltre 100.000 caratteri viene troncato.
- **Non è una sandbox:** il codice può leggere file, usare la rete e lanciare comandi. In produzione fallo girare con un **utente di sistema dedicato senza privilegi**, oppure in un container o una VM, e con un **utente ESOLVER con i soli permessi necessari**.
- **Container Docker:** `docker build -f Dockerfile.runner -t esolver-runner .`, poi `ESOLVER_DOCKER_IMAGE=esolver-runner` nel `.env`. Se la rete fa ispezione TLS (es. Akamai Enterprise), metti il certificato radice in `certs/*.crt` (formato PEM) prima della build.
- **`ESOLVER_SOLA_LETTURA=1`:** blocca le operazioni di scrittura fatte tramite `es`. Protegge da errori, ma chi scrive codice ostile può aggirarla, perché ha comunque il token.
