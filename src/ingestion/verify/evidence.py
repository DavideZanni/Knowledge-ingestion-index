"""Prove: i dati dichiarati dal modello contro il testo nativo della stessa pagina.

Produce prove, anomalie e un livello di controllo; è informativo e non cambia da solo l'esito
della pagina. Modulo puro: niente file, niente S3 o modelli, niente log. Lo importano
`cross_read.py`, `readers/visual.py`, `extractors/repair_reader.py` e
`extractors/repair_verify.py`.
"""

import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from ingestion.models import (
    BBox,
    CellRef,
    CheckLevel,
    Contract,
    Evidence,
    EvidenceSource,
    EvidenceStatus,
    EvidenceSubject,
    Independence,
    Location,
    PageSource,
    PageText,
    TableCell,
)
from ingestion.readers.cross_check import extract_tokens, normalize_token

ROW_SEPARATOR = " | "  # tra i valori di una riga di tabella
_EDGE_PUNCT = ".,;:()[]{}\"'!?"  # tolti dai bordi delle parole candidate
_DIGIT_RE = re.compile(r"[0-9]")
_PURE_INT_RE = re.compile(r"[0-9]{4,}")
_DASH_CANON_RE = re.compile(r"[‐–—−]")  # da confermare
_UNIT_SPLIT_RE = re.compile(r"(?<=[0-9])(?=[^\W\d_]|[%°µ])")
_NUMERIC_WORD_RE = re.compile(r"[0-9.,/-]+")

# Unità: riga di tabella ("table", tabella, riga); riga di testo, cornice o barrato (tipo, indice).
RowUnit = tuple[str, int, int]
LineUnit = tuple[str, int]
Unit = RowUnit | LineUnit


class FindingKind(StrEnum):
    token_not_in_proof = "token_not_in_proof"  # token assente dalla prova
    field_misplaced = "field_misplaced"  # dato associato al campo sbagliato
    row_missing = "row_missing"  # riga assente
    layer_disagreement = "layer_disagreement"  # i due livelli di testo non coincidono
    proof_unavailable = "proof_unavailable"  # prova non disponibile
    text_missing = "text_missing"  # valore testuale assente
    unverifiable_value = "unverifiable_value"  # valore non verificabile
    header_misplaced = "header_misplaced"  # intestazione fuori posto


class Claim(Contract):
    subject: EvidenceSubject
    value: str
    field_path: str | None = None
    label: str | None = None


class ModelRow(Contract):
    table_index: int | None = None
    cells: list[str]


class Finding(Contract):
    kind: FindingKind
    page_number: int
    value: str
    field_path: str | None = None
    location: Location | None = None


class PageVerdict(Contract):
    page_number: int
    evidence: list[Evidence]
    findings: list[Finding]
    rows_expected: int
    rows_found: int
    level: CheckLevel


@dataclass
class ProofToken:
    raw: str
    key: str  # chiave canonica
    bbox: BBox | None
    cell: CellRef | None
    row_unit: RowUnit | None = None
    line_unit: LineUnit | None = None
    pdfium: bool = False

    def in_units(self, wanted: frozenset[Unit]) -> bool:
        return any(unit in wanted for unit in (self.row_unit, self.line_unit))


@dataclass
class _LineSlot:
    index: int
    raw: str
    taken: bool = False


@dataclass
class _Row:
    raw: list[str]
    counter: Counter[str]
    first: TableCell | None = None


@dataclass
class _Item:
    raw: str
    key: str
    claim: Claim | None = None
    mode: str = "data"  # "data", "text" oppure "empty"


def extract_candidates(text: str, *, claim: bool = False) -> list[str]:
    """Parole candidate: i token riconosciuti; altrimenti parole con cifre (per il testo
    normale anche con lettere o separatori, oppure almeno quattro cifre di fila)."""
    found: list[str] = []
    for word in re.split(r"\s+", text):
        word = word.strip(_EDGE_PUNCT)
        if word == "":
            continue
        tokens = extract_tokens(word)
        if tokens:
            found.extend(tokens)
            continue
        if not _DIGIT_RE.search(word):
            continue
        if (
            claim
            or any(char.isalpha() for char in word)
            or any(char in "-./" for char in word)
            or _PURE_INT_RE.fullmatch(word)
        ):
            found.extend([word])
    return found


