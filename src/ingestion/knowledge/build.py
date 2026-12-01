"""Costruzione e controllo dell'indice nel formato letto da cycle-validation-v2.

Civile (cartella letta da `cycle_validation.kb.local.load_local_knowledge`):

    manifest.json            versione ed elenco dei documenti
    documents/<chiave>.md    testo a righe con `<!-- page N -->`
    tasks.json               manuale, task -> righe
    machine_tags.json        targhe (TM)
    process_sheets.json      schede di processo (SP)
    dr_recommendations.json  recommendation DR per serial number
    uncertainty.json         voci incerte e perché (righe da record parziali, valori
                             alternativi, collegamenti DR dubbi): file in più, gli altri
                             restano nel formato di v2

EJ200 (letto da `cycle_validation.kb.ej200`):

    catalog.json                              una voce per issue
    uncertainty.json                          voci del catalogo scelte tra copie diverse
    text/<document_id>/<content_hash>.md      testo della issue

Lo stesso contenuto dà sempre gli stessi byte; l'impronta (`fingerprint`) non dipende dalla
versione, così un giro che non cambia nulla si riconosce.
"""

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ingestion.knowledge.codes import file_name, is_safe_name, normalize_code
from ingestion.knowledge.entries import CatalogDoc, DrRow, Entries, ManualDoc, SheetRow, TagRow
from ingestion.knowledge.text import (
    UNREAD_PAGE,
    TaskRules,
    document_code,
    document_task,
    header_codes,
    scan_tasks,
    split_lines,
)

PROGRAMS = ("civil", "ej200")
DOCUMENT_FILES = {"civil": "manifest.json", "ej200": "catalog.json"}
_LIST_LIMIT = 200


def dump_json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _text_bytes(lines: Sequence[str]) -> bytes:
    return ("\n".join(lines) + "\n").encode("utf-8") if lines else b""


