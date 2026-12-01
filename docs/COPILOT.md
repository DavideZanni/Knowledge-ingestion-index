# Lavorare sul PC aziendale

Cosa fare sul PC, un passo alla volta, con i comandi pronti. Dopo ogni blocco: *Deve uscire*
(cosa vedi) e *Mandami* (cosa mandare a Claude). Le parti fatte si tolgono.

| Chi | Cosa fa |
|---|---|
| **Tu** | lanci i blocchi sul PC e mandi a Claude le catture dello schermo |
| **Claude** | scrive il codice qui, legge le catture, dice il passo dopo |
| **Copilot** | sempre in **Ask**: legge, descrive e confronta, **non cambia il codice** |

I blocchi si lanciano nel terminale di VS Code (PowerShell 7), nella cartella `ingestion_v2` del
progetto sul PC (0 $). Serve il permesso del responsabile per copiare questo codice qui.

---

## 0. Adesso, in ordine

Fatti (1-12): elenco dei file (346), mappa (`docs/MAPPA.md`), clone in
`C:\copie\Knowledge-ingestion-index`; dalle descrizioni `models.py` (i nomi di molti campi sono
indovinati), `notify.py`, `aws_adapters.py`, `identify.py`, `llm.py`, `source.py`, `store.py`, `verify/cross_read.py`, `verify/evidence.py`; `knowledge/` ripartita dalla versione del 17-11 di `knowledge-index` (la più vicina a quella del PC).

1. **Aggiungere la copia a VS Code** (una volta sola). Nel terminale:

   ```powershell
   code --add C:\copie\Knowledge-ingestion-index
   ```

   Se chiede se ti fidi degli autori: **Yes, I trust the authors**. Alla chiusura di VS Code:
   **Save** l'area di lavoro.
   - **Deve uscire:** nell'Explorer (`Ctrl+Shift+E`) due cartelle: il progetto aziendale e
     `KNOWLEDGE-INGESTION-INDEX`.
   - **Mandami:** la foto dell'Explorer.
2. **Controllo automatico di tutto** (ogni volta che Claude dice «salvato»). Nel terminale,
   dalla cartella `ingestion_v2`:

   ```powershell
   $env:PYTHONUTF8 = 1; [Console]::OutputEncoding = [Text.Encoding]::UTF8; $c = "C:\copie\Knowledge-ingestion-index"; git -C $c pull -q; $v = @(); if (Test-Path C:\copie\valori.txt) { $v = @("C:\copie\valori.txt") }; .\.venv\Scripts\python.exe -B "$c\tools\confronta.py" . $c @v *> C:\copie\confronto.txt; code C:\copie\confronto.txt
   ```

   Prende l'ultima copia e confronta **tutti** i file con l'originale, senza cambiare niente
   (1.4). Il risultato si apre in VS Code (`C:\copie\confronto.txt`, fuori dalle cartelle
   git).
   - **Deve uscire:** blocchi `== DIVERSO <file>` con le differenze, `== MANCANO nella copia`,
     e in fondo `CONFRONTO: uguali N, diversi N, mancanti N`.
   - **Mandami:** le catture di `confronto.txt` (blocchi `DIVERSO` e riga finale; la lista
     `MANCANO` basta una volta).
3. **Tutte le differenze di un file** (quando Claude lo chiede). Come il passo 2, con
   `--file` e il nome del file in fondo; esce `C:\copie\file.txt`:

   ```powershell
   $env:PYTHONUTF8 = 1; $c = "C:\copie\Knowledge-ingestion-index"; $v = @(); if (Test-Path C:\copie\valori.txt) { $v = @("C:\copie\valori.txt") }; .\.venv\Scripts\python.exe -B "$c\tools\confronta.py" . $c @v --file src/ingestion/models.py *> C:\copie\file.txt; code C:\copie\file.txt
   ```

   - **Deve uscire:** `== DIVERSO <file>` con tutte le differenze e i testi interi.
   - **Mandami:** le catture di tutto il file `file.txt`.
