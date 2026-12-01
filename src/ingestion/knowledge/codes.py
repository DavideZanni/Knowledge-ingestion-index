"""Normalizzazione dei codici e nomi di file, identiche a quelle di cycle-validation-v2.

`normalize_code` è la stessa di `cycle_validation.text`: due nomi uguali qui sono uguali
anche per v2. `file_name` è la stessa di `cycle_validation.kb.documents`.
"""

import hashlib
import re
import unicodedata

_WHITESPACE = re.compile(r"\s+")
_DASHES = str.maketrans(dict.fromkeys("‐‑‒–—−", "-"))
_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})
_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")


def normalize_code(value: str) -> str:
    """Forma canonica di un codice: maiuscole, senza spazi, trattini unificati."""
    folded = unicodedata.normalize("NFKC", value).translate(_DASHES).translate(_QUOTES)
    return _WHITESPACE.sub("", folded).upper()


def digest(*identity: str) -> str:
    return hashlib.sha256(repr(identity).encode("utf-8")).hexdigest()[:10]


def file_name(label: str) -> str:
    """Nome di file sicuro per `label`; se va ripulito porta anche l'impronta dell'originale,
    così due nomi che si ripuliscono allo stesso modo non finiscono nello stesso file."""
    readable = _UNSAFE.sub("_", label).strip("_")[:80]
    if readable == label:
        return f"{label}.md"
    return f"{readable or 'x'}-{digest(label)}.md"


def is_safe_name(value: str) -> bool:
    """Nome usabile come cartella o versione: niente separatori, niente `.` o `..`."""
    return bool(_SAFE_NAME.match(value)) and value not in {".", ".."}
