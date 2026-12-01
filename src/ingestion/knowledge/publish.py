"""Pubblicazione di un indice come fotografia completa con puntatore.

    <radice>/current.json      {"format": 1, "version": ..., "path": "v/<versione>/", ...}
    <radice>/v/<versione>/...  i file dell'indice

Chi legge (cycle-validation-v2) apre `current.json` e legge la cartella indicata da `path`,
relativo alla cartella del puntatore. Il puntatore si sposta solo dopo che tutti i file della
nuova versione sono scritti, con una scrittura condizionata: due giri contemporanei non si
sovrascrivono. Le versioni vecchie oltre le ultime `keep` si cancellano, mai quella corrente.

Prima di caricare i file, la versione si prenota con una scrittura condizionata
(`<radice>/reserved/<versione>.json`): due giri con la stessa versione non possono scrivere
insieme nella stessa cartella.

Un giro interrotto (caricamento fallito, puntatore spostato da altri) lascia la prenotazione e
una cartella mai puntata: una versione **orfana**. Il giro successivo usa un'altra versione,
quindi non è bloccato; le orfane si elencano e si tolgono con `find_orphans` e
`remove_orphan` (comando `knowledge-index orfane`), che non toccano mai una versione nel
puntatore né una prenotata da meno di `min_age_minutes` (potrebbe essere un giro in corso).
"""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from ingestion.knowledge.build import DOCUMENT_FILES, KnowledgeIndex, dump_json
from ingestion.knowledge.stores import Store

POINTER = "current.json"
RESERVED = "reserved/"
# Stato scritto nella prenotazione: solo una pubblicazione ferma si può togliere.
PUBLISHING, INTERRUPTED, CONFLICT, PUBLISHED = "publishing", "interrupted", "conflict", "published"
STOPPED = frozenset({INTERRUPTED, CONFLICT, PUBLISHED})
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
    published_documents: int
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
            published_documents=int(loaded.get("published_documents", 0)),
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
    - `drop_blocked`: documenti, documenti pubblicati, task, targhe, schede o DR calano oltre
      `max_drop_percent`, non si scrive nulla;
    - `ValueError("version_exists:...")`: la versione è già prenotata o scritta da un altro giro;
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
            (current.published_documents, index.published_documents),
            (current.tags, index.tags),
            (current.sheets, index.sheets),
            (current.dr, index.dr),
        )
    ):
        return PublishResult("drop_blocked", current.version, previous, index.documents)

    folder = f"v/{index.version}/"
    reservation_key = f"{root}{RESERVED}{index.version}.json"
    reservation = {
        "version": index.version,
        "fingerprint": index.fingerprint,
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
    }

    def mark(state: str) -> None:
        store.write(reservation_key, dump_json({**reservation, "state": state}))

    if not store.write_if_absent(reservation_key, dump_json({**reservation, "state": PUBLISHING})):
        raise ValueError(f"version_exists:{index.version}")
    # Cartella scritta da un giro precedente alla prenotazione.
    existing, _ = store.list_keys(root + folder)
    if existing:
        raise ValueError(f"version_exists:{index.version}")

    try:
        moved, history = _upload_and_point(store, root, folder, index, current, keep, workers)
    except BaseException:
        # Il giro si ferma qui: la versione si può togliere con `remove_orphan`.
        mark(INTERRUPTED)
        raise
    if not moved:
        mark(CONFLICT)
        return PublishResult("pointer_conflict", None, previous, index.documents)
    mark(PUBLISHED)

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
        store.delete(f"{root}{RESERVED}{old}.json")
        removed.append(old)
    return PublishResult("published", index.version, previous, index.documents, tuple(removed))


def _upload_and_point(
    store: Store,
    root: str,
    folder: str,
    index: KnowledgeIndex,
    current: _Pointer | None,
    keep: int,
    workers: int,
) -> tuple[bool, list[str]]:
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
            "published_documents": index.published_documents,
            "partial_documents": index.partial_documents,
            "tags": index.tags,
            "sheets": index.sheets,
            "dr": index.dr,
            "history": history[:keep],
        }
    )
    pointer_key = root + POINTER
    moved = (
        store.write_if_match(pointer_key, pointer, current.etag)
        if current
        else store.write_if_absent(pointer_key, pointer)
    )
    return moved, history