def _center_inside(inner: BBox | None, outer: BBox | None) -> bool:
    if inner is None or outer is None:
        return False
    x = (inner.x0 + inner.x1) / 2
    y = (inner.top + inner.bottom) / 2
    return outer.x0 <= x <= outer.x1 and outer.top <= y <= outer.bottom


def _cell_line_unit(proof: PageText, c: TableCell) -> LineUnit | None:
    return next(
        (
            ("line", index)
            for index, line in enumerate(proof.lines)
            if _center_inside(c.bbox, line.bbox)
        ),
        None,
    )


def _vertical_gap(a: BBox | None, b: BBox | None) -> float | None:
    if a is None or b is None:
        return math.inf
    if a.bottom < b.top or b.bottom < a.top:
        return None
    return abs((a.top + a.bottom) / 2 - (b.top + b.bottom) / 2)


def _row_unit(c: TableCell) -> RowUnit:
    return ("table", c.table_index, c.row)


def _collect_proof_tokens(proof: PageText) -> list[ProofToken]:
    """Occorrenze della prova (le ripetizioni restano): celle legate alla riga di testo più
    vicina, poi le righe non usate, poi cornice e testo barrato."""
    slots: dict[str, list[_LineSlot]] = {}
    for index, line in enumerate(proof.lines):
        for raw in extract_candidates(line.text):
            slots.setdefault(normalize_token(raw), []).append(_LineSlot(index, raw))
    tokens: list[ProofToken] = []
    for c in proof.cells:
        row_unit = _row_unit(c)
        for raw in extract_candidates(c.text):
            key = normalize_token(raw)
            best: _LineSlot | None = None
            best_gap: float | None = None
            for slot in slots.get(key, []):
                if slot.taken:
                    continue
                gap = _vertical_gap(c.bbox, proof.lines[slot.index].bbox)
                if gap is None:
                    continue
                if best_gap is None or gap < best_gap:
                    best, best_gap = slot, gap
            line_unit = None
            if best is not None:
                best.taken = True
                line_unit = ("line", best.index)
            tokens.append(
                ProofToken(
                    raw=raw,
                    key=key,
                    bbox=c.bbox,
                    cell=CellRef(table_index=c.table_index, row=c.row, col=c.col),
                    row_unit=row_unit,
                    line_unit=line_unit or _cell_line_unit(proof, c),
                )
            )
    for key, line_slots in slots.items():
        for slot in line_slots:
            if not slot.taken:
                tokens.append(
                    ProofToken(
                        raw=slot.raw,
                        key=key,
                        bbox=proof.lines[slot.index].bbox,
                        cell=None,
                        line_unit=("line", slot.index),
                    )
                )
    for index, text in enumerate(proof.header_footer):
        for raw in extract_candidates(text):
            key = normalize_token(raw)
            tokens.append(ProofToken(raw, key, None, None, line_unit=("frame", index)))
    for index, span in enumerate(proof.deleted_text):
        for raw in extract_candidates(span.text):
            key = normalize_token(raw)
            tokens.append(ProofToken(raw, key, span.bbox, None, line_unit=("deleted", index)))
    return tokens


def _alt_forms(words: list[str]) -> list[str]:
    """Forme alternative: due o tre parole vicine unite (non tutte solo numeri, almeno una
    cifra); parole divise ai due punti e tra cifra e unità (si tengono le parti con cifre)."""
    forms: list[str] = []
    for size in (2, 3):
        for start in range(len(words) - size + 1):
            window = words[start : start + size]
            if all(_NUMERIC_WORD_RE.fullmatch(word) for word in window):
                continue
            joined = "".join(window)
            if _DIGIT_RE.search(joined):
                forms.append(joined)
    for word in words:
        for part in (*word.split(":"), *_UNIT_SPLIT_RE.split(word)):
            if part and part != word and _DIGIT_RE.search(part):
                forms.append(part)
    return forms


