"""Client del modello: contesto delle chiamate, impostazioni, richieste e risposte, errori,
stima e registro della spesa.

Non importa l'SDK: il client arriva da fuori e rispetta `ModelRuntime` (`converse`).
"""

import contextlib
import contextvars
import errno
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, Self

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from ingestion.models import Contract

logger = logging.getLogger(__name__)

# Campi del contesto della chiamata in corso (documento, pagina, passo...), per il registro.
_CALL_CONTEXT: contextvars.ContextVar[dict[str, str | int | list[int] | None] | None] = (
    contextvars.ContextVar("ingestion_model_call_context", default=None)
)

# Errori che si possono ripetere, per categoria (nomi dei codici AWS, da confermare).
_TEMPORARY: dict[str, frozenset[str]] = {
    "rate_limit": frozenset({"ThrottlingException", "TooManyRequestsException"}),
    "timeout": frozenset(
        {"ModelTimeoutException", "ReadTimeoutError", "ConnectTimeoutError", "ReadTimeout"}
    ),
    "server": frozenset(
        {
            "InternalServerException",
            "ServiceUnavailableException",
            "ModelNotReadyException",
            "EndpointConnectionError",
        }
    ),
}
# Errori che non si ripetono.
_PERMANENT: dict[str, frozenset[str]] = {
    "invalid_request": frozenset({"ValidationException", "ModelErrorException"}),
    "access_denied": frozenset({"AccessDeniedException", "UnrecognizedClientException"}),
    "not_found": frozenset({"ResourceNotFoundException"}),
}
# Motivi di fine che vogliono dire rifiuto, filtro dei contenuti o guardrail.
_REFUSAL_STOPS = frozenset({"refusal", "content_filtered", "guardrail_intervened"})
_KNOWN_NAMES = frozenset().union(*_TEMPORARY.values(), *_PERMANENT.values())

# Risposta strutturata: il modello deve usare questo strumento (testi da confermare).
_TOOL_NAME = "record_result"
_TOOL_INSTRUCTION = f"Rispondi solo chiamando lo strumento {_TOOL_NAME}."
_SCHEMA_RETRY_TEXT = (
    "Il risultato precedente non rispetta lo schema. Chiama di nuovo lo strumento "
    f"{_TOOL_NAME} con un risultato valido."
)
_GEN55 = ("VALORE_SUL_PC", "VALORE_SUL_PC_2")  # coppia di identificatori di modelli
_QUIET_LOGGERS = ("botocore", "boto3", "urllib3", "s3transfer")

# Variabile d'ambiente → campo di `ModelSettings`.
_ENV: dict[str, str] = {
    "INGESTION_MODEL_ID": "model_id",
    "INGESTION_MODEL_REGION": "region",
    "INGESTION_MODEL_MAX_ATTEMPTS": "max_attempts",
    "INGESTION_MODEL_SCHEMA_RETRIES": "schema_retries",
    "INGESTION_MODEL_BACKOFF_BASE_S": "backoff_base_s",
    "INGESTION_MODEL_BACKOFF_FACTOR": "backoff_factor",
    "INGESTION_MODEL_BACKOFF_MAX_S": "backoff_max_s",
    "INGESTION_MODEL_READ_TIMEOUT_S": "read_timeout_s",
    "INGESTION_MODEL_CONNECT_TIMEOUT_S": "connect_timeout_s",
    "INGESTION_MODEL_MAX_TOKENS": "max_tokens",
    "INGESTION_MODEL_EFFORT": "effort",
    "INGESTION_MODEL_SPEND_CAP_USD": "spend_cap_usd",
    "INGESTION_MODEL_SPEND_LEDGER": "spend_ledger_path",
    "INGESTION_MODEL_RUN_ID": "run_id",
}

SPEND_CAP_MAX_USD = 50.0  # tetto massimo del budget: valore sul PC, da confermare
_REGION = "VALORE_SUL_PC"  # l'unica regione ammessa

# Tariffe in dollari per milione di token (ingresso, uscita): modelli e prezzi sul PC.
_PRICES: dict[str, tuple[float, float]] = {
    "VALORE_SUL_PC_MODELLO_1": (1.0, 5.0),
    "VALORE_SUL_PC_MODELLO_2": (3.0, 15.0),
}
# Oltre 100.000 token d'ingresso uno dei modelli ha tariffe diverse.
_HAIKU_LONG: tuple[str, int, tuple[float, float]] = ("VALORE_SUL_PC_MODELLO_1", 100_000, (2.0, 7.5))
_UNKNOWN_PRICE = (6.0, 30.0)  # prudenziale per un modello sconosciuto (valori sul PC)