@dataclass
class IndexReport:
    """Riepilogo del giro: solo chiavi, codici e conteggi, mai testo dei documenti."""

    program: str
    version: str
    documents: int = 0
    # Documenti che v2 può usare (non bloccati) e, tra questi, quelli parziali.
    published_documents: int = 0
    partial_documents: int = 0
    tasks: int = 0
    tags: int = 0
    sheets: int = 0
    dr: int = 0
    toc_lines: int = 0
    # Documenti che sono tutti un solo task (LEAP): codice nel nome, confermato dal testo o
    # dalle testate estratte a parte (`document_tasks_from_header`).
    document_tasks: int = 0
    document_tasks_from_header: int = 0
    # Nome con un codice LEAP senza conferma: né riga da sola nel testo né testata.
    document_code_not_in_header: list[str] = field(default_factory=list)
    # Nome con un codice LEAP, ma in testata c'è un codice LEAP diverso.
    document_code_header_mismatch: list[str] = field(default_factory=list)
    without_tasks: list[str] = field(default_factory=list)
    repeated: list[tuple[str, str, int]] = field(default_factory=list)
    long_tasks: list[tuple[str, str, int]] = field(default_factory=list)
    unread_pages: dict[str, int] = field(default_factory=dict)
    shared_names: list[tuple[str, list[str]]] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    # Esito di ogni conflitto: occorrenze, valori diversi e quale voce è rimasta (solo conteggi).
    conflict_outcomes: dict[str, str] = field(default_factory=dict)
    # Voci ripetute con gli stessi valori: se ne tiene una, non sono conflitti.
    identical_duplicates: dict[str, int] = field(default_factory=dict)
    # Recommendation DR senza manuale, per motivo; task citati dai DR che l'indice non ha.
    dr_unlinked: dict[str, int] = field(default_factory=dict)
    dr_cited_tasks: int = 0
    # Task citati dai DR che non aprono un task in nessun manuale dell'indice.
    dr_missing_tasks: list[str] = field(default_factory=list)
    # Tra questi, quelli il cui codice compare come parola nel testo o nelle testate di
    # qualche manuale, con i manuali. Solo un fatto osservato: una citazione («Refer to
    # TASK ...») non è un errore del riconoscimento. Gli altri non si trovano nei contenuti
    # disponibili, il che non prova che il documento manchi (pagine non lette, altra forma).
    dr_cited_in_text: dict[str, list[str]] = field(default_factory=dict)
    # Per ogni DR senza manuale (o con il manuale della fonte non confermato): motivo e stato
    # di ogni task citato, per verificare a mano il motivo.
    dr_unlinked_detail: list[dict[str, Any]] = field(default_factory=list)
    dr_linked_partial: int = 0
    partial_rows: dict[str, int] = field(default_factory=dict)
    dropped: dict[str, int] = field(default_factory=dict)
    corrected: dict[str, int] = field(default_factory=dict)
    # File della sorgente non letti (solo per le cartelle: sources.py), con il motivo.
    skipped: list[tuple[str, str]] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        return {
            "documenti": self.documents,
            "documenti_pubblicati": self.published_documents,
            "documenti_parziali": self.partial_documents,
            "task": self.tasks,
            "task_documento_intero": self.document_tasks,
            "task_documento_da_testata": self.document_tasks_from_header,
            "codice_documento_senza_testata": len(self.document_code_not_in_header),
            "codice_documento_diverso_in_testata": len(self.document_code_header_mismatch),
            "targhe": self.tags,
            "schede": self.sheets,
            "recommendation_dr": self.dr,
            "documenti_senza_task": len(self.without_tasks),
            "pagine_non_lette": sum(self.unread_pages.values()),
            "righe_di_sommario": self.toc_lines,
            "conflitti": len(self.conflicts),
            "duplicati_identici": sum(self.identical_duplicates.values()),
            "dr_senza_manuale": sum(self.dr_unlinked.values()),
            "task_citati_dai_dr": self.dr_cited_tasks,
            "task_citati_dai_dr_indicizzati": self.dr_cited_tasks - len(self.dr_missing_tasks),
            "task_citati_dai_dr_non_indicizzati": len(self.dr_missing_tasks),
            "task_citati_dai_dr_citati_nel_testo": len(self.dr_cited_in_text),
            "task_citati_dai_dr_non_trovati_nei_contenuti": len(self.dr_missing_tasks)
            - len(self.dr_cited_in_text),
            "dr_con_incongruenza_dimostrata": self.dr_unlinked.get(_DR_PROVEN, 0),
            "dr_collegati_a_manuale_parziale": self.dr_linked_partial,
            "righe_da_record_parziali": sum(self.partial_rows.values()),
            "file_scartati": len(self.skipped),
        }

    def to_json(self) -> dict[str, Any]:
        return {
            "programma": self.program,
            "versione": self.version,
            "conteggi": self.counts(),
            "documenti_senza_task": self.without_tasks,
            "codice_documento_senza_testata": self.document_code_not_in_header,
            "codice_documento_diverso_in_testata": self.document_code_header_mismatch,
            "codici_ripetuti": [list(item) for item in self.repeated],
            "task_lunghi": [list(item) for item in self.long_tasks],
            "pagine_non_lette": self.unread_pages,
            "nomi_in_comune": [[name, keys] for name, keys in self.shared_names],
            "conflitti": self.conflicts,
            "esiti_conflitti": self.conflict_outcomes,
            "duplicati_identici": self.identical_duplicates,
            "dr_senza_manuale": self.dr_unlinked,
            "task_citati_dai_dr_non_indicizzati": self.dr_missing_tasks,
            "task_citati_dai_dr_citati_nel_testo": self.dr_cited_in_text,
            "dettaglio_dr_senza_manuale": self.dr_unlinked_detail,
            "righe_da_record_parziali": self.partial_rows,
            "scartati": self.dropped,
            "correzioni_automatiche": self.corrected,
            "file_non_letti": [list(item) for item in self.skipped],
        }

    def render(self) -> str:
        out = [
            f"# Indice {self.program}, versione {self.version}",
            "",
            "| Voce | Numero |",
            "|---|---|",
        ]
        out += [f"| {name} | {value} |" for name, value in self.counts().items()]

        def section(title: str, note: str, rows: Sequence[str]) -> None:
            if not rows:
                return
            out.extend(["", f"## {title}", "", note, ""])
            out.extend(f"- {row}" for row in rows[:_LIST_LIMIT])
            if len(rows) > _LIST_LIMIT:
                out.append(f"- ... e altri {len(rows) - _LIST_LIMIT}")

        section(
            "File non letti",
            "Non sono nell'indice: correggere il file e rifare il giro.",
            [f"`{name}`: {reason}" for name, reason in self.skipped],
        )
        section(
            "Documenti senza task",
            "Nessuna riga apre un task: o il documento non ne ha, o la regola del titolo non "
            "lo riconosce (vedi regole.json).",
            [f"`{key}`" for key in self.without_tasks],
        )
        section(
            "Codice del documento senza testata",
            "Il nome contiene un codice LEAP, ma il codice non sta da solo su nessuna riga del "
            "testo e non compare nelle testate estratte: il documento non diventa un task. "
            "Controllare come è stata estratta la testata.",
            [f"`{key}`" for key in self.document_code_not_in_header],
        )
        section(
            "Codice diverso in testata",
            "Il nome contiene un codice LEAP, ma la testata ne riporta un altro: il documento "
            "non diventa un task. Controllare se il file è quello giusto.",
            [f"`{key}`" for key in self.document_code_header_mismatch],
        )
        section(
            "Pagine non lette",
            "Pagine senza testo valido (scansioni?): i task lì dentro non si trovano.",
            [f"`{key}`: {count}" for key, count in sorted(self.unread_pages.items())],
        )
        section(
            "Codici aperti in più punti",
            "Lo stesso codice apre un task in punti separati (sommario senza puntini, "
            "duplicato?): si è tenuto il blocco più lungo. Controllare a mano qualche caso.",
            [f"`{key}` {code}: {count} punti" for key, code, count in self.repeated],
        )
        section(
            "Task lunghi",
            "Più righe della soglia: forse la regola non vede il titolo del task successivo.",
            [f"`{key}` {code}: {count} righe" for key, code, count in self.long_tasks],
        )
        section(
            "Nomi in comune",
            "Lo stesso nome porta a documenti di codici diversi: v2 risponderà «ambiguo».",
            [f"`{name}`: {', '.join(keys)}" for name, keys in self.shared_names],
        )
        section(
            "Conflitti",
            "Voci con lo stesso codice e valori diversi. Targhe e schede: si tengono tutti i "
            "valori, uniti con «; ». Catalogo EJ200: v2 vuole una voce per codice e issue, "
            "l'esito dice quale è rimasta e perché.",
            [
                f"`{name}`: {self.conflict_outcomes[name]}"
                if name in self.conflict_outcomes
                else f"`{name}`"
                for name in self.conflicts
            ],
        )
        section(
            "Recommendation DR senza manuale",
            "Il campo `manual` è vuoto o inutilizzabile, per motivo: senza task citati, task "
            "non presenti nell'indice, task in manuali "
            "diversi, più manuali possibili, solo manuali non pubblicati (bloccati), manuale "
            "indicato ma assente o non pubblicato. `manuale_indicato_contraddetto`: i task "
            "citati stanno in un altro manuale, il campo è stato svuotato; "
            "`task_non_nel_manuale_indicato`: il manuale della fonte resta, ma i suoi task "
            "citati non sono nell'indice. `task_non_nell_indice`: almeno un task citato non "
            "apre un task in nessun manuale (vedi sotto se è citato nel testo o non trovato).",
            [f"{reason}: {count}" for reason, count in sorted(self.dr_unlinked.items())],
        )
        unread = sum(self.unread_pages.values())
        section(
            "Task citati dai DR e non indicizzati",
            f"Su {self.dr_cited_tasks} task distinti citati dai DR, questi non aprono un task in "
            "nessun manuale dell'indice. «citato nel testo di»: il codice compare nel testo o "
            "nelle testate, ma nessuna riga apre il task; spesso è solo un riferimento da un "
            "altro task, non un errore del riconoscimento. «non trovato nei contenuti "
            "disponibili»: il codice non compare in nessun documento letto; non prova che il "
            "documento manchi"
            + (f" ({unread} pagine non lette, codice in altra forma)." if unread else "."),
            [
                f"`{code}`: citato nel testo di {', '.join(f'`{key}`' for key in keys)}"
                if (keys := self.dr_cited_in_text.get(code))
                else f"`{code}`: non trovato nei contenuti disponibili"
                for code in self.dr_missing_tasks
            ],
        )
        section(
            "Dettaglio dei DR senza manuale",
            "Per ogni DR: motivo e, per ogni task citato, dove sta. «task in» = apre un task "
            "in quel manuale; «citato in» = compare solo come riferimento; «non trovato» = "
            "non compare nei contenuti disponibili. «incongruenza dimostrata» solo quando i "
            "task citati stanno tutti in un manuale diverso da quello indicato dalla fonte.",
            [_dr_detail_line(item) for item in self.dr_unlinked_detail],
        )
        section(
            "Righe da record parziali",
            "Targhe, schede e DR entrate da record `needs_review`: nei file dell'indice non si "
            "distinguono dalle altre, perché il formato letto da v2 non ha questo campo.",
            [f"{kind}: {count}" for kind, count in sorted(self.partial_rows.items())],
        )
        section(
            "Correzioni automatiche",
            "Voci rimaste nell'indice ma corrette o non verificate in lettura: "
            "`tipo_dalla_lettura` = documento in una cartella di un altro tipo, pubblicato con il "
            "tipo riconosciuto; `tipo_non_verificato` = la lettura non dice il tipo, vale la "
            "cartella.",
            [f"{reason}: {count}" for reason, count in sorted(self.corrected.items())],
        )
        section(
            "Righe scartate",
            "Righe dei record che non possono entrare nell'indice, per motivo.",
            [f"{reason}: {count}" for reason, count in sorted(self.dropped.items())],
        )
        return "\n".join(out) + "\n"


