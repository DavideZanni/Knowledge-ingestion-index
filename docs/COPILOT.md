# Lavorare sul PC aziendale

Cosa fare sul PC, un passo alla volta, con i comandi pronti. Dopo ogni blocco: *Deve uscire*
(cosa vedi) e *Mandami* (cosa mandare a Claude). Le parti fatte si tolgono.

| Chi | Cosa fa |
|---|---|
| **Tu** | lanci i blocchi sul PC e mandi a Claude le catture dello schermo |
| **Claude** | scrive il codice qui, legge le catture, dice il passo dopo |
| **Copilot** | sempre in **Ask**: legge e descrive, **non cambia il codice** |

---

## 1. Copiare qui ingestion e indice

Claude ricopia il progetto knowledge-index del PC in questo repository privato, il più fedele e veloce possibile:

- **indice:** Claude parte dal tuo `knowledge-index` personale; fotografi solo le differenze;
- **ingestion:** dalle tue catture dello schermo, file per file;
- **file molto lunghi** (decide Claude dopo l'elenco): bastano la mappa di Copilot e le catture
  delle parti importanti, e Claude li riscrive con lo stesso comportamento.

Serve il permesso del responsabile per copiare questo codice qui. I blocchi si lanciano nel
terminale di VS Code (PowerShell 7), nella cartella del progetto knowledge-index sul PC (0 $).

**Passo 1 · Elenco dei file.**

```powershell
$f = @(git ls-files | Where-Object { $_ -notmatch '^(data|runs)/' }); $f | ForEach-Object { "{0,6}  {1}" -f @(Get-Content -LiteralPath $_ -ErrorAction SilentlyContinue).Count, $_ }; "file: $($f.Count)"
```

- **Deve uscire:** una riga per file (righe e percorso), poi `file: N`.
- **Mandami:** la foto dell'elenco (se è lungo, più foto).

**Passo 2 · La mappa del progetto (Copilot su Ask).** Apri il progetto, Copilot su **Ask**,
incolla:

```text
Rispondi solo leggendo il codice, senza modificare niente e senza leggere data/.
Non scrivere valori veri: niente nomi di bucket, account, host, chiavi, codici di manuali,
numeri di serie, nomi di persone o dell'azienda. Al loro posto scrivi <VALORE>.
Non copiare codice: descrivi.

Fammi la mappa di questo progetto (ingestion e indice):
1. Il flusso dall'inizio alla fine: da dove partono i documenti, i passi in ordine, dove
   finisce il risultato. Un passo per riga, con il file e la funzione che lo fa.
2. Per ogni file .py: a cosa serve (una riga), le classi e le funzioni pubbliche con i loro
   parametri e cosa restituiscono.
3. I punti di ingresso: comandi, script, main, e con quali opzioni.
4. Le impostazioni: quali file e variabili d'ambiente legge, con i nomi (senza valori).
5. I servizi esterni: S3, modelli, altro; quale file li chiama e con quali operazioni.
6. I file che scrive: nome, formato e i campi principali (nomi dei campi, senza valori).
7. Le dipendenze di pyproject.toml e come si lanciano i test.
```

- **Deve uscire:** la mappa in sette parti.
- **Mandami:** le catture della risposta. Claude prepara il repository privato con le stesse
  cartelle, ci mette l'indice preso da `knowledge-index` e ti dice l'ordine delle catture.

**Passo 3 · Confronto riga per riga.** Scarica il repository privato in una cartella fuori dal
progetto: la prima volta `git clone https://github.com/DavideZanni/Knowledge-ingestion-index C:\copie\Knowledge-ingestion-index`
(git ti chiede di entrare con il tuo GitHub), le volte dopo `git -C C:\copie\Knowledge-ingestion-index pull`.
Poi, dalla cartella del progetto:

```powershell
$copia = "C:\copie\Knowledge-ingestion-index"; git ls-files | Where-Object { $_ -notmatch '^(data|runs)/' } | ForEach-Object { $p = Join-Path $copia $_; if (-not (Test-Path -LiteralPath $p)) { "MANCA  $_"; return }; $x = @(Get-Content -LiteralPath $_); $y = @(Get-Content -LiteralPath $p); $d = @(0..([Math]::Max($x.Count, $y.Count) - 1) | Where-Object { $x[$_] -cne $y[$_] } | ForEach-Object { $_ + 1 }); if ($d.Count) { "DIVERSO $_ : $($d.Count) righe, prime: " + ($d[0..9] -join ',') } }; "confronto finito"
```

- **Deve uscire:** righe `MANCA` e `DIVERSO` (solo percorsi e numeri di riga, mai il testo),
  poi `confronto finito`.
- **Mandami:** la foto delle righe `MANCA` e `DIVERSO`.

**Passo 4 · Le catture**, solo dei file `MANCA` e delle righe `DIVERSO`, nell'ordine che dice
Claude. Poi di nuovo il passo 3, finché resta solo `confronto finito` (oppure `DIVERSO` solo
dove c'è `VALORE_SUL_PC`).

Per andare veloce:

- cattura dello schermo (`Win+Shift+S`), non foto col telefono; puoi incollarne tante in un
  messaggio;
- VS Code a tutto schermo, `Ctrl+K Z` (modalità zen), minimappa spenta, a capo automatico
  spento (`Alt+Z`), numeri di riga accesi;
- `Ctrl+-` finché leggi ancora bene: 60-80 righe per cattura vanno bene;
- il percorso del file visibile nella prima cattura; tra una cattura e l'altra ripeti 2-3
  righe;
- le righe con valori veri puoi lasciarle: Claude scrive `VALORE_SUL_PC` e non le ripete mai.
