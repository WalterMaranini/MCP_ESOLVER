import random
from datetime import date, timedelta

clienti   = parametri.get("clienti", [90085260, 90085261, 90085262, 90085263, 90085264, 90085265, 90085266])
articoli  = parametri.get("articoli", ["MCP_001", "MCP_002", "MCP_003"])
num_ord   = int(parametri.get("num_ordini", 10))
num_righe = int(parametri.get("righe_per_ordine", 50))
cond_pag  = str(parametri.get("cond_pagamento", "11"))
tipo_doc  = int(parametri.get("cod_tipo_doc", 88))
d_da      = date.fromisoformat(parametri.get("data_da", "2027-01-01"))
d_a       = date.fromisoformat(parametri.get("data_a", "2027-12-31"))
q_min, q_max = int(parametri.get("qta_min", 10)), int(parametri.get("qta_max", 100))
p_min, p_max = float(parametri.get("prezzo_min", 1)), float(parametri.get("prezzo_max", 100))

# varianti valide per gli articoli (gli articoli a varianti richiedono VarianteArt)
varianti = {}
for a in articoli:
    r = es.report("ARTVARELENCO_MCP", [filtro("CodArt", "=", a)], take=0)
    rows = r.get("result", []) if isinstance(r, dict) else (r or [])
    vv = [x["VarianteArt"] for x in rows if x.get("CodArt") == a and x.get("Validita") in ("Sì", "Si", "S", 1, True)]
    if vv:
        varianti[a] = vv
print("Varianti:", varianti)

giorni = (d_a - d_da).days
creati, errori = [], []
for i in range(num_ord):
    cli = clienti[i % len(clienti)]
    righe = []
    for _ in range(num_righe):
        art = random.choice(articoli)
        riga = {
            "TipoRiga": 1,
            "CodArt": art,
            "QtaDaImputare": random.randint(q_min, q_max),
            "DataConsegnaRich": (d_da + timedelta(days=random.randint(0, giorni))).isoformat(),
            "Prezzo": round(random.uniform(p_min, p_max), 2),
        }
        if art in varianti:
            riga["VarianteArt"] = random.choice(varianti[art])
        righe.append(riga)
    req = {"Parametri": {
        "CodTipoDoc": tipo_doc, "CodCliFor": cli, "CodCondizPagamento": cond_pag,
        "RestituisciDocumento": 1,
        # solo memorizzazione: evita l'errore di emissione e-mail senza destinatario
        "ParametriStampa": {"TipoSalvataggio": 2, "StpEmissione": 0, "EmailEmissione": 0,
                            "EspEmissione": 0, "FaxEmissione": 0},
        "Righe": righe}}
    try:
        res = es.servizio("ES_ORV/Crea", req, controlla_esito=False)
    except Exception as e:
        errori.append({"ordine": i + 1, "cliente": cli, "errore": str(getattr(e, "dettaglio", e))[:1000]})
        break
    esito = (res.get("Risposta") or {}).get("Esito")
    doc = res.get("Documento") or {}
    if esito == 2 or not res.get("IdDocumento"):
        msgs = [m.get("MSG") for m in (res.get("Risposta") or {}).get("Errori", []) if m.get("TIP") == 1]
        errori.append({"ordine": i + 1, "cliente": cli, "esito": esito, "errori": msgs})
        print(f"Ordine {i+1}: cliente {cli} ERRORE {msgs}")
        break
    creati.append({"cliente": cli, "IdDocumento": res.get("IdDocumento"),
                   "NumRegistraz": doc.get("NumRegistraz"),
                   "CondPag": doc.get("CodCondizPagamento"),
                   "righe": len(doc.get("Righe") or [])})
    print(f"Ordine {i+1}: cliente {cli} -> n. {doc.get('NumRegistraz')} (Id {res.get('IdDocumento')}), righe {len(doc.get('Righe') or [])}")

risultato = {"creati": creati, "errori": errori}