@dataclass(frozen=True)
class KnowledgeIndex:
    program: str
    version: str
    files: dict[str, bytes]  # percorso relativo alla cartella della versione -> byte
    fingerprint: str
    report: IndexReport

    @property
    def documents(self) -> int:
        return self.report.documents

    @property
    def published_documents(self) -> int:
        return self.report.published_documents

    @property
    def partial_documents(self) -> int:
        return self.report.partial_documents

    @property
    def tasks(self) -> int:
        return self.report.tasks

    @property
    def tags(self) -> int:
        return self.report.tags

    @property
    def sheets(self) -> int:
        return self.report.sheets

    @property
    def dr(self) -> int:
        return self.report.dr


def parse_aliases(data: bytes | None) -> dict[str, list[str]]:
    """`aliases.json`: {"chiave o codice": ["alias", ...]}. Scritto da una persona."""
    if data is None:
        return {}
    try:
        loaded = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("aliases.json: JSON non valido") from exc
    if not isinstance(loaded, dict) or not all(
        isinstance(value, list) and all(isinstance(item, str) for item in value)
        for value in loaded.values()
    ):
        raise ValueError("aliases.json: atteso un oggetto {nome: [alias, ...]}")
    return {str(key): list(value) for key, value in loaded.items()}


def _fingerprint(files: Mapping[str, bytes]) -> str:
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.encode("utf-8") + b"\0" + files[path] + b"\0")
    return digest.hexdigest()


