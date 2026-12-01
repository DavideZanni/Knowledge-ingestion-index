"""Lettura della cartella scritta da ingestion_v2 (in locale o copiata dal bucket).

Forma della cartella: `<tipo>/[sottocartelle/]<nome>/<nome>.json`. Si legge solo il JSON del
record, cioè quello che ha lo stesso nome della cartella che lo contiene; `*.md`,
`*.source.json` e `aliases.json` si ignorano.

Tutti i nomi dei campi del record sono qui: se in azienda un campo si chiama diversamente, si
cambia solo questo file.

- tipo: `extraction.doc_type` (non `document.doc_type`: per le procedure DR vale `DR`);
- stato: `status` (`blocked` = documento non pubblicato; per TM, SP e DR le righe del record
  non entrano, `<tipo>_record_blocked`; `needs_review` = parziale, le righe restano);
- chiave: il nome della cartella del documento.

Un record illeggibile finisce tra gli scartati con un codice (`json_invalido`,
`campo_mancante:<nome>`, `tipo_sconosciuto:<valore>`, `forma_non_valida`), mai con testo del
documento. Un tipo dell'altro programma si conta in `dropped` (`not_in_program:<tipo>`).
"""

import dataclasses
import hashlib
import json
import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from ingestion.knowledge.entries import (
    CatalogDoc,
    DrRow,
    Entries,
    ManualDoc,
    SheetRow,
    TagRow,
    dr_procedure,
    edition_rank,
    status_flags,
)
from ingestion.knowledge.sources import _identity
from ingestion.knowledge.text import Page, markdown_pages_text, pages_text, split_lines

PROGRAM_TYPES = {
    "civil": frozenset({"RM", "SPM", "DR", "DR_PROC", "SP", "TM"}),
    "ej200": frozenset({"RDR", "RN", "RI"}),
}
CANCELLED = "annullata"
BLOCKED = "blocked"
NEEDS_REVIEW = "needs_review"
BLOCKABLE_ROWS = frozenset({"TM", "SP", "DR"})
OTHER = "OTHER"
REPAIR_TYPES = frozenset({"RN", "RI"})
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
_HAS_VALUE = re.compile(r"[A-Za-z0-9]")
_TYPE_LABEL = re.compile(r"[^A-Za-z0-9_-]+")


class RecordError(ValueError):
    """Record non utilizzabile: il messaggio è un codice, mai testo del documento."""


def _need(row: Mapping[str, Any], name: str) -> Any:
    if not isinstance(row, Mapping):
        raise RecordError("forma_non_valida")
    if row.get(name) is None:
        raise RecordError(f"campo_mancante:{name}")
    return row[name]


def _opt(value: Any) -> str | None:
    return None if value is None else str(value).strip() or None


def _list(row: Mapping[str, Any], name: str) -> list[Any]:
    value = _need(row, name)
    if not isinstance(value, list):
        raise RecordError("forma_non_valida")
    return value


# ---------------------------------------------------------------- testo


def _page_lines(page: Mapping[str, Any]) -> tuple[str, ...] | None:
    text = page.get("text")
    if text is None or page.get("outcome") == "failed":
        return None
    lines = tuple(str(line.get("text") or "") for line in text.get("lines") or [])
    return lines or None


def _pages(extraction: Mapping[str, Any]) -> list[str]:
    pages = [
        Page(int(_need(page, "page_number")), _page_lines(page))
        for page in _list(extraction, "pages")
    ]
    return pages_text(sorted(pages, key=lambda page: page.number))


