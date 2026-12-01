"""Adattatori S3: leggere i documenti dalla sorgente e leggere/scrivere oggetti nell'archivio.

Il client AWS arriva dal costruttore (lo crea `runtime.py`): qui non si importa boto3. Gli
errori trasformati tengono solo la chiave o il nome del tipo d'errore, mai il messaggio originale.
"""

from collections.abc import Iterator
from typing import Any

from ingestion.publish.snapshot import Listing, SnapshotWriteError, StoredObject
from ingestion.source import (
    ListingInterrupted,
    ObjectInfo,
    ObjectRead,
    SourceBucket,
    SourceNotFound,
    SourceTemporaryError,
)

# Codici AWS di oggetto o versione assente (da confermare col confronto).
_NOT_FOUND = frozenset({"NoSuchKey", "NoSuchVersion", "404"})
_ACCESS_DENIED = frozenset({"AccessDenied", "403"})
_CONDITION_FAILED = frozenset({"PreconditionFailed", "ConditionalRequestConflict"})


def _etag(value: object) -> str | None:
    """ETag senza virgolette; `None` se non è una stringa o è vuoto."""
    if not isinstance(value, str) or not value:
        return None
    return value.strip('"')


def _read_body(response: dict[str, Any]) -> bytes:
    """Legge `Body` e lo chiude sempre. Se manca o la lettura fallisce, l'errore si propaga."""
    body = response["Body"]
    try:
        data: bytes = body.read()
        return data
    finally:
        body.close()


def _required_etag(value: object, key: str) -> str:
    etag = _etag(value)
    if etag is None:
        raise SnapshotWriteError(key)
    return etag


def _error_code(exc: Exception) -> str | None:
    """`response["Error"]["Code"]` dell'errore AWS, se c'è."""
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return None
    error = response.get("Error")
    if not isinstance(error, dict):
        return None
    code = error.get("Code")
    return code if isinstance(code, str) else None


class S3SourceBucket(SourceBucket):
    """La sorgente dei documenti su S3 (solo lettura)."""

    def __init__(self, client: Any, bucket: str) -> None:
        self.client = client
        self.bucket = bucket

    def list(self, prefix: str) -> Iterator[ObjectInfo]:
        try:
            paginator = self.client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
                for item in page.get("Contents", []):
                    yield ObjectInfo(
                        key=item["Key"], etag=_etag(item.get("ETag")), size=item["Size"]
                    )
        except Exception as exc:
            raise ListingInterrupted(type(exc).__name__) from exc

    def read(self, key: str, *, version_id: str | None = None) -> ObjectRead:
        request: dict[str, str] = {"Bucket": self.bucket, "Key": key}
        if version_id:
            request["VersionId"] = version_id
        try:
            response = self.client.get_object(**request)
            data = _read_body(response)
        except Exception as exc:
            if _error_code(exc) in _NOT_FOUND:
                raise SourceNotFound(type(exc).__name__) from exc
            raise SourceTemporaryError(type(exc).__name__) from exc
        return ObjectRead(
            data=data,
            version_id=response.get("VersionId"),
            etag=_etag(response.get("ETag")),
        )


class S3ObjectStore:
    """L'archivio su S3: ogni chiave ha davanti il prefisso configurato."""

    def __init__(self, client: Any, bucket: str, prefix: str = "") -> None:
        self.client = client
        self.bucket = bucket
        self.prefix = prefix

    def get(self, key: str) -> StoredObject | None:
        """L'oggetto e il suo ETag, oppure `None` se non c'è."""
        full_key = self._key(key)
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=full_key)
            data = _read_body(response)
        except Exception as exc:
            code = _error_code(exc)
            if code in _NOT_FOUND:
                return None
            # Con un diniego S3 non dice se l'oggetto manca: si controlla solo quella chiave.
            if code in _ACCESS_DENIED and not self._exists(full_key):
                return None
            raise SnapshotWriteError(full_key) from exc
        return StoredObject(data=data, etag=_required_etag(response.get("ETag"), full_key))

    def _exists(self, full_key: str) -> bool:
        """C'è un oggetto con questa chiave esatta? Se il controllo fallisce: `True` (così
        `get` tiene l'errore invece di trattarlo come assenza)."""
        try:
            response = self.client.list_objects_v2(
                Bucket=self.bucket, Prefix=full_key, MaxKeys=1
            )
        except Exception:
            return True
        return any(item.get("Key") == full_key for item in response.get("Contents", []))

    def put_if_absent(self, key: str, data: bytes) -> str | None:
        """Scrive solo se la chiave non esiste; ETag, oppure `None` se esisteva già."""
        return self._put(key, data, IfNoneMatch="*")

    def put_if_match(self, key: str, data: bytes, etag: str) -> str | None:
        """Scrive solo se l'ETag attuale è `etag`; nuovo ETag, oppure `None`."""
        return self._put(key, data, IfMatch=etag)

    def put(self, key: str, data: bytes) -> str:
        etag = self._put(key, data)
        if etag is None:
            raise SnapshotWriteError(self._key(key))
        return etag

    def _put(self, key: str, data: bytes, **conditions: str) -> str | None:
        full_key = self._key(key)
        try:
            response = self.client.put_object(
                Bucket=self.bucket, Key=full_key, Body=data, **conditions
            )
        except Exception as exc:
            if _error_code(exc) in _CONDITION_FAILED:
                return None
            raise SnapshotWriteError(full_key) from exc
        return _required_etag(response.get("ETag"), full_key)

    def list(self, prefix: str) -> Listing:
        """Chiavi sotto `prefix`, relative al prefisso dell'archivio."""
        full_prefix = self._key(prefix)
        keys: list[str] = []
        try:
            paginator = self.client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=full_prefix):
                for item in page.get("Contents", []):
                    keys.append(item["Key"][len(self.prefix) :])
        except Exception as exc:
            raise SnapshotWriteError(full_prefix) from exc
        return Listing(keys=keys, complete=True)

    def delete(self, key: str) -> None:
        full_key = self._key(key)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=full_key)
        except Exception as exc:
            raise SnapshotWriteError(full_key) from exc

    def _key(self, key: str) -> str:
        return f"{self.prefix}{key}"
