"""Dove si pubblica: una porta minima e tre implementazioni (memoria, cartella, S3).

La pipeline di ingestion può usare il proprio store scrivendo un adattatore con questi sei
metodi. Le scritture condizionate servono solo al puntatore `current.json`.
"""

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Any, Protocol


class Store(Protocol):
    def read(self, key: str) -> tuple[bytes, str] | None:
        """Byte ed ETag, oppure None se l'oggetto non esiste."""
        ...

    def write(self, key: str, data: bytes) -> None: ...

    def write_if_match(self, key: str, data: bytes, etag: str) -> bool:
        """Scrive solo se l'oggetto ha ancora quell'ETag. False = qualcuno l'ha cambiato."""
        ...

    def write_if_absent(self, key: str, data: bytes) -> bool:
        """Scrive solo se l'oggetto non esiste. False = esiste già."""
        ...

    def list_keys(self, prefix: str) -> tuple[list[str], bool]:
        """Chiavi sotto il prefisso e se l'elenco è completo."""
        ...

    def delete(self, key: str) -> None: ...


def _etag(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class MemoryStore:
    """Per i test: registra l'ordine delle scritture e sa simulare un puntatore spostato."""

    def __init__(self) -> None:
        self._objects: dict[str, bytes] = {}
        self.writes: list[str] = []
        self.move_pointer_before_next_conditional_write = False

    def all_keys(self) -> list[str]:
        return sorted(self._objects)

    def read(self, key: str) -> tuple[bytes, str] | None:
        data = self._objects.get(key)
        return None if data is None else (data, _etag(data))

    def write(self, key: str, data: bytes) -> None:
        self._objects[key] = data
        self.writes.append(key)

    def _someone_else(self, key: str) -> bool:
        # Solo il puntatore: la prenotazione della versione non conta.
        if self.move_pointer_before_next_conditional_write and key.endswith("current.json"):
            self.move_pointer_before_next_conditional_write = False
            self._objects[key] = b'{"scritto": "da un altro giro"}'
            return True
        return False

    def write_if_match(self, key: str, data: bytes, etag: str) -> bool:
        self._someone_else(key)
        current = self.read(key)
        if current is None or current[1] != etag:
            return False
        self.write(key, data)
        return True

    def write_if_absent(self, key: str, data: bytes) -> bool:
        self._someone_else(key)
        if key in self._objects:
            return False
        self.write(key, data)
        return True

    def list_keys(self, prefix: str) -> tuple[list[str], bool]:
        return [key for key in self.all_keys() if key.startswith(prefix)], True

    def delete(self, key: str) -> None:
        self._objects.pop(key, None)


class LocalDirStore:
    """Una cartella con la stessa forma del bucket: per provare in locale e per gli esperimenti
    di v2 (la cartella si legge con `LocalDirObjectStore`). `write_if_absent` è atomica anche
    tra processi (collegamento del file, che fallisce se esiste già); `write_if_match` no:
    va bene per un solo scrittore del puntatore."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    def _path(self, key: str) -> Path:
        # Controllo sul solo testo della chiave: `resolve()` su Windows sbaglia se un altro
        # thread sta creando la stessa cartella (i caricamenti vanno in parallelo).
        parts = key.split("/")
        if (
            not key
            or "\\" in key
            or ":" in key
            or any(part in {"", ".", ".."} for part in parts[:-1])
            or parts[-1] in {"", ".", ".."}
        ):
            raise ValueError(f"La chiave '{key}' esce dalla cartella dello store.")
        return self._root.joinpath(*parts)

    def read(self, key: str) -> tuple[bytes, str] | None:
        path = self._path(key)
        if not path.is_file():
            return None
        data = path.read_bytes()
        return data, _etag(data)

    def write(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(handle, "wb") as out:
                out.write(data)
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def write_if_match(self, key: str, data: bytes, etag: str) -> bool:
        current = self.read(key)
        if current is None or current[1] != etag:
            return False
        self.write(key, data)
        return True

    def write_if_absent(self, key: str, data: bytes) -> bool:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(handle, "wb") as out:
                out.write(data)
            # Il collegamento crea il file intero in un colpo e fallisce se esiste già.
            os.link(temporary, path)
            return True
        except FileExistsError:
            return False
        finally:
            Path(temporary).unlink(missing_ok=True)

    def list_keys(self, prefix: str) -> tuple[list[str], bool]:
        keys = [
            path.relative_to(self._root).as_posix()
            for path in self._root.rglob("*")
            if path.is_file() and not path.name.startswith(".tmp-")
        ]
        return sorted(key for key in keys if key.startswith(prefix)), True

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


_PRECONDITION = {"PreconditionFailed", "ConditionalRequestConflict"}


def _error_code(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code", ""))
    return ""


class S3Store:
    """Client boto3 già costruito (`boto3.client("s3")`): questo modulo non importa boto3 e
    non tocca credenziali. `base` precede ogni chiave (per esempio `Manufacturing AI/cv3/`).
    Le scritture condizionate usano `IfMatch` e `IfNoneMatch` di S3."""

    def __init__(self, client: Any, bucket: str, base: str = "") -> None:
        self._client = client
        self._bucket = bucket
        self._base = base

    def read(self, key: str) -> tuple[bytes, str] | None:
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=self._base + key)
        except self._client.exceptions.NoSuchKey:
            return None
        except Exception as exc:
            if _error_code(exc) in {"NoSuchKey", "404"}:
                return None
            raise
        return response["Body"].read(), str(response["ETag"])

    def write(self, key: str, data: bytes) -> None:
        self._client.put_object(Bucket=self._bucket, Key=self._base + key, Body=data)

    def _conditional(self, key: str, data: bytes, **condition: str) -> bool:
        try:
            self._client.put_object(
                Bucket=self._bucket, Key=self._base + key, Body=data, **condition
            )
        except Exception as exc:
            if _error_code(exc) in _PRECONDITION:
                return False
            raise
        return True

    def write_if_match(self, key: str, data: bytes, etag: str) -> bool:
        return self._conditional(key, data, IfMatch=etag)

    def write_if_absent(self, key: str, data: bytes) -> bool:
        return self._conditional(key, data, IfNoneMatch="*")

    def list_keys(self, prefix: str) -> tuple[list[str], bool]:
        paginator = self._client.get_paginator("list_objects_v2")
        keys: list[str] = []
        for page in paginator.paginate(Bucket=self._bucket, Prefix=self._base + prefix):
            keys += [item["Key"][len(self._base) :] for item in page.get("Contents", [])]
        return keys, True

    def delete(self, key: str) -> None:
        self._client.delete_object(Bucket=self._bucket, Key=self._base + key)
