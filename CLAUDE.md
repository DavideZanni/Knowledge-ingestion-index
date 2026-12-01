# Istruzioni per Claude

Questo repository è **privato**. Qui arriva, copiato dal PC aziendale, il codice di ingestion e
indice (progetto knowledge-index), per pulirlo e migliorarlo come la Cycle Validation v2 (repository
`cycle-validation-v2`: le regole e i fatti del PC sono nel suo `CLAUDE.md` e in `docs/MEMORIA.md`).

- Claude non ha accesso al PC aziendale: l'utente lancia i blocchi di `docs/COPILOT.md` e manda le
  catture dello schermo. Copilot sta su **Ask** e non modifica il codice; non legge `data/`.
- La copia è fedele riga per riga. I valori veri (bucket, account, host, chiavi, codici di manuali,
  numeri di serie, nomi di persone e dell'azienda) non si scrivono mai: al loro posto
  `VALORE_SUL_PC`. Anche se il repository è privato.
- Sul PC il progetto è la cartella `ingestion_v2` dentro il repository aziendale (346 file il
  1-12). Qui si copiano `src/ingestion/`, `prompts/`, `pyproject.toml`, `Dockerfile`,
  `.dockerignore`, `README.md`, con gli stessi percorsi; non `tests/` (Claude scrive test nuovi),
  `eval/`, `metodo/`, `docs/`, il notebook, `uv.lock` (si rifà). Come (deciso dall'utente il
  1-12): catture per i contratti (`models.py`, prompt, file piccoli), descrizioni di Copilot per
  il resto; Claude riscrive, poi Copilot confronta originale e copia finché dice «UGUALE»
  (`docs/COPILOT.md`). La mappa del progetto è in `docs/MAPPA.md`.
- `src/ingestion/knowledge/` parte dal repository personale `knowledge-index` (import
  `knowledge_index.` → `ingestion.knowledge.`); sul PC è diverso, si sistema con il confronto.
  L'utente cancella `knowledge-index` quando la copia è completa.
- Mai chiedere né guardare documenti, output dell'ingestion, `report.md`, transcript. Nelle
  catture possono comparire valori veri: non si ripetono.
- Si scrive in italiano, in modo molto semplice. Le cose da fare per l'utente si scrivono in
  ordine, con il paragrafo di `docs/COPILOT.md`, *Deve uscire* e *Mandami*.
- Si lavora su `main`.
