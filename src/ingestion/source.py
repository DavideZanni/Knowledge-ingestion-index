"""Contratto della sorgente dei documenti: elencare e leggere oggetti.

Solo l'interfaccia, i dati restituiti e gli errori; l'adattatore vero è in `aws_adapters.py`.
"""

from collections.abc import Iterator
from typing import Protocol

from pydantic import Field

from ingestion.models import Contract


class SourceNotFound(Exception):
    """L'oggetto non è più presente nella sorgente."""


class SourceTemporaryError(Exception):
    """Problema temporaneo di accesso alla sorgente."""


class ListingInterrupted(Exception):
    """L'elenco si è interrotto: è incompleto."""


class ObjectInfo(Contract):
    key: str
    version_id: str | None = None
    etag: str | None = None
    size: int = Field(ge=0)


class ObjectRead(Contract):
    data: bytes = Field(repr=False)
    version_id: str | None = None
    etag: str | None = None


class SourceBucket(Protocol):
    def list(self, prefix: str) -> Iterator[ObjectInfo]: ...

    def read(self, key: str, *, version_id: str | None = None) -> ObjectRead: ...