def _collect_alt_tokens(proof: PageText) -> list[ProofToken]:
    tokens: list[ProofToken] = []

    def add(text: str, bbox: BBox | None, cell: CellRef | None, row: Unit | None, line: Unit | None):
        words = [word.strip(_EDGE_PUNCT) for word in text.split()]
        for raw in _alt_forms([word for word in words if word]):
            tokens.append(ProofToken(raw, normalize_token(raw), bbox, cell, row, line))

    for index, line in enumerate(proof.lines):
        add(line.text, line.bbox, None, None, ("line", index))
    for c in proof.cells:
        cell = CellRef(table_index=c.table_index, row=c.row, col=c.col)
        add(c.text, c.bbox, cell, _row_unit(c), _cell_line_unit(proof, c))
    for index, text in enumerate(proof.header_footer):
        add(text, None, None, None, ("frame", index))
    for index, span in enumerate(proof.deleted_text):
        add(span.text, span.bbox, None, None, ("deleted", index))
    return tokens


def _collect_text_units(proof: PageText) -> list[ProofToken]:
    """Unità di testo intere (celle, righe, cornice, barrato) con posizione e unità."""
    units: list[ProofToken] = []
    for c in proof.cells:
        cell = CellRef(table_index=c.table_index, row=c.row, col=c.col)
        units.append(
            ProofToken(c.text, _canon_full(c.text), c.bbox, cell, _row_unit(c), _cell_line_unit(proof, c))
        )
    for index, line in enumerate(proof.lines):
        units.append(
            ProofToken(line.text, _canon_full(line.text), line.bbox, None, line_unit=("line", index))
        )
    for index, text in enumerate(proof.header_footer):
        units.append(ProofToken(text, _canon_full(text), None, None, line_unit=("frame", index)))
    for index, span in enumerate(proof.deleted_text):
        units.append(
            ProofToken(span.text, _canon_full(span.text), span.bbox, None, line_unit=("deleted", index))
        )
    return units


def _canon_text(text: str) -> str:
    text = text.replace(" ", " ").replace(" ", " ")
    return " ".join(text.split()).casefold()


def _canon_full(text: str) -> str:
    return _canon_text(_DASH_CANON_RE.sub("-", text))


def _word_re(key: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(key)}(?!\w)")


def _label_units(proof: PageText, label: str) -> frozenset[Unit]:
    """Unità dove sta l'etichetta: le righe di tabella delle celle che la contengono;
    altrimenti le righe di testo e la cornice che la contengono."""
    pattern = _word_re(_canon_full(label))
    rows = {_row_unit(c) for c in proof.cells if pattern.search(_canon_full(c.text))}
    if rows:
        return frozenset(rows)
    found: set[Unit] = {
        ("line", index)
        for index, line in enumerate(proof.lines)
        if pattern.search(_canon_full(line.text))
    }
    found.update(
        ("frame", index)
        for index, text in enumerate(proof.header_footer)
        if pattern.search(_canon_full(text))
    )
    return frozenset(found)


def _grade(occ: ProofToken | None, model_saw_text: bool) -> tuple[EvidenceSource, Independence]:
    """Fonte: PDFplumber se l'occorrenza non è confermata da PDFium, altrimenti PDFium.
    Indipendenza parziale se il modello ha visto il testo."""
    if occ is not None and not occ.pdfium:
        source = EvidenceSource.text_layer_pdfplumber
    else:
        source = EvidenceSource.text_layer_pdfium
    independence = Independence.partial if model_saw_text else Independence.independent
    return source, independence


def _rows_from_cells(cells: Sequence[TableCell]) -> list[_Row]:
    grouped: dict[tuple[int, int], list[TableCell]] = {}
    for c in cells:
        grouped.setdefault((c.table_index, c.row), []).append(c)
    rows: list[_Row] = []
    for group in grouped.values():
        raw = [token for c in group for token in extract_candidates(c.text)]
        if raw:
            counter = Counter(normalize_token(token) for token in raw)
            rows.append(_Row(raw=raw, counter=counter, first=group[0]))
    return rows


def _rows_from_model_rows(model_rows: Sequence[ModelRow]) -> list[_Row]:
    rows: list[_Row] = []
    for model_row in model_rows:
        raw = [token for text in model_row.cells for token in extract_candidates(text)]
        if raw:
            rows.append(_Row(raw=raw, counter=Counter(normalize_token(token) for token in raw)))
    return rows