4. **Descrizioni (1.2):** nella chat delle descrizioni, su **Ask**, un messaggio per file:
   `Stesso schema in 6 punti per src/ingestion/config.py`, poi `runtime.py`, poi
   `knowledge/ingestion.py`, `knowledge/build.py`, `knowledge/entries.py` (sul PC sono
   cambiati rispetto a `knowledge-index`: hanno `_needs_review`, `read_ingestion_records`,
   `_review_tag`). Sempre un file per nome: «procedi» fa scegliere a Copilot.
   - **Mandami:** le catture, con il nome del file.
5. **Confronto con Copilot (1.3) per `notify.py`**: la funzione `build_notification` ha
   testi e `if` che dalla struttura non si capiscono. Una chat nuova, il prompt di 1.3 con
   `NOME_FILE` = `notify.py`.
   - **Deve uscire:** l'elenco delle differenze, oppure `UGUALE`.
   - **Mandami:** le catture della risposta.

---

## 1. Copiare qui ingestion e indice

Si copia in tre modi:

| Modo | Cosa | Perché |
|---|---|---|
| **A · Catture** | i prompt, le impostazioni e i file piccoli (sotto) | servono parola per parola |
| **B · Descrizione di Copilot** | tutti gli altri file di `src/ingestion/` | più veloce; Claude riscrive dal testo |
| **C · Confronto con Copilot** | ogni file riscritto in B | Copilot trova i casi saltati; si ripete finché dice «UGUALE» |

Non si copiano `tests/` (Claude scrive test nuovi), `eval/`, `metodo/`, `docs/`, il notebook e
`uv.lock` (si rifà).

### 1.1 Catture (modo A)

Le righe con valori veri (bucket, account, ARN, host, codici dei manuali, nomi di persone)
puoi lasciarle: Claude scrive `VALORE_SUL_PC` e non le ripete mai.

- `Win+Shift+S`, non il telefono; puoi incollarne tante in un messaggio.
- VS Code a tutto schermo, `Ctrl+K Z`, a capo automatico spento (`Alt+Z`), numeri di riga
  accesi; `Ctrl+-` finché leggi ancora bene (70-80 righe per cattura).
- Il nome del file visibile nella prima cattura; tra una cattura e l'altra ripeti 2-3 righe.

| File | Righe |
|---|---|
| `pyproject.toml`, `Dockerfile`, `.dockerignore` (nella cartella `ingestion_v2`) | 86 |
| in `src/ingestion/`: `README.md`, `config.py`, `source.py`, `store.py`, `runtime.py`, `notify_sns.py` | 366 |
| i `README.md` di `extractors/`, `knowledge/`, `prompts/`, `publish/`, `readers/`, `verify/` | 75 |
| tutta `src/ingestion/prompts/` e tutta `prompts/` della cartella `ingestion_v2` | 300 |

`models.py` non serve più catturarlo: è scritto dalla descrizione e si sistema col confronto.

- **Mandami:** le catture, con il nome di ogni file.

### 1.2 Descrizioni (modo B)

Copilot su **Ask**, una chat nuova. Incolla il prompt, cambiando `NOME_FILE` ogni volta:

```text
Rispondi solo leggendo il codice, senza modificare niente e senza leggere data/.
Niente valori veri (bucket, account, ARN, host, codici dei manuali, numeri di serie,
nomi di persone o dell'azienda): al loro posto scrivi <VALORE>.
Non copiare il codice: descrivilo.

Descrivi il file src/ingestion/NOME_FILE in modo che un altro programmatore lo possa
riscrivere uguale senza vederlo:
1. A cosa serve e quali file lo chiamano.
2. Cosa importa dal progetto e quali librerie esterne usa.
3. Costanti e regex: nome, significato e valore (la regex per intero se non ha valori veri).
4. Per ogni classe: i campi, con tipo e valore di default; le classi base.
5. Per ogni funzione e metodo, in ordine: la firma con i tipi; cosa fa passo per passo,
   con tutti i casi (if, cicli, errori sollevati e catturati, log con il loro testo);
   cosa restituisce.
6. File letti e scritti, chiamate a S3 o al modello: nomi delle chiavi e dei campi JSON.
Non saltare niente. Se il file è lungo, fermati a metà e scrivi «continua».
```

Ordine (a ogni gruppo Claude scrive i file e li salva qui):