# Stima del consumo prima della chiamata.
_CHARS_PER_TOKEN = 2.3
_TOKENS_PER_IMAGE = 4784
_TOKENS_OVERHEAD = 500

_NOT_BILLED = frozenset({"rate_limit", "access_denied", "not_found"})  # categorie non pagate
_RUN_ID = r"^[A-Za-z0-9_.:-]+$"


# --- Errori ---


class ModelSettingsError(ValueError):
    """Impostazioni del modello non valide."""


class ModelTemporaryError(Exception):
    """Errore che si può ripetere (limite di richieste, timeout, server)."""

    def __init__(self, kind: str, calls: int) -> None:
        super().__init__(f"errore temporaneo del modello: {kind}")
        self.kind = kind
        self.calls = calls


class ModelPermanentError(Exception):
    """Errore che non si ripete (richiesta non valida, accesso negato, risorsa assente)."""

    def __init__(self, kind: str, calls: int) -> None:
        super().__init__(f"errore permanente del modello: {kind}")
        self.kind = kind
        self.calls = calls


class ModelSchemaError(Exception):
    """La risposta non rispetta lo schema anche dopo i nuovi tentativi."""

    def __init__(self, calls: int, errors: list[dict[str, str]]) -> None:
        super().__init__("risposta del modello fuori schema")
        self.calls = calls
        self.errors = errors


# --- Impostazioni ---


class ModelSettings(Contract):
    model_id: str
    region: str = _REGION
    max_attempts: int = Field(default=3, ge=1, le=3)
    schema_retries: int = Field(default=1, ge=0, le=1)
    backoff_base_s: float = Field(default=2.0, gt=0)
    backoff_factor: float = Field(default=2.0, ge=1)
    backoff_max_s: float = Field(default=30.0, gt=0)
    read_timeout_s: float = Field(default=900.0, gt=0)
    connect_timeout_s: float = Field(default=10.0, gt=0)
    max_tokens: int = Field(default=16000, gt=0)
    effort: Literal["low", "medium", "high"] | None = "low"
    spend_cap_usd: float = Field(gt=0, le=SPEND_CAP_MAX_USD)
    spend_ledger_path: str | None = None
    run_id: str | None = Field(default=None, max_length=100, pattern=_RUN_ID)

    def __init__(self, **data: Any) -> None:
        error: ModelSettingsError | None = None
        try:
            super().__init__(**data)
        except ValidationError as exc:
            fields = sorted(
                {".".join(str(part) for part in item["loc"]) or "impostazioni" for item in exc.errors()}
            )
            error = ModelSettingsError("impostazioni del modello non valide: " + ", ".join(fields))
        if error is not None:
            raise error  # fuori dal blocco: niente valori né causa della validazione

    @field_validator("model_id")
    @classmethod
    def _eu_profile_only(cls, value: str) -> str:
        if not value.startswith("eu."):
            raise ValueError("serve un profilo di inferenza eu.")
        return value

    @field_validator("region")
    @classmethod
    def _eu_region_only(cls, value: str) -> str:
        if value != _REGION:
            raise ValueError("regione non ammessa")
        return value

    @field_validator("spend_ledger_path")
    @classmethod
    def _ledger_path_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("percorso del registro vuoto")
        return value

    @model_validator(mode="after")
    def _backoff_cap(self) -> Self:
        if self.backoff_max_s < self.backoff_base_s:
            raise ValueError("backoff_max_s deve essere almeno backoff_base_s")
        return self

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> Self:
        data: dict[str, Any] = {field: environ[name] for name, field in _ENV.items() if name in environ}
        effort = data.get("effort")
        if isinstance(effort, str) and effort.strip().lower() == "none":
            data["effort"] = None
        return cls(**data)


# --- Richieste e risposte ---


class ModelText(Contract):
    text: str = Field(repr=False)


class ModelImage(Contract):
    format: Literal["png", "jpeg", "gif", "webp"]
    data: bytes = Field(repr=False)


class ModelMessage(Contract):
    role: Literal["user", "assistant"]
    blocks: list[ModelText | ModelImage] = Field(repr=False)


class ModelRequest(Contract):
    system: str | None = Field(repr=False)
    messages: list[ModelMessage] = Field(repr=False)
    purpose: str


class ModelUsage(Contract):
    input_tokens: int
    output_tokens: int
    calls: int


class ModelResult[T](Contract):
    value: T = Field(repr=False)
    usage: ModelUsage


class ModelRuntime(Protocol):
    def converse(self, **kwargs: Any) -> dict[str, Any]: ...


# --- Contesto della chiamata ---