# ---------------------------------------------------------------- civile


@dataclass(frozen=True)
class _Written:
    doc: ManualDoc
    path: str
    lines: list[str]
    ranges: dict[str, tuple[int, int]]


def _manuals(
    docs: Sequence[ManualDoc],
    aliases: Mapping[str, Sequence[str]],
    rules: TaskRules,
    report: IndexReport,
) -> tuple[list[_Written], list[dict[str, Any]]]:
    seen: dict[str, str] = {}
    for doc in docs:
        if not doc.key.strip():
            raise ValueError("empty_key")
        name = normalize_code(doc.key)
        if name in seen:
            raise ValueError(f"duplicate_key:{doc.key}")
        seen[name] = doc.key

    written: list[_Written] = []
    rows: list[dict[str, Any]] = []
    for doc in sorted(docs, key=lambda item: item.key):
        lines = split_lines(doc.lines)
        scan = scan_tasks(lines, rules)
        ranges = dict(scan.ranges)
        whole = document_task(lines, (doc.code, doc.key), rules, doc.header_lines)
        own = document_code((doc.code, doc.key), rules)
        if whole is not None and whole.code not in ranges:
            ranges[whole.code] = whole.range
            report.document_tasks += 1
            if whole.confirmed_by == "testata":
                report.document_tasks_from_header += 1
        elif whole is None and own is not None:
            if header_codes(doc.header_lines, rules):
                # In testata c'è un altro codice LEAP: il nome non basta, nessun task.
                report.document_code_header_mismatch.append(doc.key)
            else:
                report.document_code_not_in_header.append(doc.key)
        path = f"documents/{file_name(doc.key)}"
        written.append(_Written(doc, path, lines, ranges))

        report.tasks += len(ranges)
        report.toc_lines += scan.toc_lines
        if not ranges:
            report.without_tasks.append(doc.key)
        report.repeated += [(doc.key, code, count) for code, count in sorted(scan.repeated.items())]
        report.long_tasks += [
            (doc.key, code, end - start + 1)
            for code, (start, end) in ranges.items()
            if end - start + 1 > rules.long_task_lines and (whole is None or code != whole.code)
        ]
        unread = sum(1 for line in lines if UNREAD_PAGE.match(line))
        if unread:
            report.unread_pages[doc.key] = unread

        names = {
            *doc.aliases,
            *aliases.get(doc.key, ()),
            *(aliases.get(doc.code, ()) if doc.code else ()),
        }
        # `lines`: v2 controlla gli intervalli dei task senza aprire il file.
        row: dict[str, Any] = {"key": doc.key, "file": path, "lines": len(lines)}
        if doc.version:
            row["version"] = doc.version
        if doc.title:
            row["title"] = doc.title
        if doc.code:
            row["code"] = doc.code
        if doc.kind:
            row["kind"] = doc.kind
        extra = sorted(name for name in names if name.strip() and name != doc.key)
        if extra:
            row["aliases"] = extra
        if not doc.published:
            row["published"] = False
        if doc.partial:
            row["partial"] = True
        rows.append(row)
    report.documents = len(written)
    report.published_documents = sum(1 for item in written if item.doc.published)
    report.partial_documents = sum(1 for item in written if item.doc.published and item.doc.partial)
    report.shared_names = _shared_names(written, aliases)
    return written, rows


def _shared_names(
    written: Sequence[_Written], aliases: Mapping[str, Sequence[str]]
) -> list[tuple[str, list[str]]]:
    """Nomi (chiave, codice, alias) che portano a documenti di codici diversi."""
    owners: dict[str, dict[str, str]] = {}
    for item in written:
        doc = item.doc
        group = normalize_code(doc.code or doc.key)
        names = {doc.key, *doc.aliases, *aliases.get(doc.key, ())}
        if doc.code:
            names |= {doc.code, *aliases.get(doc.code, ())}
        for name in {normalize_code(name) for name in names if name.strip()}:
            owners.setdefault(name, {})[doc.key] = group
    return [
        (name, sorted(keys)) for name, keys in sorted(owners.items()) if len(set(keys.values())) > 1
    ]


_SEPARATOR = "; "


def _merge(values: Iterable[str | None]) -> str | None:
    """Tutti i valori diversi, uniti con `; ` in ordine alfabetico: nessuno sparisce e il
    risultato non dipende dall'ordine dei file. Un valore già unito si riapre."""
    parts = {
        part.strip()
        for value in values
        if value
        for part in value.split(_SEPARATOR)
        if part.strip()
    }
    return _SEPARATOR.join(sorted(parts)) or None


def _outcome(occurrences: int, values: int) -> str:
    return f"{occurrences} occorrenze, {values} valori diversi; tenuti tutti, uniti con «; »"


Uncertain = dict[str, set[str]]


def _uncertainty(items: Uncertain) -> dict[str, list[str]]:
    return {name: sorted(reasons) for name, reasons in sorted(items.items())}


