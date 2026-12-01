"""Contratti condivisi v0 di ingestion_v2 (spec I01 §2). Provvisori (P-2): cambiarli richiede una
decisione registrata e un'analisi d'impatto."""

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Discriminator, Field, Tag, model_validator

# --- Enumerazioni ---


class Program(StrEnum):
    civil = "civil"
    ej200 = "ej200"


class DocType(StrEnum):
    SPM = "SPM"
    RM = "RM"
    DR = "DR"
    DR_PROC = "DR_PROC"
    SP = "SP"
    TM = "TM"
    RDR = "RDR"
    RN = "RN"
    RI = "RI"


class Family(StrEnum):
    GENX = "GENX"
    LEAP = "LEAP"
    EJ200 = "EJ200"


class FamilySource(StrEnum):
    name = "name"
    text = "text"


class VersionKind(StrEnum):
    chapter = "chapter"
    revision = "revision"
    date = "date"
    edition_date = "edition_date"
    issue = "issue"


class GlyphHealth(StrEnum):
    ok = "ok"
    degraded = "degraded"
    broken = "broken"


class PageSource(StrEnum):
    native = "native"
    visual = "visual"


class PageOutcome(StrEnum):
    native = "native"
    visual = "visual"
    needs_review = "needs_review"
    failed = "failed"
    corrected = "corrected"
    cross_checked = "cross_checked"


class EvidenceSubject(StrEnum):
    token = "token"
    field = "field"
    table_row = "table_row"


class EvidenceStatus(StrEnum):
    verified = "verified"
    unverified = "unverified"
    not_required = "not_required"


class EvidenceSource(StrEnum):
    text_layer_pdfium = "text_layer_pdfium"
    text_layer_pdfplumber = "text_layer_pdfplumber"
    ocr = "ocr"
    second_model_reading = "second_model_reading"
    human = "human"


class Independence(StrEnum):
    independent = "independent"
    partial = "partial"
    same_source = "same_source"


class CheckLevel(StrEnum):
    ok = "ok"
    warning = "warning"
    needs_review = "needs_review"
    block = "block"


class RecordStatus(StrEnum):
    ok = "ok"
    needs_review = "needs_review"
    blocked = "blocked"


class FileStatus(StrEnum):
    ok = "ok"
    needs_review = "needs_review"
    blocked = "blocked"
    rejected = "rejected"
    failed_technical = "failed_technical"
    failed_bug = "failed_bug"


class ReasonLevel(StrEnum):
    file = "file"
    page = "page"
    check = "check"


class RunStatus(StrEnum):
    completed = "completed"
    completed_with_issues = "completed_with_issues"


class ReasonCode(StrEnum):
    unknown_folder = "unknown_folder"
    in_subfolder = "in_subfolder"
    unsupported_extension = "unsupported_extension"
    unparsable_name = "unparsable_name"
    unparsable_version = "unparsable_version"
    missing_version = "missing_version"
    type_not_supported = "type_not_supported"
    unreadable_pdf = "unreadable_pdf"
    no_pages = "no_pages"
    no_text = "no_text"
    pages_failed = "pages_failed"
    reader_unavailable = "reader_unavailable"
    store_record_invalid = "store_record_invalid"
    store_write_failed = "store_write_failed"
    unexpected_error = "unexpected_error"
    store_conflict = "store_conflict"
    page_missing = "page_missing"
    native_failed = "native_failed"
    visual_reading_unavailable = "visual_reading_unavailable"
    family_unknown = "family_unknown"
    evidence_not_required = "evidence_not_required"
    duplicate_content = "duplicate_content"
    model_unavailable = "model_unavailable"
    model_request_rejected = "model_request_rejected"
    model_refused = "model_refused"
    schema_invalid = "schema_invalid"
    fidelity_check_failed = "fidelity_check_failed"
    decision_missing = "decision_missing"
    conversion_required = "conversion_required"
    unreadable_document = "unreadable_document"
    unsupported_table_id = "unsupported_table_id"
    no_decision_section = "no_decision_section"
    anchors_not_found = "anchors_not_found"
    decision_blocks_inconsistent = "decision_blocks_inconsistent"
    edition_mismatch = "edition_mismatch"
    independent_proof_missing = "independent_proof_missing"
    message_invalid = "message_invalid"
    source_unavailable = "source_unavailable"
    dead_lettered = "dead_lettered"
    inventory_incomplete = "inventory_incomplete"
    queue_unavailable = "queue_unavailable"


