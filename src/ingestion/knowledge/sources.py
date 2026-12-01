"""Lettura di una cartella di documenti già convertiti in `.md` o `.json`.

Serve a costruire l'indice senza la pipeline di ingestion (per esempio sui 2000 documenti
convertiti a mano) e a provarlo. Forme accettate:

- `.md`: testo del documento, con una testata facoltativa tra due righe `---`
  (`key`, `code`, `version`, `title`, `kind`, `aliases: [a, b]`, `status`, e per EJ200
  `issue`, `document_id`, `references`). Senza `key` vale il nome del file.
- `.json`: un oggetto (o una lista di oggetti) con gli stessi campi e il testo in `pages`
  (lista di `{"page": N, "text": "..."}`) oppure in `text` / `markdown` / `content`.
- `machine_tags.json`, `process_sheets.json`, `dr_recommendations.json`: righe nel formato
  di cycle-validation-v2. `aliases.json` si legge a parte (vedi cli.py).

Un file che non si riesce a leggere non ferma il giro: finisce tra gli scartati con il motivo.
"""

import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from ingestion.knowledge.codes import normalize_code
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
from ingestion.knowledge.text import Page, pages_text, split_lines

STRUCTURED = {"machine_tags.json", "process_sheets.json", "dr_recommendations.json"}
ALIASES_FILE = "aliases.json"
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
# RI nel catalogo di v2 si chiama EF (nome della cartella su S3).
_KIND_ALIASES = {"RI": "EF"}


class SourceError(ValueError):
    """File non leggibile: il messaggio finisce nel report, quindi mai testo del documento."""