# ---------------------------------------------------------------- versioni orfane


@dataclass(frozen=True)
class Orphan:
    """Versione prenotata o scritta, ma mai puntata (o non più nello storico)."""

    version: str
    reserved: bool
    created: str | None  # dalla prenotazione
    state: str | None  # None = sconosciuto (cartella senza prenotazione o prenotazione vecchia)
    files: int

    @property
    def stopped(self) -> bool:
        """La pubblicazione ha scritto di essersi fermata: nessun giro la sta caricando."""
        return self.state in STOPPED


def _in_use(store: Store, root: str) -> set[str]:
    current = _read_pointer(store, root + POINTER)
    return set(current.history) | {current.version} if current else set()


def _listed(store: Store, prefix: str) -> list[str]:
    keys, complete = store.list_keys(prefix)
    if not complete:
        raise ValueError("listing_incomplete")
    return keys


def _reservation(store: Store, root: str, version: str) -> tuple[bool, str | None, str | None]:
    found = store.read(f"{root}{RESERVED}{version}.json")
    if found is None:
        return False, None, None
    try:
        loaded = json.loads(found[0])
    except (json.JSONDecodeError, UnicodeDecodeError):
        return True, None, None
    if not isinstance(loaded, dict):
        return True, None, None
    created, state = loaded.get("created"), loaded.get("state")
    return (
        True,
        created if isinstance(created, str) else None,
        state if isinstance(state, str) else None,
    )


def find_orphans(store: Store, root: str) -> list[Orphan]:
    root = root.rstrip("/") + "/"
    in_use = _in_use(store, root)
    reserved = {
        key[len(root + RESERVED) :].removesuffix(".json")
        for key in _listed(store, root + RESERVED)
        if key.endswith(".json")
    }
    folders: dict[str, int] = {}
    for key in _listed(store, root + "v/"):
        name = key[len(root + "v/") :].split("/", 1)[0]
        folders[name] = folders.get(name, 0) + 1
    out: list[Orphan] = []
    for version in sorted((reserved | set(folders)) - in_use):
        has_reservation, created, state = _reservation(store, root, version)
        out.append(Orphan(version, has_reservation, created, state, folders.get(version, 0)))
    return out


def remove_orphan(
    store: Store,
    root: str,
    version: str,
    *,
    confirm_stopped: bool = False,
    min_age_minutes: int = 60,
    now: datetime | None = None,
) -> int:
    """Toglie i file di una versione orfana e poi la sua prenotazione; restituisce quanti
    file ha tolto.

    Si toglie solo una pubblicazione **ferma**: la prenotazione dice `interrupted`,
    `conflict` o `published` (scritto dal giro stesso quando si ferma). Se lo stato è
    `publishing` o sconosciuto, il giro potrebbe essere ancora in corso (o il processo è
    morto senza scriverlo): serve `confirm_stopped=True`, cioè una persona che ha verificato
    che nessuna pubblicazione è attiva, e comunque almeno `min_age_minutes` dalla
    prenotazione. Mai una versione nel puntatore o nel suo storico (controllato prima e
    dopo la cancellazione dei file)."""
    root = root.rstrip("/") + "/"
    if version in _in_use(store, root):
        raise ValueError(f"version_in_use:{version}")
    orphan = next((item for item in find_orphans(store, root) if item.version == version), None)
    if orphan is None:
        raise ValueError(f"version_not_found:{version}")
    if not orphan.stopped:
        if not confirm_stopped:
            raise ValueError(f"version_may_be_publishing:{version}")
        try:
            created = datetime.fromisoformat(orphan.created) if orphan.created else None
        except ValueError:
            created = None
        if created and (now or datetime.now(UTC)) - created < timedelta(minutes=min_age_minutes):
            raise ValueError(f"version_too_recent:{version}")
    keys = _listed(store, f"{root}v/{version}/")
    for key in keys:
        store.delete(key)
    if version in _in_use(store, root):
        # Il puntatore è arrivato qui mentre si cancellava: non si tocca la prenotazione e
        # si segnala, perché la versione in uso è ora incompleta.
        raise ValueError(f"version_became_current:{version}")
    # La prenotazione per ultima: se si interrompe a metà, la versione resta orfana e si
    # può ripetere.
    store.delete(f"{root}{RESERVED}{version}.json")
    return len(keys)
