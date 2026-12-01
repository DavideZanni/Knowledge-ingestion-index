"""Chiave e serializzazione dei record di estrazione; archivio locale che non sovrascrive.

Lo usano `batch.py`, `pipeline.py` e `publish/snapshot.py`. Niente rete e niente log.
"""

import json
import os
import tempfile
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from ingestion.models import (
    DocType,
    ExtractionRecord,
    Program,
    StoreConflictError,
    StoreRecordInvalidError,
)


def record_key(program: Program, doc_type: DocType, sha256: str, fingerprint: str) -> str:
    """Chiave del record: segmento fisso, programma, tipo, poi `<hash>__<impronta>.json`."""
    # Il segmento iniziale è da confermare col confronto.
    return f"extractions/{program}/{doc_type}/{sha256}__{fingerprint}.json"


def serialize_record(record: ExtractionRecord) -> bytes:
    """JSON compatto, chiavi in ordine, caratteri Unicode tenuti, a capo finale."""
    text = json.dumps(
        record.model_dump(mode="json"),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return (text + "\n").encode("utf-8")


class ExtractionStore(Protocol):
    def get(self, key: str) -> ExtractionRecord | None:
        """Il record, oppure `None` se non c'è."""
        ...

    def put(self, key: str, record: ExtractionRecord) -> bool:
        """`True` se scritto, `False` se c'era già uguale."""
        ...


class LocalExtractionStore:
    """Archivio su disco: un record esistente non si sovrascrive mai."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def get(self, key: str) -> ExtractionRecord | None:
        path = self.root / key
        if not path.is_file():
            return None
        data = path.read_bytes()
        try:
            return ExtractionRecord.model_validate_json(data)
        except ValidationError as exc:
            raise StoreRecordInvalidError(key) from exc

    def put(self, key: str, record: ExtractionRecord) -> bool:
        final = self.root / key
        data = serialize_record(record)
        if final.exists():
            return self._same_or_conflict(final, key, data)
        final.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=final.parent)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            # Il link fallisce se il nome finale c'è già: il nome compare solo a scrittura finita.
            try:
                os.link(temporary, final)
            except FileExistsError:
                return self._same_or_conflict(final, key, data)
            return True
        finally:
            os.unlink(temporary)

    @staticmethod
    def _same_or_conflict(final: Path, key: str, data: bytes) -> bool:
        """`False` se il file salvato è identico; altrimenti `StoreConflictError`."""
        if final.read_bytes() == data:
            return False
        raise StoreConflictError(key)
