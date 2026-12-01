"""Pubblicazione di un indice come fotografia completa con puntatore.

    <radice>/current.json      {"format": 1, "version": ..., "path": "v/<versione>/", ...}
    <radice>/v/<versione>/...  i file dell'indice

Chi legge (cycle-validation-v2) apre `current.json` e legge la cartella indicata da `path`,
relativo alla cartella del puntatore. Il puntatore si sposta solo dopo che tutti i file della
nuova versione sono scritti, con una scrittura condizionata: due giri contemporanei non si
sovrascrivono. Le versioni vecchie oltre le ultime `keep` si cancellano, mai quella corrente.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Literal

from ingestion.knowledge.build import DOCUMENT_FILES, KnowledgeIndex, dump_json
from ingestion.knowledge.stores import Store

POINTER = "current.json"
Status = Literal["published", "unchanged", "drop_blocked", "pointer_conflict"]


@dataclass(frozen=True)
class PublishResult:
    status: Status
    version: str | None
    previous: str | None
    documents: int
    removed: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class _Pointer:
    version: str
    fingerprint: str
    documents: int
    tasks: int
    # Un puntatore scritto prima che ci fossero vale 0: non blocca nulla.
    tags: int
    sheets: int
    dr: int
    history: list[str]
    etag: str


def _read_pointer(store: Store, key: str) -> _Pointer | None:
    found = store.read(key)
    if found is None:
        return None
    data, etag = found
    try:
        loaded: Any = json.loads(data)
        return _Pointer(
            version=str(loaded["version"]),
            fingerprint=str(loaded.get("fingerprint", "")),
            documents=int(loaded.get("documents", 0)),
            tasks=int(loaded.get("tasks", 0)),
            tags=int(loaded.get("tags", 0)),
            sheets=int(loaded.get("sheets", 0)),
            dr=int(loaded.get("dr", 0)),
            history=[str(item) for item in loaded.get("history", [loaded["version"]])],
            etag=etag,
        )
    except (json.JSONDecodeError, UnicodeDecodeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("pointer_invalid") from exc


def _dropped_too_much(before: int, after: int, max_drop_percent: int) -> bool:
    return before > 0 and after * 100 < before * (100 - max_drop_percent)


def publish_index(
    store: Store,
    root: str,
    index: KnowledgeIndex,
    *,
    max_drop_percent: int = 10,
    keep: int = 3,
    workers: int = 8,
) -> PublishResult:
    """Pubblica `index` sotto `root` (per esempio `knowledge/civil/`).

    - `unchanged`: la versione corrente ha lo stesso contenuto, non si scrive nulla;
    - `drop_blocked`: documenti, task, targhe, schede o DR calano oltre `max_drop_percent`,
      non si scrive nulla;
    - `pointer_conflict`: un altro giro ha spostato il puntatore nel frattempo; la versione
      scritta resta orfana e non viene letta da nessuno;
    - `published`: puntatore spostato sulla nuova versione.

    I file si caricano in parallelo (`workers` alla volta: con 2000 documenti in fila ci
    vorrebbero minuti); il manifest (o il catalogo) solo dopo tutti gli altri, poi il
    puntatore. Se un caricamento fallisce, l'errore esce e il puntatore resta dov'era.
    """
    if keep < 1:
        raise ValueError("keep: almeno 1")
    root = root.rstrip("/") + "/"
    pointer_key = root + POINTER
    current = _read_pointer(store, pointer_key)
    previous = current.version if current else None

    if current and current.fingerprint == index.fingerprint:
        return PublishResult("unchanged", current.version, previous, index.documents)
    if current and any(
        _dropped_too_much(before, after, max_drop_percent)
        for before, after in (
            (current.documents, index.documents),
            (current.tasks, index.tasks),
            (current.tags, index.tags),
            (current.sheets, index.sheets),
            (current.dr, index.dr),
        )
    ):
        return PublishResult("drop_blocked", current.version, previous, index.documents)

    folder = f"v/{index.version}/"
    existing, _ = store.list_keys(root + folder)
    if existing:
        raise ValueError(f"version_exists:{index.version}")

    last = DOCUMENT_FILES[index.program]
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for _ in pool.map(
            lambda path: store.write(root + folder + path, index.files[path]),
            sorted(path for path in index.files if path != last),
        ):
            pass
    store.write(root + folder + last, index.files[last])

    history = [index.version, *(current.history if current else [])]
    pointer = dump_json(
        {
            "format": 1,
            "program": index.program,
            "version": index.version,
            "path": folder,
            "fingerprint": index.fingerprint,
            "documents": index.documents,
            "tasks": index.tasks,
            "tags": index.tags,
            "sheets": index.sheets,
            "dr": index.dr,
            "history": history[:keep],
        }
    )
    moved = (
        store.write_if_match(pointer_key, pointer, current.etag)
        if current
        else store.write_if_absent(pointer_key, pointer)
    )
    if not moved:
        return PublishResult("pointer_conflict", None, previous, index.documents)

    # Si cancellano solo versioni già puntate in passato: una cartella sconosciuta può essere
    # un giro in corso che non ha ancora spostato il puntatore.
    removed: list[str] = []
    for old in history[keep:]:
        if old == index.version:
            continue
        keys, complete = store.list_keys(f"{root}v/{old}/")
        if not complete:
            continue
        for key in keys:
            store.delete(key)
        removed.append(old)
    return PublishResult("published", index.version, previous, index.documents, tuple(removed))