| Gruppo | File (in `src/ingestion/`) | Righe |
|---|---|---|
| ✅ | `models.py` (fatto il 1-12) | 1.035 |
| 1 | `config.py`, `runtime.py` (`notify.py`, `aws_adapters.py`, `identify.py`, `source.py`, `store.py` ✅) | 290 |
| 2 | `llm.py` | 730 |
| 3 | `readers/`: `cross_check.py`, `doc.py`, `docx.py`, `pdf.py`, `visual.py`, `visual_pdf.py` | 1.850 |
| 4 | `document_markdown.py`, `documents.py` | 930 |
| 5 | `extractors/`: `adapters.py`, `manual.py`, `tm.py`, `sp.py`, `dr.py` | 1.510 |
| 6 | `extractors/`: `rdr.py`, `repair.py`, `repair_completeness.py`, `repair_reader.py`, `repair_verify.py` | 1.790 |
| ✅ | `verify/`: `cross_read.py`, `evidence.py` (fatti il 2-12) | 820 |
| 8 | `pipeline.py`, `report.py`, `batch.py`, `cli.py` | 1.560 |
| 9 | `publish/` (6 file) e `report_page.py` | 2.710 |
| 10 | `knowledge/report.py`, `knowledge/run.py` | 290 |

- **Mandami:** le catture della risposta, scrivendo il nome del file.

Per il file dopo, nella stessa chat: `Stesso schema in 6 punti per src/ingestion/NOME_FILE`.
Se Copilot si ferma a metà: `continua: dalla riga N alla fine, stesso schema in 6 punti`.

### 1.3 Confronto (modo C)

**La prima volta:** scarica questo repository fuori dal progetto e aggiungilo a VS Code.

```powershell
git clone https://github.com/DavideZanni/Knowledge-ingestion-index C:\copie\Knowledge-ingestion-index
```

(git ti chiede di entrare con il tuo GitHub). Poi in VS Code: **File → Add Folder to
Workspace…** → `C:\copie\Knowledge-ingestion-index`.

**Ogni volta che Claude dice «gruppo N salvato»:**

```powershell
git -C C:\copie\Knowledge-ingestion-index pull
```

Poi Copilot su **Ask**, una chat nuova, per ogni file del gruppo:

```text
Rispondi solo leggendo il codice, senza modificare niente e senza leggere data/.
Niente valori veri: al loro posto scrivi <VALORE>.

ORIGINALE: ingestion_v2/src/ingestion/NOME_FILE
COPIA: Knowledge-ingestion-index/src/ingestion/NOME_FILE (riscritta da un'altra persona
leggendo solo una descrizione).
Elenca solo le differenze di comportamento: casi mancanti, if diversi, errori, valori di
default, nomi di campi JSON e di chiavi, testi dei log e dei messaggi, ordine dei passi.
Per ogni differenza: la funzione, cosa fa l'ORIGINALE, cosa fa la COPIA.
Non elencare differenze di stile, commenti, nomi di variabili interne o import.
Se il comportamento è uguale scrivi solo: UGUALE.
```

- **Deve uscire:** l'elenco delle differenze, oppure `UGUALE`.
- **Mandami:** le catture della risposta. Claude corregge, tu rifai `pull` e il confronto,
  finché esce `UGUALE`.

### 1.4 Controllo automatico (`tools/confronta.py`)

È il passo 2 della sezione 0. Lo script sta in questo repository e usa solo Python: legge i due
progetti e non scrive niente, salvo `C:\copie\confronto.txt`.

- **File `.py`:** confronta la struttura (la copia è riscritta, le righe non possono
  coincidere): import, costanti, classi con basi e campi, funzioni con argomenti e default, e
  dentro ogni funzione letterali, chiamate, errori sollevati e catturati, quanti `if`, cicli,
  `try` e `return`. Un `if` saltato si vede come `if 5 contro 4`.
- **Altri file** (prompt, `pyproject.toml`, Markdown): righe uguali o no, solo i numeri.
- **Valori veri:** un letterale con 6 o più cifre diventa `<VALORE>`; i valori al posto dei quali
  la copia ha `VALORE_SUL_PC` non si mostrano. Per nascondere anche altri valori (bucket,
  codici): un file `C:\copie\valori.txt` con una parola per riga, solo sul PC; il blocco lo usa
  da solo se c'è.
