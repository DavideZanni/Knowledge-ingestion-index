"""Voci dell'indice, indipendenti da come sono state estratte.

Chi integra (la pipeline di ingestion, oppure `sources.py` per una cartella di file) converte
i propri record in queste voci; `build.py` le trasforma nei file letti da cycle-validation-v2.
Le voci non portano mai motivi in forma di testo libero: `Entries.dropped` conta i motivi
per codice (`dr_row_no_serial`, ...), così report e log non contengono testo dei documenti.
"""

import re
from collections import Counter
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ManualDoc:
    """Manuale civile (SPM, RM) o procedura DR: testo a righe con i marcatori di pagina."""

    key: str
    lines: tuple[str, ...]
    code: str | None = None
    version: str | None = None
    title: str = ""
    kind: str | None = None
    published: bool = True
    partial: bool = False
    aliases: tuple[str, ...] = ()
    # Testate e piè di pagina estratti a parte: servono solo a confermare il codice del
    # documento (LEAP) e non entrano nel testo scritto.
    header_lines: tuple[str, ...] = ()


@dataclass(frozen=True)
class TagRow:
    tag: str
    function: str | None = None
    # Da un record `needs_review`: finisce in uncertainty.json, non in machine_tags.json.
    partial: bool = False


@dataclass(frozen=True)
class SheetRow:
    """Riga di una tabella SP. `table_id` e `edition_rank` servono solo a tenere l'edizione
    più recente di ogni tabella: non finiscono nel file scritto."""

    code: str
    edition: str | None = None
    treatment: str | None = None
    engine_families: tuple[str, ...] = ()
    table_id: str = ""
    edition_rank: tuple[int, str] = (0, "")
    partial: bool = False


@dataclass(frozen=True)
class DrRow:
    serial_number: str
    conditions: tuple[int, ...]
    procedure: str
    reference: str | None = None
    tasks: tuple[str, ...] = ()
    # Vuoto = lo deduce build_index dai task (solo se stanno tutti in un solo manuale).
    manual: str | None = None
    partial: bool = False


@dataclass(frozen=True)
class CatalogDoc:
    """Pubblicazione EJ200 (RN, EF, RDR): una voce del catalogo e il suo testo."""

    code: str
    kind: str
    document_id: str
    lines: tuple[str, ...]
    issue: str | None = None
    title: str = ""
    published: bool = True
    partial: bool = False
    references: tuple[str, ...] = ()
    # Come è noto il tipo: `confirmed` (lettura e cartella d'accordo), `unknown` (la lettura
    # non lo dice), `from_reading` (la cartella diceva un altro tipo). Serve a scegliere tra
    # copie con lo stesso codice e issue; non finisce nel file scritto.
    type_check: str = "confirmed"


@dataclass
class Entries:
    manuals: list[ManualDoc] = field(default_factory=list)
    tags: list[TagRow] = field(default_factory=list)
    sheets: list[SheetRow] = field(default_factory=list)
    dr: list[DrRow] = field(default_factory=list)
    catalog: list[CatalogDoc] = field(default_factory=list)
    dropped: Counter[str] = field(default_factory=Counter)
    # Correzioni automatiche fatte in lettura (es. tipo preso dalla lettura e non dalla
    # cartella), per codice: le voci restano nell'indice.
    corrected: Counter[str] = field(default_factory=Counter)
    # Righe TM/SP/DR entrate da record `needs_review`: nei file non si distinguono (il formato
    # di v2 non ha il campo), quindi si contano qui per tipo.
    partial_rows: Counter[str] = field(default_factory=Counter)
    # Edizioni SP bloccate: (tabella, ordine dell'edizione). Servono a dire quando l'edizione
    # più recente di una tabella è bloccata e l'indice usa una precedente.
    blocked_sheet_editions: list[tuple[str, tuple[int, str]]] = field(default_factory=list)

    def extend(self, other: "Entries") -> None:
        self.manuals.extend(other.manuals)
        self.tags.extend(other.tags)
        self.sheets.extend(other.sheets)
        self.dr.extend(other.dr)
        self.catalog.extend(other.catalog)
        self.dropped.update(other.dropped)
        self.corrected.update(other.corrected)
        self.partial_rows.update(other.partial_rows)
        self.blocked_sheet_editions.extend(other.blocked_sheet_editions)


def status_flags(status: str) -> tuple[bool, bool]:
    """(published, partial) dallo stato del record: `blocked` = non pubblicato,
    `needs_review` = parziale; v2 li segnala invece di considerarli assenti."""
    return status != "blocked", status == "needs_review"


# v2 riconosce come "non applicabili" `accept as is` e `reject` (resolve/dr.py).
DR_PROCEDURES = {"repair": "Repair", "accept_as_is": "Accept as is", "reject": "Reject"}
_SEPARATORS = re.compile(r"[\s\-]+")


def dr_procedure(decision: str | None) -> str | None:
    if not decision:
        return None
    return DR_PROCEDURES.get(_SEPARATORS.sub("_", decision.strip()).casefold())


_EDITION = re.compile(r"ed\.?\s*(\d+)", re.IGNORECASE)
_DATE = re.compile(r"(?<!\d)(\d{8})(?!\d)")


def edition_rank(label: str | None) -> tuple[int, str]:
    """Ordine delle edizioni SP: numero dell'edizione, poi data AAAAMMGG (`ed42_20260504`)."""
    if not label:
        return 0, ""
    number = _EDITION.search(label)
    date = _DATE.search(label)
    return (int(number.group(1)) if number else 0, date.group(1) if date else "")