def _tags(
    rows: Iterable[TagRow],
    conflicts: set[str],
    outcomes: dict[str, str],
    identical: Counter[str],
    uncertain: Uncertain,
) -> list[dict[str, Any]]:
    seen: dict[str, list[TagRow]] = {}
    for row in rows:
        if not row.tag.strip():
            raise ValueError("tm_row_invalid")
        seen.setdefault(normalize_code(row.tag), []).append(row)
    out: list[dict[str, Any]] = []
    for found in seen.values():
        tag = min(row.tag.strip() for row in found)
        values = {row.function for row in found}
        if len(found) > 1 and len(values) == 1:
            identical["tm"] += len(found) - 1
        elif len(values) > 1:
            name = f"tm_duplicate:{tag}"
            conflicts.add(name)
            outcomes[name] = _outcome(len(found), len(values))
            uncertain.setdefault(tag, set()).add("valori_alternativi")
        if any(row.partial for row in found):
            uncertain.setdefault(tag, set()).add("da_record_parziale")
        out.append({"tag": tag, "function": _merge(row.function for row in found)})
    return sorted(out, key=lambda row: row["tag"])


def _sheet_value(row: SheetRow) -> tuple[Any, ...]:
    return row.edition, row.treatment, row.engine_families


def _sheet_alternatives(found: Sequence[SheetRow]) -> str | None:
    """Trattamenti di righe diverse con lo stesso codice, ognuno con il suo motore (e la sua
    edizione, se cambia): `A [GENX]; B [LEAP]`. Così il trattamento resta legato al motore a
    cui appartiene invece di diventare `A; B` per tutti e due."""
    families = {row.engine_families for row in found}
    editions = {row.edition for row in found}
    labels: set[str] = set()
    for row in found:
        label = row.treatment or "(nessun trattamento)"
        if len(families) > 1:
            label += f" [{', '.join(row.engine_families) or 'nessun motore'}]"
        if len(editions) > 1:
            label += f" (ed. {row.edition or '?'})"
        labels.add(label)
    return _SEPARATOR.join(sorted(labels))


def _sheets(
    rows: Sequence[SheetRow],
    conflicts: set[str],
    outcomes: dict[str, str],
    identical: Counter[str],
    uncertain: Uncertain,
    blocked: Sequence[tuple[str, tuple[int, str]]] = (),
) -> list[dict[str, Any]]:
    best: dict[str, tuple[int, str]] = {}
    for row in rows:
        if row.table_id and row.edition_rank > best.get(row.table_id, (-1, "")):
            best[row.table_id] = row.edition_rank
    fallback: set[str] = set()
    for table, rank in blocked:
        if table and rank > best.get(table, (-1, "")):
            name = f"sp_latest_edition_blocked:{table}"
            conflicts.add(name)
            if table in best:
                fallback.add(table)
            outcomes[name] = (
                "l'edizione più recente è bloccata; nell'indice c'è l'edizione precedente"
                if table in best
                else "l'edizione più recente è bloccata e non ce ne sono altre: tabella assente"
            )
    seen: dict[str, list[SheetRow]] = {}
    older: Counter[str] = Counter()
    for row in rows:
        if not row.code.strip():
            raise ValueError("sp_row_invalid")
        if row.table_id and row.edition_rank < best[row.table_id]:
            conflicts.add(f"sp_older_edition:{row.table_id}")
            older[row.table_id] += 1
            continue
        seen.setdefault(normalize_code(row.code), []).append(row)
    for table, count in older.items():
        outcomes[f"sp_older_edition:{table}"] = (
            f"{count} righe di edizioni precedenti scartate; tenuta l'edizione più recente"
        )
    out: list[dict[str, Any]] = []
    for found in seen.values():
        code = min(row.code.strip() for row in found)
        reasons = uncertain.setdefault(code, set())
        values = {_sheet_value(row) for row in found}
        treatment = _merge(row.treatment for row in found)
        if len(found) > 1 and len(values) == 1:
            identical["sp"] += len(found) - 1
        elif len(values) > 1:
            tables = len({row.table_id for row in found})
            where = "stessa tabella" if tables == 1 else f"{tables} tabelle"
            name = f"sp_duplicate:{code}"
            conflicts.add(name)
            outcomes[name] = (
                f"{len(found)} occorrenze, {len(values)} valori diversi; tenuti tutti, ogni "
                f"trattamento con il suo motore; {where}"
            )
            treatment = _sheet_alternatives(found)
            reasons.add("valori_alternativi")
        if any(row.partial for row in found):
            reasons.add("da_record_parziale")
        if any(row.table_id in fallback for row in found):
            reasons.add("edizione_precedente_per_blocco")
        if not reasons:
            del uncertain[code]
        out.append(
            {
                "code": code,
                "edition": _merge(row.edition for row in found),
                "treatment": treatment,
                "engine_families": sorted(
                    {family for row in found for family in row.engine_families}
                ),
            }
        )
    return sorted(out, key=lambda row: row["code"])


# Unico caso in cui il rapporto parla di incongruenza: i task citati stanno tutti in un
# altro manuale pubblicato, e non in quello indicato dalla fonte.
_DR_PROVEN = "manuale_indicato_contraddetto"
# Motivi per cui il campo `manual` di una DR c'è ma non è affidabile.
_DR_DOUBTFUL = frozenset(
    {
        "manuale_indicato_contraddetto",
        "manuale_indicato_non_pubblicato",
        "task_non_nel_manuale_indicato",
        "manuale_indicato_assente",
    }
)