def _first(row: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if row.get(name) not in (None, ""):
            return row[name]
    return None


def _text(value: Any) -> str | None:
    return None if value is None else str(value).strip() or None


def _strings(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list):
        return tuple(str(item) for item in value if str(item).strip())
    raise SourceError("lista attesa")


# ---------------------------------------------------------------- testata


def _scalar(raw: str) -> Any:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    if value.casefold() in {"true", "false"}:
        return value.casefold() == "true"
    return value


def _front_matter(lines: list[str]) -> tuple[dict[str, Any], list[str]]:
    if not lines or lines[0].strip() != "---":
        return {}, lines
    try:
        end = next(n for n in range(1, len(lines)) if lines[n].strip() == "---")
    except StopIteration:
        raise SourceError("testata senza riga di chiusura `---`") from None
    meta: dict[str, Any] = {}
    for number, line in enumerate(lines[1:end], start=2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, sep, raw = line.partition(":")
        if not sep or not name.strip():
            raise SourceError(f"testata: riga {number} senza `nome: valore`")
        raw = raw.strip()
        if raw.startswith("["):
            if not raw.endswith("]"):
                raise SourceError(f"testata: lista non chiusa alla riga {number}")
            meta[name.strip()] = [_scalar(part) for part in raw[1:-1].split(",") if part.strip()]
        else:
            meta[name.strip()] = _scalar(raw)
    return meta, lines[end + 1 :]


# ---------------------------------------------------------------- documenti


def _flags(meta: Mapping[str, Any]) -> tuple[bool, bool]:
    published, partial = status_flags(str(meta.get("status") or "ok"))
    if isinstance(meta.get("published"), bool):
        published = meta["published"]
    if isinstance(meta.get("partial"), bool):
        partial = meta["partial"]
    return published, partial


def _document(
    program: str, meta: Mapping[str, Any], lines: list[str], fallback: str
) -> ManualDoc | CatalogDoc:
    published, partial = _flags(meta)
    key = _text(_first(meta, "key", "document_key", "id")) or fallback
    if program == "civil":
        return ManualDoc(
            key=key,
            lines=tuple(lines),
            code=_text(meta.get("code")),
            version=_text(_first(meta, "version", "revision")),
            title=_text(_first(meta, "title", "titolo")) or "",
            kind=_text(meta.get("kind")),
            published=published,
            partial=partial,
            aliases=_strings(_first(meta, "aliases", "alias")),
        )
    kind = _text(meta.get("kind"))
    if kind is None:
        raise SourceError("manca `kind` (RN, RI/EF, RDR)")
    code = _text(meta.get("code")) or key
    document_id = _text(meta.get("document_id")) or (_UNSAFE.sub("_", fallback).strip("_") or "x")
    return CatalogDoc(
        code=code,
        kind=_KIND_ALIASES.get(kind.upper(), kind.upper()),
        document_id=document_id,
        lines=tuple(lines),
        issue=_text(meta.get("issue")),
        title=_text(_first(meta, "title", "titolo")) or "",
        published=published,
        partial=partial,
        references=_strings(meta.get("references")),
    )


def _json_lines(row: Mapping[str, Any]) -> list[str]:
    pages = _first(row, "pages", "pagine")
    if pages is not None:
        if not isinstance(pages, list):
            raise SourceError("`pages` deve essere una lista")
        parsed: list[Page] = []
        for position, page in enumerate(pages, start=1):
            if isinstance(page, str) or page is None:
                number, text = position, page
            elif isinstance(page, dict):
                number = int(_first(page, "page", "number", "page_number", "pagina") or position)
                text = _first(page, "text", "markdown", "content", "testo")
            else:
                raise SourceError("pagina in forma non riconosciuta")
            parsed.append(Page(number, None if text is None else tuple(str(text).splitlines())))
        return pages_text(sorted(parsed, key=lambda page: page.number))
    text = _first(row, "text", "markdown", "content", "testo")
    if text is None:
        raise SourceError("né `pages` né `text`/`markdown`/`content`")
    return split_lines(str(text).splitlines())


def _read_markdown(path: Path, program: str) -> list[ManualDoc | CatalogDoc]:
    meta, body = _front_matter(path.read_text(encoding="utf-8-sig").splitlines())
    return [_document(program, meta, body, path.stem)]


def _read_json_documents(loaded: Any, path: Path, program: str) -> list[ManualDoc | CatalogDoc]:
    rows = loaded if isinstance(loaded, list) else [loaded]
    out: list[ManualDoc | CatalogDoc] = []
    for position, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            raise SourceError(f"elemento {position}: atteso un oggetto")
        if len(rows) > 1 and _first(row, "key", "document_key", "id", "code") is None:
            raise SourceError(f"elemento {position}: manca `key`")
        out.append(_document(program, row, _json_lines(row), path.stem))
    return out


# ---------------------------------------------------------------- dati strutturati


def _rows(loaded: Any) -> list[dict[str, Any]]:
    if not isinstance(loaded, list) or not all(isinstance(item, dict) for item in loaded):
        raise SourceError("attesa una lista di oggetti")
    return loaded


def _structured(name: str, loaded: Any, entries: Entries) -> None:
    rows = _rows(loaded)
    if name == "machine_tags.json":
        for row in rows:
            tag = _text(row.get("tag"))
            if tag is None:
                entries.dropped["tm_row_no_tag"] += 1
                continue
            entries.tags.append(TagRow(tag, _text(row.get("function"))))
    elif name == "process_sheets.json":
        for row in rows:
            code = _text(row.get("code"))
            if code is None:
                entries.dropped["sp_row_no_code"] += 1
                continue
            label = _text(_first(row, "edition_label", "edition"))
            entries.sheets.append(
                SheetRow(
                    code=code,
                    edition=_text(row.get("edition")),
                    treatment=_text(row.get("treatment")),
                    engine_families=_strings(row.get("engine_families")),
                    table_id=_text(row.get("table_id")) or "",
                    edition_rank=edition_rank(label),
                )
            )
    else:
        for row in rows:
            serial = _text(row.get("serial_number"))
            raw = _text(row.get("procedure"))
            if serial is None:
                entries.dropped["dr_row_no_serial"] += 1
                continue
            if raw is None:
                entries.dropped["dr_row_no_decision"] += 1
                continue
            try:
                conditions = tuple(int(item) for item in row.get("conditions") or [])
            except (TypeError, ValueError):
                entries.dropped["dr_row_bad_conditions"] += 1
                continue
            entries.dr.append(
                DrRow(
                    serial_number=serial,
                    conditions=conditions,
                    procedure=dr_procedure(raw) or raw,
                    reference=_text(row.get("reference")),
                    tasks=_strings(row.get("tasks")),
                    manual=_text(row.get("manual")),
                )
            )


# ---------------------------------------------------------------- cartella


def _files(folder: Path) -> Iterable[Path]:
    return sorted(
        path
        for path in folder.rglob("*")
        if path.is_file() and path.suffix.lower() in {".md", ".json"}
    )


def _identity(document: ManualDoc | CatalogDoc) -> str:
    """Stessa uguaglianza di v2: due chiavi uguali dopo la normalizzazione sono lo stesso
    documento (e lo stesso file su un disco che non distingue maiuscole e minuscole)."""
    if isinstance(document, ManualDoc):
        return normalize_code(document.key)
    return "|".join(
        (normalize_code(document.code), document.issue or "", document.document_id.casefold())
    )


def read_folder(folder: Path, program: str) -> tuple[Entries, list[tuple[str, str]]]:
    """Voci lette dalla cartella e file scartati (percorso relativo, motivo)."""
    entries = Entries()
    skipped: list[tuple[str, str]] = []
    owner: dict[str, str] = {}
    for path in _files(folder):
        name = path.relative_to(folder).as_posix()
        if path.name == ALIASES_FILE:
            continue
        try:
            if path.name in STRUCTURED:
                _structured(path.name, json.loads(path.read_text(encoding="utf-8-sig")), entries)
                continue
            if path.suffix.lower() == ".md":
                documents = _read_markdown(path, program)
            else:
                loaded = json.loads(path.read_text(encoding="utf-8-sig"))
                documents = _read_json_documents(loaded, path, program)
        except UnicodeDecodeError:
            skipped.append((name, "non è testo UTF-8"))
            continue
        except json.JSONDecodeError as exc:
            skipped.append((name, f"JSON non valido (riga {exc.lineno})"))
            continue
        except (SourceError, ValueError, TypeError) as exc:
            skipped.append((name, str(exc) if isinstance(exc, SourceError) else type(exc).__name__))
            continue

        keys = [_identity(document) for document in documents]
        clash = next((owner[key] for key in keys if key in owner), None)
        if clash is not None or len(set(keys)) < len(keys):
            skipped.append((name, f"chiave già usata da {clash or name}"))
            continue
        for key, document in zip(keys, documents, strict=True):
            owner[key] = name
            if isinstance(document, ManualDoc):
                entries.manuals.append(document)
            else:
                entries.catalog.append(document)
    return entries, skipped