def _strings(value: Any) -> list[str]:
    """Testi contenuti in `header_footer`, qualunque sia la forma (testo, lista, oggetto)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def _header_lines(extraction: Mapping[str, Any]) -> list[str]:
    """Testate e piè di pagina (`pages[].text.header_footer`) delle pagine lette: servono
    solo a confermare il codice del documento, non entrano nel testo."""
    out: list[str] = []
    for page in sorted(
        _list(extraction, "pages"), key=lambda page: int(_need(page, "page_number"))
    ):
        text = page.get("text")
        if not isinstance(text, Mapping) or page.get("outcome") == "failed":
            continue
        out.extend(
            line for value in _strings(text.get("header_footer")) for line in value.splitlines()
        )
    return out


def _procedure_lines(extraction: Mapping[str, Any]) -> list[str]:
    """Procedura DR: ogni sezione è una pagina, con titolo, paragrafi e righe delle tabelle."""
    tables = extraction.get("tables") or []
    pages: list[Page] = []
    for index, section in enumerate(_list(extraction, "sections")):
        lines: list[str] = []
        if _opt(section.get("title")):
            lines.append(str(section["title"]))
        for paragraph in section.get("paragraphs") or []:
            lines.extend(split_lines(str(paragraph).splitlines()))
        for table in tables:
            if table.get("section_index") == index:
                lines.extend(
                    " | ".join("" if cell is None else str(cell) for cell in row)
                    for row in table.get("rows") or []
                )
        pages.append(Page(index + 1, tuple(lines)))
    return pages_text(pages)


# ---------------------------------------------------------------- civil


def _document(record: Mapping[str, Any]) -> Mapping[str, Any]:
    document = record.get("document")
    return document if isinstance(document, Mapping) else {}


def _version_label(record: Mapping[str, Any]) -> str | None:
    version = _document(record).get("version")
    return _opt(version.get("label")) if isinstance(version, Mapping) else None


def _manual(
    key: str,
    kind: str,
    record: Mapping[str, Any],
    lines: list[str],
    header_lines: Iterable[str] = (),
) -> Entries:
    published, partial = status_flags(str(_need(record, "status")))
    doc = ManualDoc(
        key=key,
        lines=tuple(lines),
        header_lines=tuple(header_lines),
        code=_opt(_document(record).get("doc_code")),
        version=_version_label(record),
        title=key,
        kind=kind,
        published=published,
        partial=partial,
    )
    return Entries(manuals=[doc])


def _tags(extraction: Mapping[str, Any]) -> Entries:
    entries = Entries()
    for plate in _list(extraction, "plates"):
        if plate.get("status") == CANCELLED:
            entries.dropped["tm_row_cancelled"] += 1
        elif _opt(plate.get("plate")) is None:
            entries.dropped["tm_row_no_tag"] += 1
        else:
            functions = [str(item) for item in plate.get("functions") or [] if _opt(item)]
            entries.tags.append(TagRow(str(plate["plate"]).strip(), "; ".join(functions) or None))
    return entries


def _families(row: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(
        family
        for family, name in (("GENX", "genx"), ("LEAP", "leap"))
        if _HAS_VALUE.search(str(row.get(name) or ""))
    )


def _sheets(record: Mapping[str, Any], extraction: Mapping[str, Any]) -> Entries:
    entries = Entries()
    rank = edition_rank(_version_label(record))
    for row in _list(extraction, "rows"):
        if row.get("status") == CANCELLED:
            entries.dropped["sp_row_cancelled"] += 1
        elif _opt(row.get("scheda")) is None:
            entries.dropped["sp_row_no_code"] += 1
        else:
            entries.sheets.append(
                SheetRow(
                    code=str(row["scheda"]).strip(),
                    edition=_opt(extraction.get("edition")),
                    treatment=_opt(row.get("trattamento")),
                    engine_families=_families(row),
                    table_id=_opt(extraction.get("table_id")) or "",
                    edition_rank=rank,
                )
            )
    return entries


def _dr(record: Mapping[str, Any], extraction: Mapping[str, Any]) -> Entries:
    entries = Entries()
    reference = _opt(_document(record).get("doc_code"))
    for row in _list(extraction, "recommendations"):
        serial, decision = _opt(row.get("serial")), _opt(row.get("decision"))
        if serial is None:
            entries.dropped["dr_row_no_serial"] += 1
            continue
        if decision is None:
            entries.dropped["dr_row_no_decision"] += 1
            continue
        try:
            condition = row.get("condition_no")
            conditions = () if condition is None else (int(condition),)
        except (TypeError, ValueError):
            entries.dropped["dr_row_bad_conditions"] += 1
            continue
        entries.dr.append(
            DrRow(
                serial_number=serial,
                conditions=conditions,
                procedure=dr_procedure(decision) or decision,
                reference=reference,
                tasks=tuple(str(task) for task in row.get("task_refs") or [] if _opt(task)),
            )
        )
    return entries


# ---------------------------------------------------------------- EJ200


def _detected(extraction: Mapping[str, Any]) -> str | None:
    """Tipo riconosciuto dalla lettura del documento; può non coincidere con la cartella."""
    value = _opt(extraction.get("detected_type"))
    return None if value is None else _TYPE_LABEL.sub("_", value.upper())[:40]


def document_id(key: str, relative_folder: str) -> str:
    """Nome sicuro e stabile tra un giro e l'altro; l'impronta del percorso distingue due
    documenti con lo stesso nome in cartelle diverse (fonti diverse)."""
    readable = _UNSAFE.sub("_", key).strip("_")[:80] or "doc"
    return f"{readable}-{hashlib.sha256(relative_folder.encode('utf-8')).hexdigest()[:8]}"


def _rdr(
    key: str, folder: str, record: Mapping[str, Any], extraction: Mapping[str, Any]
) -> Entries:
    entries = Entries()
    detected = _detected(extraction)
    if detected == OTHER:
        entries.dropped["rdr_not_rdr"] += 1  # non è un RDR: resta fuori
        return entries
    if detected is not None and detected != "RDR":
        # Cartella sbagliata: i campi letti per un RDR non valgono per un altro tipo.
        entries.dropped[f"cartella_sbagliata:RDR->{detected}"] += 1
        return entries
    code = _opt(extraction.get("rdr_no"))
    if code is None:
        entries.dropped["rdr_no_code"] += 1
        return entries
    base = _opt(extraction.get("rdr_base"))
    published, partial = status_flags(str(_need(record, "status")))
    entries.catalog.append(
        CatalogDoc(
            code=code,
            kind="RDR",
            document_id=document_id(key, folder),
            lines=tuple(_pages(extraction)),
            issue=_opt(extraction.get("issue_no")),
            title=key,
            published=published,
            partial=partial,
            references=(base,) if base and base != code else (),
        )
    )
    return entries


def _repair(
    key: str, kind: str, folder: str, record: Mapping[str, Any], extraction: Mapping[str, Any]
) -> Entries:
    entries = Entries()
    detected = _detected(extraction)
    if detected == OTHER:
        entries.dropped["repair_not_rn_ri"] += 1
        return entries
    if detected is not None and detected not in REPAIR_TYPES:
        entries.dropped[f"cartella_sbagliata:{kind}->{detected}"] += 1
        return entries
    # RN e RI hanno gli stessi campi: vale il tipo riconosciuto, non la cartella.
    if detected is None:
        type_check = "unknown"
        entries.corrected[f"tipo_non_verificato:{kind}"] += 1
    elif detected == kind:
        type_check = "confirmed"
    else:
        type_check = "from_reading"
        entries.corrected[f"tipo_dalla_lettura:{kind}->{detected}"] += 1
        kind = detected
    code = _opt(extraction.get("document_code"))
    if code is None:
        entries.dropped["repair_no_code"] += 1
        return entries
    markdown = extraction.get("page_markdown") or {}
    if not isinstance(markdown, Mapping):
        raise RecordError("forma_non_valida")
    # Le chiavi sono stringhe: senza la conversione "10" verrebbe prima di "2".
    lines = (
        markdown_pages_text({int(number): text for number, text in markdown.items()})
        if markdown
        else _pages(extraction)
    )
    published, partial = status_flags(str(_need(record, "status")))
    entries.catalog.append(
        CatalogDoc(
            code=code,
            kind="RN" if kind == "RN" else "EF",  # RI nel catalogo di v2 si chiama EF
            document_id=document_id(key, folder),
            lines=tuple(lines),
            issue=_opt(extraction.get("issue")),
            title=_opt(extraction.get("title")) or key,
            published=published,
            partial=partial,
            type_check=type_check,
        )
    )
    return entries


# ---------------------------------------------------------------- record


def _record_entries(record: Any, key: str, folder: str, program: str) -> Entries:
    if not isinstance(record, Mapping):
        raise RecordError("forma_non_valida")
    extraction = _need(record, "extraction")
    if not isinstance(extraction, Mapping):
        raise RecordError("forma_non_valida")
    kind = str(_need(extraction, "doc_type")).strip().upper()
    known = PROGRAM_TYPES["civil"] | PROGRAM_TYPES["ej200"]
    if kind not in known:
        raise RecordError(f"tipo_sconosciuto:{_TYPE_LABEL.sub('_', kind)[:40]}")
    if kind not in PROGRAM_TYPES[program]:
        entries = Entries()
        entries.dropped[f"not_in_program:{kind}"] += 1
        return entries
    if kind in BLOCKABLE_ROWS and str(_need(record, "status")) == BLOCKED:
        # Un documento bloccato resta nel manifest con published: false; le righe di
        # targhe, schede e DR non hanno quel campo, quindi si tolgono.
        entries = Entries()
        entries.dropped[f"{kind.lower()}_record_blocked"] += 1
        if kind == "SP":
            entries.blocked_sheet_editions.append(
                (_opt(extraction.get("table_id")) or "", edition_rank(_version_label(record)))
            )
        return entries

    readers: dict[str, Callable[[], Entries]] = {
        "RM": lambda: _manual(key, kind, record, _pages(extraction), _header_lines(extraction)),
        "SPM": lambda: _manual(key, kind, record, _pages(extraction), _header_lines(extraction)),
        "DR_PROC": lambda: _manual(key, kind, record, _procedure_lines(extraction)),
        "TM": lambda: _tags(extraction),
        "SP": lambda: _sheets(record, extraction),
        "DR": lambda: _dr(record, extraction),
        "RDR": lambda: _rdr(key, folder, record, extraction),
        "RN": lambda: _repair(key, kind, folder, record, extraction),
        "RI": lambda: _repair(key, kind, folder, record, extraction),
    }
    entries = readers[kind]()
    if kind in BLOCKABLE_ROWS and str(_need(record, "status")) == NEEDS_REVIEW:
        entries.tags = [dataclasses.replace(row, partial=True) for row in entries.tags]
        entries.sheets = [dataclasses.replace(row, partial=True) for row in entries.sheets]
        entries.dr = [dataclasses.replace(row, partial=True) for row in entries.dr]
        rows = {"TM": len(entries.tags), "SP": len(entries.sheets), "DR": len(entries.dr)}
        entries.partial_rows[kind.lower()] += rows[kind]
    return entries


def _record_files(folder: Path) -> Iterable[Path]:
    return sorted(
        path
        for path in folder.rglob("*.json")
        if path.is_file() and path.stem == path.parent.name and path.parent != folder
    )


def read_ingestion_folder(folder: Path, program: str) -> tuple[Entries, list[tuple[str, str]]]:
    """Voci lette dai record di ingestion_v2 e record scartati (percorso relativo, codice).
    Stessa firma di `sources.read_folder`."""
    if program not in PROGRAM_TYPES:
        raise ValueError(f"program: atteso uno di {', '.join(PROGRAM_TYPES)}")
    entries = Entries()
    skipped: list[tuple[str, str]] = []
    owner: dict[str, str] = {}
    for path in _record_files(folder):
        name = path.relative_to(folder).as_posix()
        relative_folder = path.parent.relative_to(folder).as_posix()
        try:
            record = json.loads(path.read_text(encoding="utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            skipped.append((name, "json_invalido"))
            continue
        try:
            found = _record_entries(record, path.parent.name, relative_folder, program)
        except RecordError as exc:
            skipped.append((name, str(exc)))
            continue
        except (AttributeError, KeyError, TypeError, ValueError):
            skipped.append((name, "forma_non_valida"))
            continue

        documents: list[ManualDoc | CatalogDoc] = [*found.manuals, *found.catalog]
        keys = [_identity(document) for document in documents]
        clash = next((owner[key] for key in keys if key in owner), None)
        if clash is not None:
            skipped.append((name, f"chiave già usata da {clash}"))
            continue
        for key in keys:
            owner[key] = name
        entries.extend(found)
    return entries, skipped