@contextlib.contextmanager
def call_context(**fields: str | int | list[int] | None) -> Iterator[None]:
    """Aggiunge campi al contesto per il blocco; alla fine torna sempre quello di prima."""
    merged = {**(_CALL_CONTEXT.get() or {}), **fields}
    token = _CALL_CONTEXT.set(merged)
    try:
        yield
    finally:
        _CALL_CONTEXT.reset(token)


def call_context_fields() -> dict[str, Any]:
    return dict(_CALL_CONTEXT.get() or {})


# --- Errori del servizio ---


def _error_name(exc: BaseException) -> str:
    """Codice AWS dell'errore se c'è, altrimenti il nome della classe."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error")
        code = error.get("Code") if isinstance(error, dict) else None
        if isinstance(code, str):
            return code
    return type(exc).__name__


def classify_error(exc: BaseException) -> str | None:
    """Categoria dell'errore: prima le temporanee, poi le permanenti; `None` se sconosciuto."""
    name = _error_name(exc)
    for kind, names in _TEMPORARY.items():
        if name in names:
            return kind
    for kind, names in _PERMANENT.items():
        if name in names:
            return kind
    return None


def _loggable_name(exc: BaseException) -> str:
    name = _error_name(exc)
    return name if name in _KNOWN_NAMES else type(exc).__name__


# --- Costi ---


def _rates(model_id: str, tokens_in: float) -> tuple[float, float]:
    """Tariffe (ingresso, uscita) del modello; prudenziali se il modello è sconosciuto."""
    for known, rates in _PRICES.items():
        if known in model_id:
            long_model, threshold, long_rates = _HAIKU_LONG
            if known == long_model and tokens_in > threshold:
                return long_rates
            return rates
    return _UNKNOWN_PRICE


def _estimate_usd(kwargs: dict[str, Any]) -> float:
    """Tetto prudente del costo di una chiamata, prima di farla. Chiavi assenti o strutture
    inattese sollevano errori (non intercettati qui)."""
    chars = len(json.dumps(kwargs.get("toolConfig", {}))) + len(json.dumps(kwargs.get("system", [])))
    images = 0
    for message in kwargs["messages"]:
        for block in message["content"]:
            if "image" in block:
                images += 1
            elif "text" in block:
                chars += len(block["text"])
    tokens_in = chars / _CHARS_PER_TOKEN + images * _TOKENS_PER_IMAGE + _TOKENS_OVERHEAD
    tokens_out = kwargs["inferenceConfig"]["maxTokens"]
    price_in, price_out = _rates(kwargs["modelId"], tokens_in)
    return (tokens_in * price_in + tokens_out * price_out) / 1_000_000


def _cost_usd(model_id: str, tokens_in: int, tokens_out: int) -> float:
    price_in, price_out = _rates(model_id, tokens_in)
    return (tokens_in * price_in + tokens_out * price_out) / 1_000_000


# --- Registro della spesa (JSON Lines) ---

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _path_lock(path: str | None) -> threading.Lock:
    """Un lock per percorso, condiviso tra i registri dello stesso file."""
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(path or "", threading.Lock())


class _SpendLedger:
    def __init__(self, path: str | None, run_id: str | None = None) -> None:
        self._path = Path(path) if path else None
        self._run_id = run_id
        self._memory: list[dict[str, Any]] = []
        self._lock = _path_lock(path)

    @contextlib.contextmanager
    def _exclusive(self) -> Iterator[None]:
        """Un thread alla volta; con un file, anche un processo alla volta (file di lock)."""
        with self._lock:
            if self._path is None:
                yield
                return
            self._path.parent.mkdir(parents=True, exist_ok=True)
            lock_path = self._path.with_name(self._path.name + ".lock")
            while True:
                try:
                    handle = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    break
                except OSError as exc:
                    if exc.errno != errno.EEXIST:
                        raise
                    time.sleep(0.05)
            try:
                yield
            finally:
                os.close(handle)
                os.unlink(lock_path)

    def _entries(self) -> list[dict[str, Any]]:
        if self._path is None:
            return list(self._memory)
        if not self._path.exists():
            return []
        lines = self._path.read_text("utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def _append(self, entry: dict[str, Any]) -> None:
        entry = {**entry, "ts": datetime.now(UTC).isoformat()}
        if self._run_id:
            entry["run"] = self._run_id
        if self._path is None:
            self._memory.append(entry)
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # Seconda metà del file (da qui in poi): in arrivo con «continua».
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")


# Usati nella seconda metà del file.
_SECOND_HALF = (BaseModel, Callable, dataclass, uuid)
