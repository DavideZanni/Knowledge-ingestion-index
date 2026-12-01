"""Testo a righe con i marcatori di pagina e intervalli dei task.

Le righe si contano da 1, come fanno i lettori di cycle-validation-v2 (`str.splitlines`).
Ogni pagina comincia con una riga `<!-- page N -->`.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

DEFAULT_TASK_CODE = r"\d{2}-\d{2}-\d{2}-\d{3}-\d{3}"
# Riga di sommario: codice seguito da puntini (anche spaziati) e numero di pagina.
DEFAULT_TOC_LINE = r"(?:\.\s*){4,}\d+\s*$"
DEFAULT_LONG_TASK_LINES = 400
# Codice di un documento che è tutto un solo task (data module LEAP, es. LEAP-00-99-99-99-00A-000A-D):
# il codice sta nel nome del documento e si ripete in testata e a piè di pagina.
DEFAULT_DOCUMENT_CODE = (
    r"LEAP-[0-9A-Z]{2,4}-[0-9A-Z]{2}-[0-9A-Z]{2}-[0-9A-Z]{2,4}-[0-9A-Z]{2}[A-Z]{1,3}"
    r"-[0-9A-Z]{3}[A-Z]-[A-Z]"
)

PAGE_MARKER = re.compile(r"^<!--\s*page\s+(\d+)\s*-->\s*$")
UNREAD_PAGE = re.compile(r"^\[pagina \d+ non letta\]$")


def page_marker(number: int) -> str:
    return f"<!-- page {number} -->"


def unread_page(number: int) -> str:
    return f"[pagina {number} non letta]"


def split_lines(lines: Iterable[str]) -> list[str]:
    """Una riga per elemento: un a capo dentro una riga la spezzerebbe nel file scritto."""
    out: list[str] = []
    for line in lines:
        out.extend(line.splitlines() or [""])
    return out


@dataclass(frozen=True)
class Page:
    number: int
    lines: tuple[str, ...] | None  # None = pagina senza testo valido


def pages_text(pages: Iterable[Page]) -> list[str]:
    """Per ogni pagina il marcatore e poi le sue righe; una pagina senza testo lo dice."""
    out: list[str] = []
    for page in pages:
        out.append(page_marker(page.number))
        out.extend([unread_page(page.number)] if page.lines is None else split_lines(page.lines))
    return out


def markdown_pages_text(page_markdown: Mapping[int, str | None]) -> list[str]:
    """Stessa forma di `pages_text` per il markdown per pagina (RN, RI)."""
    return pages_text(
        Page(number, None if text is None else tuple(text.splitlines()))
        for number, text in sorted(page_markdown.items())
    )


@dataclass(frozen=True)
class TaskRules:
    """Come si riconosce l'inizio di un task.

    Una riga apre un task solo se, tolti spazi, `#` del markdown e grassetto, comincia con il
    codice oppure con `TASK` seguito dal codice. Un codice citato dentro una frase non apre
    nulla. Le righe di sommario (`toc_line`) non aprono nulla.
    """

    task_code: str = DEFAULT_TASK_CODE
    toc_line: str | None = DEFAULT_TOC_LINE
    long_task_lines: int = DEFAULT_LONG_TASK_LINES
    document_code: str | None = DEFAULT_DOCUMENT_CODE
    _heading: re.Pattern[str] = field(init=False, repr=False, compare=False)
    _toc: re.Pattern[str] | None = field(init=False, repr=False, compare=False)
    _document: re.Pattern[str] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        try:
            heading = re.compile(
                r"^\s*(?:#{1,6}\s*)?[*_]*\s*(?:TASK\b[\s:.\-]*)?[*_]*\s*"
                rf"(?P<code>{self.task_code})(?![\dA-Za-z])",
                re.IGNORECASE,
            )
        except re.error as exc:
            raise ValueError(f"regole: codice_task non valido ({exc})") from exc
        try:
            toc = re.compile(self.toc_line) if self.toc_line else None
        except re.error as exc:
            raise ValueError(f"regole: riga_sommario non valida ({exc})") from exc
        try:
            document = (
                re.compile(rf"(?<![0-9A-Za-z])(?P<code>{self.document_code})(?![0-9A-Za-z])")
                if self.document_code
                else None
            )
        except re.error as exc:
            raise ValueError(f"regole: codice_documento non valido ({exc})") from exc
        if self.long_task_lines < 1:
            raise ValueError("regole: avviso_righe deve essere almeno 1")
        object.__setattr__(self, "_heading", heading)
        object.__setattr__(self, "_toc", toc)
        object.__setattr__(self, "_document", document)

    def opening(self, line: str) -> str | None:
        """Codice del task che la riga apre, oppure None."""
        match = self._heading.match(line)
        if match is None or self.is_toc(line):
            return None
        return match.group("code").upper()

    def is_toc(self, line: str) -> bool:
        return self._toc is not None and self._toc.search(line) is not None

    def looks_like_heading(self, line: str) -> bool:
        return self._heading.match(line) is not None

    def document_code_in(self, name: str) -> str | None:
        """Codice di documento-task contenuto in un nome (chiave o codice del documento)."""
        match = self._document.search(name.upper()) if self._document else None
        return match.group("code") if match else None

    def document_codes_in(self, text: str) -> list[str]:
        """Tutti i codici di documento-task presenti come parola intera nel testo."""
        if self._document is None:
            return []
        return [match.group("code") for match in self._document.finditer(text.upper())]


@dataclass(frozen=True)
class TaskScan:
    ranges: dict[str, tuple[int, int]]
    # Codici aperti in più punti separati da altri task: si tiene il blocco più lungo.
    repeated: dict[str, int]
    toc_lines: int


def _trim(lines: Sequence[str], start: int, end: int) -> tuple[int, int]:
    while end > start and (not lines[end - 1].strip() or PAGE_MARKER.match(lines[end - 1])):
        end -= 1
    return start, end


def scan_tasks(lines: Sequence[str], rules: TaskRules | None = None) -> TaskScan:
    """Intervalli (riga iniziale, riga finale), da 1 e incluse, per codice.

    Il task finisce alla riga prima dell'apertura di un codice diverso, oppure all'ultima riga;
    righe vuote e marcatori di pagina finali non ne fanno parte. Un'apertura dello stesso codice
    subito dopo (intestazione ripetuta in cima alla pagina) non chiude il task.
    """
    rules = rules or TaskRules()
    openings: list[tuple[int, str]] = []
    toc_lines = 0
    for number, line in enumerate(lines, start=1):
        code = rules.opening(line)
        if code is not None:
            openings.append((number, code))
        elif rules.looks_like_heading(line) and rules.is_toc(line):
            toc_lines += 1

    blocks: dict[str, list[tuple[int, int]]] = {}
    current: str | None = None
    start = 0
    for number, code in openings:
        if code == current:
            continue
        if current is not None:
            blocks[current].append(_trim(lines, start, number - 1))
        current, start = code, number
        blocks.setdefault(code, [])
    if current is not None:
        blocks[current].append(_trim(lines, start, len(lines)))

    ranges = {
        code: max(found, key=lambda block: block[1] - block[0]) for code, found in blocks.items()
    }
    repeated = {code: len(found) for code, found in blocks.items() if len(found) > 1}
    return TaskScan(ranges=ranges, repeated=repeated, toc_lines=toc_lines)


_HEADER_NOISE = re.compile(r"[\s#*_|\-‐‑‒–—−]")


def document_code(names: Iterable[str | None], rules: TaskRules | None = None) -> str | None:
    """Codice di documento-task (LEAP) contenuto nella chiave o nel codice del documento."""
    rules = rules or TaskRules()
    return next((found for name in names if name and (found := rules.document_code_in(name))), None)


_DASHES = re.compile(r"\s*[\-‐‑‒–—−]\s*")


def _alone(line: str, wanted: str) -> bool:
    return _HEADER_NOISE.sub("", line.upper()) == wanted


def header_codes(header_lines: Iterable[str], rules: TaskRules | None = None) -> set[str]:
    """Codici di documento (LEAP) presenti come parola intera nelle testate e nei piè di
    pagina, normalizzati come in `document_task` (senza spazi e trattini). Gli spazi intorno
    ai trattini della conversione (`LEAP - 00 - ...`) non contano."""
    rules = rules or TaskRules()
    return {
        _HEADER_NOISE.sub("", code)
        for text in header_lines
        for line in text.splitlines()
        for code in rules.document_codes_in(_DASHES.sub("-", line))
    }


@dataclass(frozen=True)
class DocumentTask:
    code: str
    range: tuple[int, int]
    # Dove si è trovata la conferma: "testo" (riga da sola) o "testata" (header_footer).
    confirmed_by: str


def document_task(
    lines: Sequence[str],
    names: Iterable[str | None],
    rules: TaskRules | None = None,
    header_lines: Iterable[str] = (),
) -> DocumentTask | None:
    """Documento che è tutto un solo task (LEAP). Il codice viene dal nome del documento, ma
    il nome da solo non basta: serve una conferma dal documento stesso.

    - nel testo, il codice deve stare **da solo su una riga** (spazi, trattini, `#`, `*`, `_`
      e `|` non contano): un codice citato in una frase o in una riga di tabella con altro
      testo non conta;
    - nelle testate e nei piè di pagina estratti a parte (`header_footer`), basta che il
      codice compaia come parola intera: lì c'è il codice del documento stesso.

    L'intervallo va dalla prima riga con testo all'ultima. Le testate non entrano nel testo
    scritto. Gli altri codici dello stesso tipo sono riferimenti e non aprono nulla."""
    rules = rules or TaskRules()
    code = document_code(names, rules)
    if code is None:
        return None
    wanted = _HEADER_NOISE.sub("", code)
    if any(_alone(line, wanted) for line in lines):
        source = "testo"
    elif wanted in header_codes(header_lines, rules):
        source = "testata"
    else:
        return None
    content = [
        number
        for number, line in enumerate(lines, start=1)
        if line.strip() and not PAGE_MARKER.match(line)
    ]
    if not content:
        return None
    return DocumentTask(code, _trim(lines, content[0], len(lines)), source)


def task_ranges(lines: Sequence[str], rules: TaskRules | None = None) -> dict[str, tuple[int, int]]:
    return scan_tasks(lines, rules).ranges