def _detail(
    row: DrRow,
    reason: str,
    source: str | None,
    all_tasks: Mapping[str, set[str]],
    published: set[str],
    cited_in_text: Mapping[str, list[str]],
) -> dict[str, Any]:
    """Stato di ogni task citato da un DR non collegato: solo codici, nessun testo."""
    mentions = {normalize_code(code): keys for code, keys in cited_in_text.items()}
    tasks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for task in row.tasks:
        name = normalize_code(task)
        if not task.strip() or name in seen:
            continue
        seen.add(name)
        owners = sorted(key for key, codes in all_tasks.items() if name in codes)
        if owners:
            entry: dict[str, Any] = {
                "codice": task.strip(),
                "stato": "task_indicizzato",
                "manuali": owners,
            }
            hidden = [key for key in owners if key not in published]
            if hidden:
                entry["non_pubblicati"] = hidden
        elif name in mentions:
            entry = {"codice": task.strip(), "stato": "citato_nel_testo", "manuali": mentions[name]}
        else:
            entry = {"codice": task.strip(), "stato": "non_trovato", "manuali": []}
        tasks.append(entry)
    out: dict[str, Any] = {
        "serial_number": row.serial_number,
        "conditions": list(row.conditions),
        "motivo": reason,
        "manuale": source,
        "task": tasks,
    }
    if reason == _DR_PROVEN:
        out["incongruenza_dimostrata"] = True
    return out


_TEXT_DASHES = re.compile(r"\s*[\-‐‑‒–—−]\s*")


def _mentions(written: Sequence[_Written], codes: Sequence[str]) -> dict[str, list[str]]:
    """Per ogni codice, i manuali nel cui testo o nelle cui testate compare come parola intera
    (anche dove non apre un task). Spazi intorno ai trattini e maiuscole non contano."""
    if not codes:
        return {}
    texts = {
        item.doc.key: _TEXT_DASHES.sub(
            "-", "\n".join([*item.lines, *item.doc.header_lines])
        ).upper()
        for item in written
    }
    out: dict[str, list[str]] = {}
    for code in codes:
        wanted = re.compile(
            rf"(?<![0-9A-Z]){re.escape(_TEXT_DASHES.sub('-', code).upper())}(?![0-9A-Z])"
        )
        keys = sorted(key for key, text in texts.items() if wanted.search(text))
        if keys:
            out[code] = keys
    return out


def _dr_detail_line(item: Mapping[str, Any]) -> str:
    def where(task: Mapping[str, Any]) -> str:
        keys = ", ".join(f"`{key}`" for key in task["manuali"])
        state = task["stato"]
        if state == "task_indicizzato":
            hidden = task.get("non_pubblicati") or []
            note = f" (non pubblicati: {', '.join(f'`{k}`' for k in hidden)})" if hidden else ""
            return f"`{task['codice']}` task in {keys}{note}"
        if state == "citato_nel_testo":
            return f"`{task['codice']}` citato in {keys}"
        return f"`{task['codice']}` non trovato"

    head = f"`{item['serial_number']}` {item['conditions']}: {item['motivo']}"
    if item.get("manuale"):
        head += f" (manuale della fonte `{item['manuale']}`)"
    if item.get("incongruenza_dimostrata"):
        head += ", incongruenza dimostrata"
    tasks = "; ".join(where(task) for task in item["task"])
    return f"{head}" + (f" — {tasks}" if tasks else "")


