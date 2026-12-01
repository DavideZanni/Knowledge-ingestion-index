# Lavorare sul PC aziendale

Cosa fare sul PC, un passo alla volta, con i comandi pronti. Dopo ogni blocco: *Deve uscire*
(cosa vedi) e *Mandami* (cosa mandare a Claude). Le parti fatte si tolgono.

| Chi | Cosa fa |
|---|---|
| **Tu** | lanci i blocchi sul PC e mandi a Claude le catture dello schermo |
| **Claude** | scrive il codice qui, legge le catture, dice il passo dopo |
| **Copilot** | sempre in **Ask**: legge e descrive, **non cambia il codice** |

I blocchi si lanciano nel terminale di VS Code (PowerShell 7), nella cartella `ingestion_v2` del
progetto sul PC (0 $). Serve il permesso del responsabile per copiare questo codice qui.

---

## 1. Copiare qui ingestion e indice

Elenco dei file: fatto (1-12, 346 file).

**Cosa si copia, e cosa no.**

| Parte | Righe circa | Come |
|---|---|---|
| `src/ingestion/` (la pipeline) | 13.800 | catture, a lotti (sotto) |
| `src/ingestion/knowledge/` (l'indice) | 2.400 | già qui dal tuo `knowledge-index`: catture solo delle righe diverse |
| `prompts/`, `pyproject.toml`, `Dockerfile`, `.dockerignore`, `README.md` | 500 | catture, nei lotti |
| `tests/` | molte | **no**: Claude scrive test nuovi sul codice copiato; più avanti, se serve, le catture di `tests/fakes/` |
| `eval/`, `metodo/`, `docs/`, notebook | molte | **no**: esperimenti, decisioni e permessi AWS con valori veri; non servono alla pipeline |
| `uv.lock` | | **no**: Claude lo rifà da `pyproject.toml` |

Con 70-80 righe a cattura sono circa 200 catture. Si fanno a lotti: mandi un lotto, Claude lo
scrive e lo salva, tu passi al lotto dopo senza aspettare.

**Come fare le catture (veloce).**

- `Win+Shift+S`, non il telefono; puoi incollarne tante in un messaggio.
- VS Code a tutto schermo, `Ctrl+K Z` (modalità zen), minimappa spenta, a capo automatico spento
  (`Alt+Z`), numeri di riga accesi.
- `Ctrl+-` finché leggi ancora bene: 70-80 righe per cattura.
- Il nome del file visibile nella prima cattura di ogni file; tra una cattura e l'altra ripeti
  2-3 righe.
- Le righe con valori veri (bucket, account, ARN, host, codici dei manuali, nomi di persone)
  puoi lasciarle: Claude scrive `VALORE_SUL_PC` e non le ripete mai.

**I lotti, in ordine.**

| Lotto | File (tutti in `src/ingestion/`, se non detto) | Righe |
|---|---|---|
| 1 · Base | `pyproject.toml` e `Dockerfile` e `.dockerignore` (nella cartella `ingestion_v2`), `README.md`, `config.py`, `source.py`, `store.py`, `runtime.py`, `identify.py` | 540 |
| 2 · Modelli | `models.py` | 1.035 |
| 3 · AWS, modello, prompt | `aws_adapters.py`, `llm.py`, `notify.py`, `notify_sns.py`, tutta `prompts/` (dentro `src/ingestion/`) e tutta `prompts/` della cartella `ingestion_v2` (dr, rdr, repair) | 1.360 |
| 4 · Lettori | tutta `readers/` | 1.870 |
| 5 · Documenti | `documents.py`, `document_markdown.py` | 930 |
| 6 · Estrattori (1) | `extractors/README.md`, `adapters.py`, `manual.py`, `tm.py`, `sp.py`, `dr.py` | 1.520 |
| 7 · Estrattori (2) | `extractors/rdr.py`, `repair.py`, `repair_completeness.py`, `repair_reader.py`, `repair_verify.py` | 1.790 |
| 8 · Verifica | tutta `verify/` | 820 |
| 9 · Pubblicazione | tutta `publish/` | 2.270 |
| 10 · Giro completo | `pipeline.py`, `batch.py`, `cli.py`, `report.py`, `report_page.py` | 2.020 |
| 11 · Indice | dopo il confronto: solo le righe `DIVERSO` di `knowledge/`, più `knowledge/README.md`, `report.py`, `run.py` | |
| 12 · README | `README.md` della cartella `ingestion_v2` | 116 |

- **Mandami:** le catture di un lotto, scrivendo «lotto N» e il nome di ogni file.

**Confronto riga per riga** (dopo il lotto 10, e alla fine). Scarica questo repository in una
cartella fuori dal progetto: la prima volta
`git clone https://github.com/DavideZanni/Knowledge-ingestion-index C:\copie\Knowledge-ingestion-index`
(git ti chiede di entrare con il tuo GitHub), le volte dopo
`git -C C:\copie\Knowledge-ingestion-index pull`. Poi, dalla cartella `ingestion_v2`:

```powershell
$copia = "C:\copie\Knowledge-ingestion-index"; git ls-files src prompts tests/knowledge/esempio pyproject.toml Dockerfile .dockerignore README.md | ForEach-Object { $p = Join-Path $copia $_; if (-not (Test-Path -LiteralPath $p)) { "MANCA  $_"; return }; $x = @(Get-Content -LiteralPath $_); $y = @(Get-Content -LiteralPath $p); $d = @(0..([Math]::Max($x.Count, $y.Count) - 1) | Where-Object { $x[$_] -cne $y[$_] } | ForEach-Object { $_ + 1 }); if ($d.Count) { "DIVERSO $_ : $($d.Count) righe, prime: " + ($d[0..9] -join ',') } }; "confronto finito"
```

- **Deve uscire:** righe `MANCA` e `DIVERSO` (solo percorsi e numeri di riga, mai il testo),
  poi `confronto finito`. Alla fine: solo `confronto finito`, oppure `DIVERSO` solo dove c'è
  `VALORE_SUL_PC`.
- **Mandami:** la foto delle righe `MANCA` e `DIVERSO`. Claude dice quali righe fotografare.