def _match_rows(proof_rows: list[_Row], model_rows: list[_Row]) -> dict[int, int]:
    """Abbinamento uno a uno (cammini aumentanti, in ordine): una riga della prova va con una
    riga del modello che contiene tutti i suoi token. Indice prova → indice modello."""
    edges = [
        [j for j, model in enumerate(model_rows) if proof.counter <= model.counter]
        for proof in proof_rows
    ]
    owner: dict[int, int] = {}  # indice modello → indice prova

    def augment(i: int, seen: set[int]) -> bool:
        for j in edges[i]:
            if j in seen:
                continue
            seen.add(j)
            if j not in owner or augment(owner[j], seen):
                owner[j] = i
                return True
        return False

    for i in range(len(proof_rows)):
        augment(i, set())
    return {i: j for j, i in owner.items()}


def _claim_items(c: Claim) -> list[_Item]:
    if not any(char.isalnum() for char in c.value):
        return [_Item(raw=c.value, key="", claim=c, mode="empty")]
    candidates = extract_candidates(c.value, claim=True)
    if candidates:
        return [_Item(raw=raw, key=normalize_token(raw), claim=c) for raw in candidates]
    return [_Item(raw=c.value, key=_canon_full(c.value), claim=c, mode="text")]


def verify_evidence(
    page_number: int,
    proof: PageText,
    model_text: PageText,
    claims: Sequence[Claim],
    *,
    model_saw_text: bool,
    layer_disagreement: Sequence[str] = (),
    model_rows: Sequence[ModelRow] = (),
) -> PageVerdict:
    if proof.source != PageSource.native:
        raise ValueError(f"proof must be native (page {page_number})")
    if model_text.source != PageSource.visual:
        raise ValueError(f"model text must be visual (page {page_number})")
    if proof.page_number != page_number or model_text.page_number != page_number:
        raise ValueError(f"texts must belong to page {page_number}")
    if any(c.subject == EvidenceSubject.table_row for c in claims):
        raise ValueError(f"table_row claims are not allowed (page {page_number})")

    # Prima gli elementi dei claim, poi i token del modello non già coperti.
    items = [item for c in claims for item in _claim_items(c)]
    covered = Counter(item.key for item in items if item.mode == "data")
    model_parts = [
        *(line.text for line in model_text.lines),
        *(c.text for c in model_text.cells),
        *(text for row in model_rows for text in row.cells),
        *model_text.header_footer,
        *(span.text for span in model_text.deleted_text),
    ]
    raw_of: dict[str, str] = {}
    model_keys: Counter[str] = Counter()
    for part in model_parts:
        for raw in extract_candidates(part):
            key = normalize_token(raw)
            raw_of.setdefault(key, raw)
            model_keys[key] += 1
    for key, count in (model_keys - covered).items():
        items.extend(_Item(raw=raw_of[key], key=key) for _ in range(count))

    disagree = {normalize_token(value) for value in layer_disagreement}
    tokens = _collect_proof_tokens(proof)
    for token in tokens:
        token.pdfium = token.key not in disagree
    alternatives = _collect_alt_tokens(proof)
    units = _collect_text_units(proof)
    proof_empty = not proof.lines and not proof.cells
    used: set[int] = set()

    def location(item: _Item, occ: ProofToken | None) -> Location:
        return Location(
            page=page_number,
            bbox=occ.bbox if occ is not None else None,
            cell=occ.cell if occ is not None else None,
            field_path=item.claim.field_path if item.claim is not None else None,
        )

    def evidence(item: _Item, status: EvidenceStatus, occ: ProofToken | None) -> Evidence:
        source, independence = _grade(occ, model_saw_text)
        subject = item.claim.subject if item.claim is not None else EvidenceSubject.token
        return Evidence(
            subject=subject,
            value_original=item.raw,
            value_normalized=item.key,
            status=status,
            source=source,
            independence=independence,
            location=location(item, occ),
        )

    def find(item: _Item, wanted: frozenset[Unit] | None, consume: bool = True) -> ProofToken | None:
        if item.mode == "text":
            pattern = _word_re(item.key)
            for unit in units:
                if (wanted is None or unit.in_units(wanted)) and pattern.search(unit.key):
                    return unit
            return None
        for pool in (tokens, alternatives):
            for occ in pool:
                if occ.key != item.key or id(occ) in used:
                    continue
                if wanted is not None and not occ.in_units(wanted):
                    continue
                if consume:
                    used.add(id(occ))
                return occ
        return None

    def finding(kind: FindingKind, item: _Item, occ: ProofToken | None = None) -> Finding:
        return Finding(
            kind=kind,
            page_number=page_number,
            value=item.raw,
            field_path=item.claim.field_path if item.claim is not None else None,
            location=location(item, occ),
        )

    def absent(item: _Item) -> FindingKind:
        return FindingKind.text_missing if item.mode == "text" else FindingKind.token_not_in_proof

    found_evidence: list[Evidence] = []
    findings: list[Finding] = []
    for item in items:
        if item.mode == "empty":
            found_evidence.append(evidence(item, EvidenceStatus.unverified, None))
            findings.append(finding(FindingKind.unverifiable_value, item))

    labelled = [i for i in items if i.mode != "empty" and i.claim is not None and i.claim.label]
    others = [i for i in items if i.mode != "empty" and not (i.claim is not None and i.claim.label)]
    for item in labelled:
        assert item.claim is not None and item.claim.label is not None
        wanted = _label_units(proof, item.claim.label)
        if not wanted:
            occ = find(item, None, consume=False)
            kind = FindingKind.field_misplaced if occ is not None else absent(item)
            found_evidence.append(evidence(item, EvidenceStatus.unverified, occ))
            findings.append(finding(kind, item, occ))
            continue
        occ = find(item, wanted)
        if occ is not None:
            found_evidence.append(evidence(item, EvidenceStatus.verified, occ))
            continue
        elsewhere = find(item, None, consume=False)
        kind = FindingKind.field_misplaced if elsewhere is not None else absent(item)
        found_evidence.append(evidence(item, EvidenceStatus.unverified, elsewhere))
        findings.append(finding(kind, item, elsewhere))
    for item in others:
        occ = find(item, None)
        if occ is not None:
            found_evidence.append(evidence(item, EvidenceStatus.verified, occ))
        else:
            found_evidence.append(evidence(item, EvidenceStatus.unverified, None))
            findings.append(finding(absent(item), item))

    rows_expected = rows_found = 0
    if proof_empty:
        found_evidence = [
            e.model_copy(update={"status": EvidenceStatus.unverified}) for e in found_evidence
        ]
        findings = [f for f in findings if f.kind == FindingKind.unverifiable_value]
        if items:
            findings.append(
                Finding(kind=FindingKind.proof_unavailable, page_number=page_number, value="")
            )
    else:
        proof_rows = _rows_from_cells(proof.cells)
        model_all = _rows_from_cells(model_text.cells) + _rows_from_model_rows(model_rows)
        match = _match_rows(proof_rows, model_all)
        rows_expected, rows_found = len(proof_rows), len(match)
        leftover: Counter[str] = Counter()
        for j, row in enumerate(model_all):
            if j not in match.values():
                leftover += row.counter
        source, independence = _grade(None, model_saw_text)
        for i, row in enumerate(proof_rows):
            first = row.first
            cell = (
                CellRef(table_index=first.table_index, row=first.row, col=first.col)
                if first is not None
                else None
            )
            where = Location(
                page=page_number,
                bbox=first.bbox if first is not None else None,
                cell=cell,
                field_path=None,
            )
            value = ROW_SEPARATOR.join(row.raw)
            found_evidence.append(
                Evidence(
                    subject=EvidenceSubject.table_row,
                    value_original=value,
                    value_normalized=ROW_SEPARATOR.join(sorted(row.counter.elements())),
                    status=EvidenceStatus.verified if i in match else EvidenceStatus.unverified,
                    source=source,
                    independence=independence,
                    location=where,
                )
            )
            if i in match:
                continue
            # Dati finiti in altre righe del modello, oppure riga mancante.
            kind = FindingKind.field_misplaced if row.counter <= leftover else FindingKind.row_missing
            findings.append(
                Finding(kind=kind, page_number=page_number, value=value, location=where)
            )

    for value in layer_disagreement:
        findings.append(
            Finding(kind=FindingKind.layer_disagreement, page_number=page_number, value=value)
        )
    return PageVerdict(
        page_number=page_number,
        evidence=found_evidence,
        findings=findings,
        rows_expected=rows_expected,
        rows_found=rows_found,
        level=CheckLevel.needs_review if findings else CheckLevel.ok,
    )


__all__ = ["Claim", "Finding", "FindingKind", "ModelRow", "PageVerdict", "verify_evidence"]