def _dr(
    rows: Iterable[DrRow],
    written: Sequence[_Written],
    report: IndexReport,
    uncertain_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    all_tasks = {item.doc.key: {normalize_code(code) for code in item.ranges} for item in written}
    published = {item.doc.key for item in written if item.doc.published}
    partial = {item.doc.key for item in written if item.doc.partial}
    # Un manuale bloccato non si associa da solo: v2 non lo userebbe.
    tasks_of = {key: codes for key, codes in all_tasks.items() if key in published}
    indexed = set().union(*all_tasks.values()) if all_tasks else set()
    unlinked: Counter[str] = Counter()
    cited: dict[str, str] = {}
    out: list[dict[str, Any]] = []
    pending: list[tuple[DrRow, str, str | None]] = []
    for row in rows:
        if not row.serial_number.strip() or not row.procedure.strip():
            raise ValueError("dr_row_invalid")
        wanted = {normalize_code(task) for task in row.tasks if task.strip()}
        for task in row.tasks:
            if task.strip():
                cited.setdefault(normalize_code(task), task.strip())
        manual = row.manual
        before = unlinked.copy()
        if manual is not None:
            if manual not in all_tasks:
                unlinked["manuale_indicato_assente"] += 1
            elif manual not in published:
                unlinked["manuale_indicato_non_pubblicato"] += 1
            elif wanted and not wanted <= all_tasks[manual]:
                if any(wanted <= codes for key, codes in tasks_of.items() if key != manual):
                    # I task stanno in un altro manuale: il collegamento è contraddetto e si
                    # toglie, così v2 non apre il manuale sbagliato come se fosse valido.
                    unlinked["manuale_indicato_contraddetto"] += 1
                    manual = None
                else:
                    # I task non si trovano nell'indice: il manuale della fonte resta.
                    unlinked["task_non_nel_manuale_indicato"] += 1
        elif not wanted:
            unlinked["senza_task"] += 1
        elif not wanted <= indexed:
            unlinked["task_non_nell_indice"] += 1
        else:
            owners = [key for key, codes in tasks_of.items() if wanted <= codes]
            if len(owners) == 1:
                manual = owners[0]
            elif owners:
                unlinked["piu_manuali_possibili"] += 1
            elif any(wanted <= codes for codes in all_tasks.values()):
                unlinked["solo_manuali_non_pubblicati"] += 1
            else:
                unlinked["task_in_manuali_diversi"] += 1
        reasons = {reason for reason in unlinked if unlinked[reason] != before[reason]}
        for reason in sorted(reasons):
            pending.append((row, reason, row.manual))
        reasons &= _DR_DOUBTFUL
        if manual is not None and manual in partial:
            report.dr_linked_partial += 1
            reasons.add("manuale_parziale")
        if row.partial:
            reasons.add("da_record_parziale")
        if reasons:
            uncertain_rows.append(
                {
                    "serial_number": row.serial_number,
                    "conditions": list(row.conditions),
                    "procedure": row.procedure,
                    "reasons": sorted(reasons),
                }
            )
        out.append(
            {
                "serial_number": row.serial_number,
                "conditions": list(row.conditions),
                "procedure": row.procedure,
                "reference": row.reference,
                "manual": manual,
                "tasks": list(row.tasks),
            }
        )
    report.dr_unlinked = dict(sorted(unlinked.items()))
    report.dr_cited_tasks = len(cited)
    report.dr_missing_tasks = sorted(code for name, code in cited.items() if name not in indexed)
    report.dr_cited_in_text = _mentions(written, report.dr_missing_tasks)
    report.dr_unlinked_detail = sorted(
        (
            _detail(row, reason, source, all_tasks, published, report.dr_cited_in_text)
            for row, reason, source in pending
        ),
        key=lambda item: (item["serial_number"], item["conditions"], item["motivo"]),
    )
    return sorted(out, key=lambda r: (r["serial_number"], r["conditions"], r["procedure"]))


def _civil(
    entries: Entries, aliases: Mapping[str, Sequence[str]], rules: TaskRules, report: IndexReport
) -> tuple[dict[str, bytes], dict[str, Any]]:
    written, manifest_rows = _manuals(entries.manuals, aliases, rules, report)
    conflicts: set[str] = set()
    outcomes: dict[str, str] = {}
    identical: Counter[str] = Counter()
    uncertain_tags: Uncertain = {}
    uncertain_sheets: Uncertain = {}
    uncertain_dr: list[dict[str, Any]] = []
    tags = _tags(entries.tags, conflicts, outcomes, identical, uncertain_tags)
    sheets = _sheets(
        entries.sheets,
        conflicts,
        outcomes,
        identical,
        uncertain_sheets,
        entries.blocked_sheet_editions,
    )
    report.identical_duplicates = dict(sorted(identical.items()))
    dr = _dr(entries.dr, written, report, uncertain_dr)
    report.conflicts = sorted(conflicts)
    report.conflict_outcomes = dict(sorted(outcomes.items()))
    report.tags, report.sheets, report.dr = len(tags), len(sheets), len(dr)

    files: dict[str, bytes] = {}
    tasks: list[dict[str, Any]] = []
    for item in written:
        files[item.path] = _text_bytes(item.lines)
        for code, (start, end) in sorted(item.ranges.items(), key=lambda pair: pair[1]):
            if not 1 <= start <= end <= len(item.lines):
                raise ValueError(f"task_range_outside:{item.doc.key}")
            tasks.append(
                {"manual": item.doc.key, "task": code, "line_start": start, "line_end": end}
            )
    files["tasks.json"] = dump_json(tasks)
    files["machine_tags.json"] = dump_json(tags)
    files["process_sheets.json"] = dump_json(sheets)
    files["dr_recommendations.json"] = dump_json(dr)
    files["uncertainty.json"] = dump_json(
        {
            "format": 1,
            "machine_tags": _uncertainty(uncertain_tags),
            "process_sheets": _uncertainty(uncertain_sheets),
            "dr_recommendations": sorted(
                uncertain_dr,
                key=lambda r: (r["serial_number"], r["conditions"], r["procedure"]),
            ),
        }
    )
    return files, {"format": 1, "documents": manifest_rows}


# ---------------------------------------------------------------- EJ200


# Il tipo rilevato dalla lettura (anche se diverso dalla cartella) vale più di nessun tipo.
_TYPE_ORDER = {"confirmed": 0, "from_reading": 1, "unknown": 2}


def _catalog_choice(doc: CatalogDoc) -> tuple[Any, ...]:
    """Tra copie con lo stesso codice e issue: prima la pubblicata, poi la completa, poi quella
    con il tipo confermato, poi con il tipo rilevato dalla lettura, poi senza tipo; infine per
    document_id (solo per avere sempre lo stesso esito)."""
    return (not doc.published, doc.partial, _TYPE_ORDER.get(doc.type_check, 3), doc.document_id)


def _content_hash(doc: CatalogDoc) -> str:
    return hashlib.sha256("\n".join(split_lines(doc.lines)).encode("utf-8")).hexdigest()[:16]


def _ej200(entries: Entries, report: IndexReport) -> tuple[dict[str, bytes], list[dict[str, Any]]]:
    groups: dict[tuple[str, str], list[CatalogDoc]] = {}
    for doc in entries.catalog:
        if not is_safe_name(doc.document_id):
            raise ValueError("document_id")
        if not doc.code.strip() or not doc.kind.strip():
            raise ValueError("catalog_row_invalid")
        groups.setdefault((normalize_code(doc.code), doc.issue or ""), []).append(doc)

    conflicts: set[str] = set()
    outcomes: dict[str, list[str]] = {}
    identical: Counter[str] = Counter()
    kept: list[CatalogDoc] = []
    uncertain: list[dict[str, Any]] = []
    for (_, issue), found in sorted(groups.items()):
        found = sorted(found, key=_catalog_choice)
        chosen = found[0]
        kept.append(chosen)
        if len(found) == 1:
            continue
        differences = [
            label
            for label, values in (
                ("contenuto", {_content_hash(doc) for doc in found}),
                ("tipo", {doc.kind for doc in found}),
                ("pubblicazione", {doc.published for doc in found}),
                ("completezza", {doc.partial for doc in found}),
            )
            if len(values) > 1
        ]
        if not differences:
            identical["catalog"] += len(found) - 1
            continue
        name = f"catalog_duplicate:{chosen.code}"
        conflicts.add(name)
        uncertain.append(
            {
                "code": chosen.code,
                "issue": chosen.issue,
                "document_id": chosen.document_id,
                "reasons": [f"copie_diverse_per_{label}" for label in differences],
            }
        )
        outcomes.setdefault(name, []).append(
            f"issue {issue or 'senza issue'}: {len(found)} documenti, diversi per "
            f"{', '.join(differences)}; tenuto `{chosen.document_id}` (pubblicato, completo, "
            "tipo confermato, poi document_id)"
        )

    files: dict[str, bytes] = {
        "uncertainty.json": dump_json({"format": 1, "catalog": uncertain}),
    }
    rows: list[dict[str, Any]] = []
    for doc in sorted(kept, key=lambda item: (item.code, item.issue or "")):
        lines = split_lines(doc.lines)
        content_hash = _content_hash(doc)
        files[f"text/{doc.document_id}/{content_hash}.md"] = _text_bytes(lines)
        unread = sum(1 for line in lines if UNREAD_PAGE.match(line))
        if unread:
            report.unread_pages[doc.document_id] = unread
        rows.append(
            {
                "code": doc.code,
                "kind": doc.kind,
                "issue": doc.issue,
                "document_id": doc.document_id,
                "content_hash": content_hash,
                "title": doc.title,
                "published": doc.published,
                "partial": doc.partial,
                "references": [ref for ref in doc.references if ref != doc.code],
            }
        )
    report.documents = len(rows)
    report.published_documents = sum(1 for row in rows if row["published"])
    report.partial_documents = sum(1 for row in rows if row["published"] and row["partial"])
    report.conflicts = sorted(conflicts)
    report.conflict_outcomes = {name: "; ".join(parts) for name, parts in sorted(outcomes.items())}
    report.identical_duplicates = dict(identical)
    return files, rows


# ---------------------------------------------------------------- ingresso


_VERSION = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def build_index(
    program: str,
    entries: Entries,
    *,
    version: str,
    aliases: Mapping[str, Sequence[str]] | None = None,
    rules: TaskRules | None = None,
    skipped: Sequence[tuple[str, str]] = (),
) -> KnowledgeIndex:
    """Costruisce e controlla l'indice. Un difetto che farebbe rifiutare la conoscenza a v2 è
    un ValueError con il solo codice del controllo (mai testo dei documenti)."""
    if program not in PROGRAMS:
        raise ValueError(f"program: atteso uno di {', '.join(PROGRAMS)}")
    if not _VERSION.match(version) or version in {".", ".."}:
        raise ValueError("version: solo lettere, cifre, punto, trattino e trattino basso")
    rules = rules or TaskRules()
    report = IndexReport(program=program, version=version, skipped=list(skipped))
    dropped: Counter[str] = Counter(entries.dropped)

    if program == "civil":
        files, manifest = _civil(entries, aliases or {}, rules, report)
        if entries.catalog:
            dropped["not_in_program:catalog"] += len(entries.catalog)
        fingerprint = _fingerprint({**files, "manifest.json": dump_json(manifest)})
        files["manifest.json"] = dump_json({"format": 1, "version": version, **manifest})
    else:
        files, catalog = _ej200(entries, report)
        for name in ("manuals", "tags", "sheets", "dr"):
            if getattr(entries, name):
                dropped[f"not_in_program:{name}"] += len(getattr(entries, name))
        files["catalog.json"] = dump_json(catalog)
        fingerprint = _fingerprint(files)

    report.dropped = dict(sorted(dropped.items()))
    report.corrected = dict(sorted(entries.corrected.items()))
    report.partial_rows = dict(sorted(entries.partial_rows.items()))
    return KnowledgeIndex(program, version, files, fingerprint, report)
