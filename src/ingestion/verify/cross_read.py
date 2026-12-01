"""Seconda lettura indipendente di una pagina: un modello riceve l'immagine e trascrive.

Confronta la prima trascrizione con la seconda: i dati critici devono comparire nell'altra
lettura e le parole devono coprirsi abbastanza. Restituisce un verdetto con conteggi e coperture.
Lo usano `readers/visual_pdf.py`, `readers/visual.py`, `documents.py`,
`extractors/repair_reader.py` e `extractors/repair_verify.py`.
"""

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ingestion.extractors.repair_completeness import word_coverage
from ingestion.llm import (
    ModelImage,
    ModelMessage,
    ModelPermanentError,
    ModelRequest,
    ModelSchemaError,
    ModelSettings,
    ModelTemporaryError,
    call_context,
    call_context_fields,
)
from ingestion.models import Contract, PageText
from ingestion.readers.cross_check import normalize_token
from ingestion.verify.evidence import extract_candidates

logger = logging.getLogger(__name__)

PURPOSE = "cross_read"
PROMPT_VERSION = "cross_read.v3"
MIN_WORD_COVERAGE = 0.85  # copertura minima delle parole, in ciascuna direzione
_SAMPLE = 5  # esempi mancanti al massimo nei dati diagnostici

# Testo vero sul PC (da catturare): trascrivere fedelmente testo stampato e simboli; niente
# scrittura a mano, timbri e loghi decorativi; intestazioni e piè di pagina ripetuti in un campo
# separato; mantenere l'ordine di lettura.
SYSTEM_PROMPT = "VALORE_SUL_PC"

_DASH = r"[-–—−]"  # quattro tipi di trattino (da confermare)
_FRAME_WORD_RE = re.compile(r"\b(sheet|foglio|page|pagina|blatt|seite)\b\s*\d", re.IGNORECASE)
_COUNTER_RE = re.compile(r"(?<![\d/.,])(\d{1,3})\s*/\s*\d{1,3}(?![\d/.,])")
# Due forme di codici dei documenti; i prefissi veri sono sul PC.
_DOC_CODE_RE = re.compile(r"\bVALORE_SUL_PC" + _DASH + r"\d+\b" + r"|\bVALORE_SUL_PC_2\s?\d{3}[A-Z]\d{3,4}")
_LOGOS = frozenset({"VALORE_SUL_PC"})  # nomi dei loghi
_SWAP = str.maketrans({",": ".", ".": ","})  # virgola e punto scambiati
_DIAMETER = str.maketrans({"⌀": "Ø", "∅": "Ø", "ø": "Ø", "º": "°"})


class CrossPageOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    lines: list[str]
    header_footer: list[str] = Field(default_factory=list)

    @field_validator("lines", "header_footer", mode="before")
    @classmethod
    def _as_lines(cls, value: Any) -> Any:
        """Una stringa diventa righe; in una lista si tolgono i `None`; il resto lo valida Pydantic."""
        if isinstance(value, str):
            return value.splitlines()
        if isinstance(value, list):
            return [str(item) for item in value if item is not None]
        return value


class CrossReadSettings(Contract):
    model: ModelSettings
    dpi: int = Field(gt=0)


@dataclass(frozen=True)
class Reading:
    body: str  # il corpo (senza cornice)
    full: str  # tutto il testo letto


@dataclass(frozen=True)
class CrossVerdict:
    agree: bool
    missing_in_second: list[str] = field(default_factory=list, repr=False)
    missing_in_first: list[str] = field(default_factory=list, repr=False)
    coverage: tuple[float | None, float | None] = (None, None)
    failure: str | None = None

    def detail(self) -> dict[str, str]:
        if self.failure is not None:
            return {"cross_read": "failure", "cross_failure": self.failure}  # chiavi da confermare
        data = {
            "cross_read": "agree" if self.agree else "disagree",
            "cross_missing_in_first": str(len(self.missing_in_first)),
            "cross_missing_in_second": str(len(self.missing_in_second)),
        }
        for name, value in zip(("cross_coverage_first", "cross_coverage_second"), self.coverage):
            if value is not None:
                data[name] = f"{value:.4f}"
        return data

    def diagnostic(self) -> dict[str, str]:
        """`detail()` più fino a `_SAMPLE` esempi mancanti per direzione (testo della pagina)."""
        data = self.detail()
        # Chiavi da confermare.
        data["cross_sample_missing_in_first"] = " ; ".join(self.missing_in_first[:_SAMPLE])
        data["cross_sample_missing_in_second"] = " ; ".join(self.missing_in_second[:_SAMPLE])
        return data