# Le due letture dello strato di testo vengono dallo stesso file: non sono indipendenti.
INDEPENDENCE_FOR_TEXT_LAYER: dict[EvidenceSource, Independence] = {
    EvidenceSource.text_layer_pdfium: Independence.same_source,
    EvidenceSource.text_layer_pdfplumber: Independence.same_source,
}


# --- Base dei contratti ---


class Contract(BaseModel):
    """Base di tutti i contratti: immutabili e senza campi non dichiarati."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ReasonInfo(Contract):
    level: ReasonLevel
    status: FileStatus | None
    message: str
    action: str | None


class ReasonView(Contract):
    code: ReasonCode
    message: str
    action: str | None


# --- Catalogo dei motivi ---
# Testi da confermare con le catture (confronto riga per riga): qui scritti dalla descrizione.

_R = ReasonCode
_F, _P, _C = ReasonLevel.file, ReasonLevel.page, ReasonLevel.check
_REJ = FileStatus.rejected
_BLK = FileStatus.blocked
_REVIEW = FileStatus.needs_review
_TECH = FileStatus.failed_technical
_BUG = FileStatus.failed_bug
_RENAME = "Rinomina il file secondo la convenzione e ricaricalo nella cartella giusta."  # fine da confermare

REASONS: dict[ReasonCode, ReasonInfo] = {
    _R.unknown_folder: ReasonInfo(
        level=_F,
        status=_REJ,
        message="Il file è in una cartella non prevista.",
        action="Spostare il file nella cartella del suo tipo e ricaricarlo.",
    ),
    _R.in_subfolder: ReasonInfo(
        level=_F,
        status=_REJ,
        message="Il file è in una sottocartella.",
        action="Spostare il file direttamente nella cartella del suo tipo.",
    ),
    _R.unsupported_extension: ReasonInfo(
        level=_F,
        status=_REJ,
        message="Formato del file non gestito.",
        action="Convertire il file in un formato gestito e ricaricarlo.",
    ),
    _R.unparsable_name: ReasonInfo(
        level=_F, status=_REJ, message="Nome del file non interpretabile.", action=_RENAME
    ),
    _R.unparsable_version: ReasonInfo(
        level=_F, status=_REJ, message="Versione nel nome non interpretabile.", action=_RENAME
    ),
    _R.missing_version: ReasonInfo(
        level=_F, status=_REJ, message="Versione mancante nel nome.", action=_RENAME
    ),
    _R.type_not_supported: ReasonInfo(
        level=_F, status=_REJ, message="Tipo di documento non supportato.", action=None
    ),
    _R.unreadable_pdf: ReasonInfo(
        level=_F,
        status=_REJ,
        message="PDF non leggibile.",
        action="Controlla il file all'origine e ricaricane una copia integra.",
    ),
    _R.no_pages: ReasonInfo(
        level=_F,
        status=_REJ,
        message="Il PDF non ha pagine.",
        action="Controllare il file e ricaricarlo.",
    ),
    _R.no_text: ReasonInfo(
        level=_C,
        status=_BLK,
        message="Nessuna pagina ha testo leggibile.",
        action="Verificare il documento.",
    ),
    _R.pages_failed: ReasonInfo(
        level=_F,
        status=_BLK,
        message="Lettura incompleta: alcune pagine non sono state lette.",
        action="Controllare le pagine indicate.",
    ),
    _R.reader_unavailable: ReasonInfo(
        level=_F,
        status=_TECH,
        message="Lettore non disponibile.",
        action="Riprovare.",
    ),
    _R.store_record_invalid: ReasonInfo(
        level=_F,
        status=_TECH,
        message="Il record già salvato non è valido.",
        action="Segnalare il problema senza sovrascrivere il record.",
    ),
    _R.store_write_failed: ReasonInfo(
        level=_F,
        status=_TECH,
        message="Salvataggio del record non riuscito.",
        action="Riprovare.",
    ),
    _R.unexpected_error: ReasonInfo(
        level=_F,
        status=_BUG,
        message="Errore imprevisto durante l'elaborazione.",  # fine da confermare
        action="Segnalare il problema.",
    ),
    _R.store_conflict: ReasonInfo(
        level=_F,
        status=_BUG,
        message="Esiste già un record diverso con la stessa chiave.",
        action="Segnalare il problema; il record esistente resta com'è.",
    ),
    _R.page_missing: ReasonInfo(level=_P, status=None, message="Pagina mancante.", action=None),
    _R.native_failed: ReasonInfo(
        level=_P, status=None, message="Lettura nativa della pagina non riuscita.", action=None
    ),
    _R.visual_reading_unavailable: ReasonInfo(
        level=_P, status=None, message="Lettura visiva non disponibile.", action=None
    ),
    _R.family_unknown: ReasonInfo(
        level=_C,
        status=None,
        message="Famiglia non riconosciuta.",
        action="Verificare a mano.",
    ),
    _R.evidence_not_required: ReasonInfo(
        level=_C, status=None, message="Prova non necessaria.", action=None
    ),
    _R.duplicate_content: ReasonInfo(
        level=_F,
        status=None,
        message="Contenuto già registrato con un altro nome.",
        action=None,
    ),
    _R.model_unavailable: ReasonInfo(
        level=_F,
        status=_TECH,
        message="Servizio del modello non disponibile.",
        action="Riprovare o segnalare.",
    ),
    _R.model_request_rejected: ReasonInfo(
        level=_F,
        status=_TECH,
        message="Richiesta al modello rifiutata.",
        action="Riprovare o segnalare.",
    ),
    _R.model_refused: ReasonInfo(
        level=_P, status=None, message="Il modello ha rifiutato di leggere la pagina.", action=None
    ),
    _R.schema_invalid: ReasonInfo(
        level=_F,
        status=_BLK,
        message="Risultato di pagina non valido.",
        action="Controllare il documento.",
    ),
    _R.fidelity_check_failed: ReasonInfo(
        level=_C,
        status=None,
        message="Fedeltà della trascrizione non confermata.",
        action="Verificare a mano.",
    ),
    _R.decision_missing: ReasonInfo(
        level=_C, status=None, message="Decisione assente.", action="Verificare a mano."
    ),
    _R.conversion_required: ReasonInfo(
        level=_F,
        status=_REVIEW,
        message="Formato da convertire.",
        action="Convertire il file e verificare a mano.",
    ),
    _R.unreadable_document: ReasonInfo(
        level=_F,
        status=_REJ,
        message="Documento non valido.",
        action="Controllare il file.",
    ),
    _R.unsupported_table_id: ReasonInfo(
        level=_F,
        status=_REJ,
        message="Identificativo della tabella non supportato.",
        action=_RENAME,
    ),
    _R.no_decision_section: ReasonInfo(
        level=_F,
        status=_REVIEW,
        message="Sezione Decision assente.",
        action="Verificare a mano.",
    ),
    _R.anchors_not_found: ReasonInfo(
        level=_C, status=None, message="Ancore non trovate.", action="Verificare a mano."
    ),
    _R.decision_blocks_inconsistent: ReasonInfo(
        level=_C,
        status=None,
        message="Blocchi della decisione incoerenti.",
        action="Verificare a mano.",
    ),
    _R.edition_mismatch: ReasonInfo(
        level=_C, status=None, message="Edizione discordante.", action="Verificare a mano."
    ),
    _R.independent_proof_missing: ReasonInfo(
        level=_C,
        status=None,
        message="Manca una prova indipendente.",
        action="Verificare a mano.",
    ),
    _R.message_invalid: ReasonInfo(
        level=_F,
        status=_TECH,
        message="Messaggio non interpretabile.",
        action="Segnalare il problema.",
    ),
    _R.source_unavailable: ReasonInfo(
        level=_F,
        status=_TECH,
        message="Sorgente non leggibile.",
        action="Verificare la sorgente e riprovare.",
    ),
    _R.dead_lettered: ReasonInfo(
        level=_F,
        status=_TECH,
        message="Tentativi esauriti.",
        action="Segnalare il problema.",
    ),
    _R.inventory_incomplete: ReasonInfo(
        level=_C,
        status=None,
        message="Inventario interrotto.",
        action="Ripetere la riconciliazione; i file non verificati non vanno considerati assenti.",
    ),
    _R.queue_unavailable: ReasonInfo(
        level=_F,
        status=_TECH,
        message="Coda non disponibile.",
        action="Verificare la coda e riprovare.",
    ),
}


def reason_view(code: ReasonCode) -> ReasonView:
    """Messaggio e azione di un motivo. Un codice fuori catalogo solleva `KeyError`."""
    info = REASONS[code]
    return ReasonView(code=code, message=info.message, action=info.action)


# --- Sorgente e identità del documento ---


class SourceFile(Contract):
    key: str
    data: bytes = Field(repr=False)
    source_version_id: str | None = None
    source_etag: str | None = None


class SourceRef(Contract):
    program: Program
    key: str
    size_bytes: int = Field(ge=0)
    sha256: str
    source_version_id: str | None = None
    source_etag: str | None = None


class VersionRef(Contract):
    kind: VersionKind
    label: str
    ordinal: tuple[int, ...]


class DocumentRef(Contract):
    doc_type: DocType
    doc_code: str
    scope: str | None
    version: VersionRef
    family: Family | None
    family_source: FamilySource | None
    source: SourceRef

    @property
    def document_key(self) -> str:
        """`tipo|codice|ambito` (ambito vuoto se manca)."""
        return f"{self.doc_type}|{self.doc_code}|{self.scope or ''}"


class Rejection(Contract):
    key: str
    reason: ReasonCode
    details: dict[str, str] = Field(default_factory=dict)


# --- Pagine e testo ---


class BBox(Contract):
    x0: float
    top: float
    x1: float
    bottom: float

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.x0 > self.x1 or self.top > self.bottom:
            raise ValueError("bbox requires x0 <= x1 and top <= bottom")
        return self


class TextLine(Contract):
    text: str
    bbox: BBox | None


class TextSpan(Contract):
    text: str
    page_number: int = Field(ge=1)
    bbox: BBox | None


class TableCell(Contract):
    table_index: int = Field(ge=0)
    row: int = Field(ge=0)
    col: int = Field(ge=0)
    text: str
    bbox: BBox | None


class StepVersion(Contract):
    name: str
    version: str


class PageProfile(Contract):
    page_number: int = Field(ge=1)
    has_text: bool
    glyph_health: GlyphHealth
    image_cover: float = Field(ge=0, le=1)
    vector_text: bool
    ruled_tables: int = Field(ge=0)
    rotation: Literal[0, 90, 180, 270]
    repeated_lines: list[str] = Field(default_factory=list)


# --- Pagine lette ---


class PageText(Contract):
    page_number: int = Field(ge=1)
    source: PageSource
    reader: StepVersion
    lines: list[TextLine] = Field(default_factory=list)
    cells: list[TableCell] = Field(default_factory=list)
    header_footer: list[str] = Field(default_factory=list)
    deleted_text: list[TextSpan] = Field(default_factory=list)
    changed_in_issue: list[TextSpan] = Field(default_factory=list)
    model: str | None = None
    prompt_version: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        for span in (*self.deleted_text, *self.changed_in_issue):
            if span.page_number != self.page_number:
                raise ValueError("every span must belong to the page")
        if self.source != PageSource.visual and (
            self.model is not None or self.prompt_version is not None
        ):
            raise ValueError("model and prompt_version are allowed only for visual pages")
        return self


class PageResult(Contract):
    page_number: int = Field(ge=1)
    outcome: PageOutcome
    reasons: list[ReasonCode] = Field(default_factory=list)
    text: PageText | None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.outcome in (PageOutcome.failed, PageOutcome.needs_review) and not self.reasons:
            raise ValueError("outcome " + self.outcome + " requires at least one reason")
        if self.text is not None and self.text.page_number != self.page_number:
            raise ValueError("text must belong to the page")
        return self


class PipelineVersion(Contract):
    reader: StepVersion
    extractor: StepVersion
    checks: StepVersion
    model: str | None = None
    prompt_version: str | None = None

    @property
    def fingerprint(self) -> str:
        """Impronta corta (12 caratteri) della versione della pipeline."""
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


# --- Estrazioni per tipo ---

MANUAL_TYPES = (DocType.RM, DocType.SPM)


class ManualExtraction(Contract):
    doc_type: DocType
    pages: list[PageResult]
    task_codes: dict[str, list[int]]
    extractor: StepVersion
    model: None = None
    prompt_version: None = None

    @model_validator(mode="after")
    def _manual_type(self) -> Self:
        if self.doc_type not in MANUAL_TYPES:
            raise ValueError("ManualExtraction is only for SPM and RM")
        return self


class CellRef(Contract):
    table_index: int = Field(ge=0)
    row: int = Field(ge=0)
    col: int = Field(ge=0)


class RowStatus(StrEnum):
    ok = "ok"
    needs_review = "needs_review"
    annullata = "annullata"


class DrDecision(StrEnum):
    reject = "reject"
    accept_as_is = "accept_as_is"
    repair = "repair"


class DrHeader(Contract):
    engine_model: str | None
    part: str | None
    ata: str | None
    serials: list[str]


class DrRecommendation(Contract):
    serial: str | None
    serial_original: str | None
    condition_no: int | None
    condition_quote: str
    decision: DrDecision | None
    decision_source: Literal["keyword", "model", "none"]
    decision_quote: str | None
    task_refs: list[str]
    page: int = Field(ge=1)

    @model_validator(mode="after")
    def _decision_source_consistent(self) -> Self:
        if (self.decision is None) != (self.decision_source == "none"):
            raise ValueError("decision is None exactly when decision_source is 'none'")
        return self


class DrAttachment(Contract):
    cited: str
    cited_page: int = Field(ge=1)


class DrDoc(Contract):
    doc_type: Literal[DocType.DR] = DocType.DR
    pages: list[PageResult]
    header: DrHeader
    recommendations: list[DrRecommendation]
    attachments: list[DrAttachment]
    extractor_version: str
    model: str
    prompt_version: str


class ProcedureSection(Contract):
    title: str | None
    kind: Literal["section", "warning", "caution", "note"]
    paragraphs: list[str]


class ProcedureTable(Contract):
    section_index: int = Field(ge=0)
    rows: list[list[str]]


class ProcedureFigure(Contract):
    index: int = Field(ge=0)
    format: str
    size_bytes: int = Field(ge=0)
    sha256: str
    after_paragraph: int = Field(ge=0)


class ProcedureDoc(Contract):
    """Le pagine corrispondono alle sezioni e sono attese con testo nativo."""

    doc_type: Literal[DocType.DR_PROC] = DocType.DR_PROC
    pages: list[PageResult]
    sections: list[ProcedureSection]
    tables: list[ProcedureTable]
    figures: list[ProcedureFigure]
    extractor_version: str
    legacy_format: str | None = None
    legacy_incomplete: bool = False


class SpRow(Contract):
    scheda: str | None
    trattamento: str | None
    genx: str | None
    leap: str | None
    page: int = Field(ge=1)
    row_index: int = Field(ge=0)
    status: RowStatus
    cells: list[CellRef]


def _check_row_counters(owner: Any, statuses: list[RowStatus]) -> None:
    """I contatori di `owner` devono tornare con gli stati delle righe."""
    counted = {
        "rows_ok": sum(status == RowStatus.ok for status in statuses),
        "rows_review": sum(status == RowStatus.needs_review for status in statuses),
        "rows_cancelled": sum(status == RowStatus.annullata for status in statuses),
    }
    for name, value in counted.items():
        if getattr(owner, name) != value:
            raise ValueError(name + " does not match the rows")
    if owner.rows_total != sum(counted.values()):
        raise ValueError("rows_total must equal rows_ok + rows_review + rows_cancelled")


class SpExtraction(Contract):
    doc_type: Literal[DocType.SP] = DocType.SP
    table_id: str = Field(min_length=1)
    edition: str | None
    edition_content: str | None
    pages: list[PageResult]
    rows: list[SpRow]
    rows_total: int = Field(ge=0)
    rows_ok: int = Field(ge=0)
    rows_review: int = Field(ge=0)
    rows_cancelled: int = Field(ge=0)
    extractor_version: str
    model: str | None
    prompt_version: str | None

    @model_validator(mode="after")
    def _counters(self) -> Self:
        _check_row_counters(self, [row.status for row in self.rows])
        return self


class TmPlate(Contract):
    plate: str | None
    functions: list[str]
    page: int = Field(ge=1)
    row_index: int = Field(ge=0)
    status: RowStatus
    cells: list[CellRef] = Field(default_factory=list)


class TmExtraction(Contract):
    doc_type: Literal[DocType.TM] = DocType.TM
    date: str | None
    pages: list[PageResult]
    plates: list[TmPlate]
    rows_total: int = Field(ge=0)
    rows_ok: int = Field(ge=0)
    rows_review: int = Field(ge=0)
    rows_cancelled: int = Field(ge=0)
    extractor_version: str
    model: str | None
    prompt_version: str | None

    @model_validator(mode="after")
    def _counters(self) -> Self:
        _check_row_counters(self, [plate.status for plate in self.plates])
        return self


class RdrTemplate(StrEnum):
    old = "old"
    new = "new"
    unknown = "unknown"


class RdrDetectedType(StrEnum):
    rdr = "RDR"  # sul PC il codice del tipo previsto (Copilot lo nasconde)
    other = "other"


class RdrSection(StrEnum):
    decision = "decision"
    description = "description"


class DecisionTextSource(StrEnum):
    anchors = "anchors"
    none = "none"
    human = "human"


class RdrSectionPage(Contract):
    page: int = Field(ge=1)
    section: RdrSection
    counter_index: int | None
    counter_total: int | None


class RdrFigure(Contract):
    page: int = Field(ge=1)
    index: int = Field(ge=0)
    bbox: tuple[float, float, float, float]
    parts: int = Field(ge=0)
    rendered: bool


class RdrExtraction(Contract):
    doc_type: Literal[DocType.RDR] = DocType.RDR
    template: RdrTemplate
    detected_type: RdrDetectedType
    sections: list[RdrSectionPage]
    decision_pages: list[int]
    decision_text: str | None
    decision_source: DecisionTextSource
    rdr_no: str | None
    rdr_base: str | None
    issue_no: str | None
    part_no: str | None
    serial_no: str | None
    marked: Literal["yes", "no"] | None
    figures: list[RdrFigure]
    pages: list[PageResult]
    extractor_version: str
    model: str | None
    prompt_version: str | None

    @model_validator(mode="after")
    def _decision_source_consistent(self) -> Self:
        has_text = self.decision_text is not None
        needs_text = self.decision_source in (DecisionTextSource.anchors, DecisionTextSource.human)
        if has_text != needs_text:
            raise ValueError("RdrExtraction: testo della decisione e fonte non coincidono")
        return self


def _extraction_tag(value: Any) -> str:
    """Etichetta del tipo di estrazione: «manual» per i due tipi di manuale."""
    doc_type = value.get("doc_type") if isinstance(value, dict) else getattr(value, "doc_type", None)
    if doc_type in MANUAL_TYPES:
        return "manual"
    return str(doc_type)


# RN e RI non sono qui: fuori dal perimetro di questo contratto (vedi documents.py).
Extraction = Annotated[
    Annotated[ManualExtraction, Tag("manual")]
    | Annotated[DrDoc, Tag(DocType.DR.value)]
    | Annotated[ProcedureDoc, Tag(DocType.DR_PROC.value)]
    | Annotated[SpExtraction, Tag(DocType.SP.value)]
    | Annotated[TmExtraction, Tag(DocType.TM.value)]
    | Annotated[RdrExtraction, Tag(DocType.RDR.value)],
    Discriminator(_extraction_tag),
]


# --- Prove, controlli e record ---


class Location(Contract):
    page: int = Field(ge=1)
    bbox: BBox | None
    cell: CellRef | None
    field_path: str | None


class Evidence(Contract):
    subject: EvidenceSubject
    value_original: str
    value_normalized: str
    status: EvidenceStatus
    source: EvidenceSource
    independence: Independence
    location: Location


class CheckResult(Contract):
    name: str
    level: CheckLevel
    reason: ReasonCode | None
    pages: list[int] = Field(default_factory=list)


class ExtractionRecord(Contract):
    schema_version: Literal["0"] = "0"
    record_key: str
    document: DocumentRef
    pipeline: PipelineVersion
    extraction: Extraction
    evidence: list[Evidence]
    checks: list[CheckResult]
    status: RecordStatus
    complete: bool
    reasons: list[ReasonCode]


# --- Esiti del giro ---


class FileOutcome(Contract):
    key: str
    status: FileStatus
    sha256: str | None = None
    document_key: str | None = None
    version: str | None = None
    record_key: str | None = None
    duplicate_of: str | None = None
    error_type: str | None = None
    model: str | None = None
    reasons: list[ReasonCode] = Field(default_factory=list)
    pages_failed: list[int] = Field(default_factory=list)
    pages_review: list[int] = Field(default_factory=list)
    reused: bool = False
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    seconds: float | None = Field(default=None, ge=0)


class RunReport(Contract):
    schema_version: Literal["0"] = "0"
    run_id: str
    program: Program
    started_at: datetime
    finished_at: datetime
    pipeline: PipelineVersion | None
    total_inputs: int = Field(ge=0)
    counts: dict[FileStatus, int]
    files: list[FileOutcome]
    status: RunStatus


# --- Errori ---


class UnreadableDocument(Exception):
    pass


class ReaderTemporaryError(Exception):
    pass


class PageReadError(Exception):
    pass


class StoreConflictError(Exception):
    pass


class StoreRecordInvalidError(Exception):
    pass


class ReportInvariantError(Exception):
    pass


# --- Protocolli dei lettori ---


class ReaderSession(Protocol):
    page_count: int

    def analyze_pages(self) -> list[PageProfile]: ...

    def read_native(self, page_number: int) -> PageText: ...

    def __enter__(self) -> Self: ...

    def __exit__(self, *exc: object) -> None: ...


class DocumentReader(Protocol):
    name: str
    version: str

    def open(self, data: bytes) -> ReaderSession: ...
