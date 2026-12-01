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
    _heading: re.Pattern[str] = field(init=False, repr=False, compare=False)
    _toc: re.Pattern[str] | None = field(init=False, repr=False, compare=False)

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
        if self.long_task_lines < 1:
            raise ValueError("regole: avviso_righe deve essere almeno 1")
        object.__setattr__(self, "_heading", heading)
        object.__setattr__(self, "_toc", toc)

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


def task_ranges(lines: Sequence[str], rules: TaskRules | None = None) -> dict[str, tuple[int, int]]:
    return scan_tasks(lines, rules).ranges
