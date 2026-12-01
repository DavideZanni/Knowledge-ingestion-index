"""Riconosce tipo e versione del documento dalla chiave del file.

Restituisce un riferimento al documento (`DocumentRef`) oppure un rifiuto motivato (`Rejection`):
i file inattesi non sollevano eccezioni. Non c'è un `try` generale: gli errori delle impostazioni
o dei modelli si propagano.
"""

import hashlib
import re
from pathlib import PurePosixPath

from ingestion.config import Settings
from ingestion.extractors.sp import SpName, parse_sp_name
from ingestion.extractors.tm import TmName, parse_tm_name
from ingestion.models import (
    DocType,
    DocumentRef,
    FamilySource,
    ReasonCode,
    Rejection,
    SourceRef,
    VersionKind,
    VersionRef,
)

# Prefisso del tipo nel nome del file → tipo interno (5 voci; da confermare col confronto).
KNOWN_TYPES: dict[str, DocType] = {
    "RM": DocType.RM,
    "SPM": DocType.SPM,
    "DR": DocType.DR,
    "SP": DocType.SP,
    "TM": DocType.TM,
}

CHAPTER_RE = re.compile(r"(?i)ch(\d+)")
REVISION_RE = re.compile(r"(?i)rev(\d+)")
# Forme che sembrano una versione ma non valgono per quel tipo.
MALFORMED_VERSION_RE = re.compile(r"(?i)ch.*|rev\d+|\d{8}|ed_?\d+")

# Le due coppie di qualificatori ammesse per le procedure in Word (una ha un errore di
# ortografia noto, tenuto apposta). Valori sul PC.
PROCEDURE_LABELS: frozenset[tuple[str, str]] = frozenset(
    {("VALORE_SUL_PC", "VALORE_SUL_PC"), ("VALORE_SUL_PC_2", "VALORE_SUL_PC_2")}
)
_FINAL = "final"
_WORD = frozenset({".doc", ".docx"})
_EXTENSIONS = frozenset({".pdf"}) | _WORD  # da confermare col confronto
_WORD_TYPE = DocType.DR  # l'unico tipo che può essere in Word (Copilot lo nasconde)
_TM_CODE = "VALORE_SUL_PC"  # codice interno fisso delle targhe


def dr_qualifiers_valid(qualifiers: list[str], suffix: str) -> bool:
    """Nessun qualificatore o solo «Final»; per un Word, una coppia ammessa."""
    lowered = [item.casefold() for item in qualifiers]
    if not lowered or lowered == [_FINAL]:
        return True
    if suffix not in _WORD or len(lowered) != 2:
        return False
    allowed = {(a.casefold(), b.casefold()) for a, b in PROCEDURE_LABELS}
    return (lowered[0], lowered[1]) in allowed


def identify(
    key: str,
    data: bytes,
    settings: Settings,
    *,
    source_version_id: str | None = None,
    source_etag: str | None = None,
) -> DocumentRef | Rejection:
    def reject(reason: ReasonCode) -> Rejection:
        return Rejection(key=key, reason=reason)

    if not key.startswith(settings.source_prefix):
        return reject(ReasonCode.unknown_folder)
    relative = key[len(settings.source_prefix) :]
    if "/" in relative:
        return reject(ReasonCode.in_subfolder)

    path = PurePosixPath(relative)
    suffix = path.suffix.lower()
    if not suffix or suffix not in _EXTENSIONS:
        return reject(ReasonCode.unsupported_extension)

    segments = path.stem.split("_")
    doc_type = KNOWN_TYPES.get(segments[0]) if segments[0] else None
    if not path.stem or len(segments) < 2 or doc_type is None:
        return reject(ReasonCode.unparsable_name)
    if doc_type not in settings.doc_types:
        return reject(ReasonCode.type_not_supported)
    if suffix in _WORD and doc_type != _WORD_TYPE:
        return reject(ReasonCode.unsupported_extension)

    source = SourceRef(
        program=settings.program,
        key=key,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        source_version_id=source_version_id,
        source_etag=source_etag,
    )
    if doc_type == DocType.SP:
        return _sp_ref(path.stem, source)
    if doc_type == DocType.TM:
        return _tm_ref(path.stem, source)
    if doc_type == DocType.DR:
        return _dr_ref(segments, suffix, source)

    last = segments[-1]
    chapter = CHAPTER_RE.fullmatch(last)
    if chapter is None:
        if MALFORMED_VERSION_RE.fullmatch(last):
            return reject(ReasonCode.unparsable_version)
        return reject(ReasonCode.missing_version)
    if len(segments) < 3 or not segments[1]:
        return reject(ReasonCode.unparsable_name)

    code = segments[1]
    scope = "_".join(segments[2:-1]) or None
    family = next(
        (
            value
            for prefix, value in settings.family_prefixes.items()
            if code.upper().startswith(prefix.upper())
        ),
        None,
    )
    return DocumentRef(
        doc_type=doc_type,
        doc_code=code,
        scope=scope,
        version=VersionRef(
            kind=VersionKind.chapter, label=last, ordinal=(int(chapter.group(1)),)
        ),
        family=family,
        family_source=FamilySource.name if family is not None else None,
        source=source,
    )


def _sp_ref(stem: str, source: SourceRef) -> DocumentRef | Rejection:
    """Tabella SP: codice = identificatore della tabella, versione dal nome."""
    parsed = parse_sp_name(stem)
    if not isinstance(parsed, SpName):
        return Rejection(key=source.key, reason=parsed)
    return DocumentRef(
        doc_type=DocType.SP,
        doc_code=parsed.table_id,
        scope=None,
        version=parsed.version,
        family=None,
        family_source=None,
        source=source,
    )


def _tm_ref(stem: str, source: SourceRef) -> DocumentRef | Rejection:
    """Targhe: codice interno fisso, versione dal nome."""
    parsed = parse_tm_name(stem)
    if not isinstance(parsed, TmName):
        return Rejection(key=source.key, reason=parsed)
    return DocumentRef(
        doc_type=DocType.TM,
        doc_code=_TM_CODE,
        scope=None,
        version=parsed.version,
        family=None,
        family_source=None,
        source=source,
    )


def _dr_ref(segments: list[str], suffix: str, source: SourceRef) -> DocumentRef | Rejection:
    """DR: `DR_<codice>[_qualificatori]_rev<N>`."""
    last = segments[-1]
    revision = REVISION_RE.fullmatch(last)
    if revision is None:
        malformed = len(segments) > 2 and MALFORMED_VERSION_RE.fullmatch(last)
        reason = ReasonCode.unparsable_version if malformed else ReasonCode.missing_version
        return Rejection(key=source.key, reason=reason)

    middle = segments[1:-1]
    if not middle or not middle[0] or not dr_qualifiers_valid(middle[1:], suffix):
        return Rejection(key=source.key, reason=ReasonCode.unparsable_name)
    try:
        number = int(revision.group(1))
    except ValueError:
        return Rejection(key=source.key, reason=ReasonCode.unparsable_version)
    return DocumentRef(
        doc_type=DocType.DR,
        doc_code=middle[0],
        scope=None,
        version=VersionRef(kind=VersionKind.revision, label=last, ordinal=(number,)),
        family=None,
        family_source=None,
        source=source,
    )