def frame_line(line: str, page_number: int | None) -> bool:
    """Riga di cornice: logo noto, parola o codice di cornice, contatore con il numero di pagina."""
    stripped = line.strip()
    if stripped in _LOGOS:
        return True
    if _FRAME_WORD_RE.search(stripped) or _DOC_CODE_RE.search(stripped):
        return True
    if page_number is None:
        return False
    counter = _COUNTER_RE.search(stripped)
    return counter is not None and int(counter.group(1)) == page_number


def reading_of_output(output: CrossPageOutput, page_number: int | None = None) -> Reading:
    body = [line for line in output.lines if not frame_line(line, page_number)]
    frame = [line for line in output.lines if frame_line(line, page_number)]
    return Reading(
        body="\n".join(body), full="\n".join([*body, *frame, *output.header_footer])
    )


def reading_of_page_text(text: PageText) -> Reading:
    """Corpo: righe, celle e testo barrato; `full` aggiunge intestazioni e piè di pagina.
    `changed_in_issue` non entra."""
    parts = [
        *(line.text for line in text.lines),
        *(cell.text for cell in text.cells),
        *(span.text for span in text.deleted_text),
    ]
    body = "\n".join(parts)
    return Reading(body=body, full="\n".join([body, *text.header_footer]))


def _squash(text: str) -> str:
    """Forma per il confronto (non cambia i testi salvati nei verdetti)."""
    text = text.replace("l", "I").translate(_DIAMETER)
    return "".join(normalize_token(text).split()).upper()


def _missing(source: str, other: str) -> list[str]:
    """Token di `source` che non compaiono in `other` (anche con virgola e punto scambiati)."""
    other = re.sub(r"<br\s*/?>", " ", other)
    other = other.replace("**", " ").replace("|", " ")
    target = _squash(other)
    seen: set[str] = set()
    missing: list[str] = []
    for token in extract_candidates(source):
        key = _squash(token)
        if not key or key in seen:
            continue
        seen.add(key)
        if key not in target and key.translate(_SWAP) not in target:
            missing.append(token)
    return missing


def compare(first: Reading | str, second: Reading | str) -> CrossVerdict:
    if isinstance(first, str):
        first = Reading(body=first, full=first)
    if isinstance(second, str):
        second = Reading(body=second, full=second)
    if not first.body.strip():
        first = Reading(body=first.full, full=first.full)
    if not second.body.strip():
        second = Reading(body=second.full, full=second.full)
    missing_in_second = _missing(first.body, second.full)
    missing_in_first = _missing(second.body, first.full)
    coverage = (word_coverage(first.body, second.full), word_coverage(second.body, first.full))
    enough = all(value is None or value >= MIN_WORD_COVERAGE for value in coverage)
    empty = not first.body.strip() or not second.body.strip()
    agree = not missing_in_second and not missing_in_first and enough and not empty
    return CrossVerdict(
        agree=agree,
        missing_in_second=missing_in_second,
        missing_in_first=missing_in_first,
        coverage=coverage,
    )


class CrossReader:
    def __init__(
        self, client, settings: CrossReadSettings, *, render: Callable[[int], bytes]
    ) -> None:
        self.client = client
        self.settings = settings
        self.render = render

    @property
    def model_id(self) -> str:
        return self.settings.model.model_id

    def check(self, page_number: int, first: Reading | str) -> CrossVerdict:
        request = ModelRequest(
            system=SYSTEM_PROMPT,
            purpose=PURPOSE,
            messages=[
                ModelMessage(
                    role="user",
                    blocks=[ModelImage(format="png", data=self.render(page_number))],
                )
            ],
        )
        with call_context(page=page_number, prompt_version=PROMPT_VERSION):
            context = call_context_fields()
            try:
                result = self.client.call_json(request, CrossPageOutput)
            except (ModelTemporaryError, ModelPermanentError) as exc:
                verdict = CrossVerdict(agree=False, failure=exc.kind)
            except ModelSchemaError:
                verdict = CrossVerdict(agree=False, failure="schema")
            else:
                verdict = compare(first, reading_of_output(result.value, page_number))
        logger.info(
            "cross read", extra={"page": page_number, **context, **verdict.diagnostic()}
        )
        return verdict


__all__ = [
    "MIN_WORD_COVERAGE",
    "PROMPT_VERSION",
    "CrossPageOutput",
    "CrossReadSettings",
    "CrossReader",
    "CrossVerdict",
    "Reading",
    "compare",
    "frame_line",
    "reading_of_output",
    "reading_of_page_text",
]
