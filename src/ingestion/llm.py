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
                {
                    ".".join(str(part) for part in item["loc"]) or "impostazioni"
                    for item in exc.errors()
                }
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
        data: dict[str, Any] = {
            field: environ[name] for name, field in _ENV.items() if name in environ
        }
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
    chars = len(json.dumps(kwargs.get("toolConfig", {}))) + len(
        json.dumps(kwargs.get("system", []))
    )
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
# Ogni chiamata prima prenota la stima (`reserve`), poi registra il costo vero (`settle`).
# Con un file, più processi condividono lo stesso tetto di spesa.

_LOCKS: dict[Path, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()
_MAX_SCHEMA_ERRORS = 20  # da confermare col confronto


def _thread_lock(path: Path | None) -> threading.Lock:
    """Senza file un lock proprio; con un file, un lock per percorso nello stesso processo."""
    if path is None:
        return threading.Lock()
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(path.resolve(), threading.Lock())


@contextlib.contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    """Lock esclusivo tra processi su `<registro>.lock`."""
    lock_path = path.with_name(path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            while True:
                try:
                    msvcrt.locking(handle, msvcrt.LK_LOCK, 1)
                    break
                except OSError as exc:  # LK_LOCK riprova 10 volte, poi rinuncia
                    if exc.errno != errno.EDEADLK:
                        raise
            try:
                yield
            finally:
                os.lseek(handle, 0, os.SEEK_SET)
                msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        os.close(handle)


class _SpendLedger:
    def __init__(self, path: str | None, run_id: str | None = None) -> None:
        self._path = Path(path) if path else None
        self._run_id = run_id
        self._memory: list[dict[str, Any]] = []
        self._lock = _thread_lock(self._path)

    @contextlib.contextmanager
    def _exclusive(self) -> Iterator[None]:
        with self._lock:
            if self._path is None:
                yield
                return
            with _file_lock(self._path):
                yield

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
        handle = os.open(self._path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(handle, (json.dumps(entry, sort_keys=True) + "\n").encode("utf-8"))
        finally:
            os.close(handle)

    def _spent(self) -> float:
        """Spesa: per ogni prenotazione il costo vero se c'è, altrimenti la stima."""
        reserved: dict[str, float] = {}
        settled: dict[str, float] = {}
        for entry in self._entries():
            if entry.get("type") == "reserve":
                reserved[entry["id"]] = float(entry["usd"])
            elif entry.get("type") == "settle":
                settled[entry["id"]] = float(entry["usd"])
        return sum(settled.get(rid, usd) for rid, usd in reserved.items())

    def spent(self) -> float:
        with self._exclusive():
            return self._spent()

    def reserve(self, est_usd: float, cap_usd: float) -> str | None:
        """Prenota la stima; `None` se si supererebbe il tetto."""
        with self._exclusive():
            if self._spent() + est_usd > cap_usd:
                return None
            rid = uuid.uuid4().hex
            self._append({"type": "reserve", "id": rid, "usd": est_usd})
            return rid

    def settle(self, rid: str, usd: float) -> None:
        with self._exclusive():
            self._append({"type": "settle", "id": rid, "usd": usd})


@dataclass(frozen=True)
class LedgerTotals:
    usd: float
    calls: int
    open_reservations: int


def ledger_totals(path: str | Path, run_id: str | None = None) -> LedgerTotals:
    """Totali del registro (di un giro, se `run_id`). Le righe scritte prima dell'etichetta
    `run` contano solo nel totale complessivo."""
    path = Path(path)
    if not path.exists():
        return LedgerTotals(usd=0.0, calls=0, open_reservations=0)
    entries = [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]
    if run_id is not None:
        entries = [entry for entry in entries if entry.get("run") == run_id]
    reserved: dict[str, float] = {}
    settled: dict[str, float] = {}
    for entry in entries:
        if entry.get("type") == "reserve":
            reserved[entry["id"]] = float(entry["usd"])
        elif entry.get("type") == "settle":
            settled[entry["id"]] = float(entry["usd"])
    return LedgerTotals(
        usd=sum(settled.get(rid, usd) for rid, usd in reserved.items()),
        calls=len(reserved),
        open_reservations=sum(rid not in settled for rid in reserved),
    )


# --- Client ---


class ModelClient:
    def __init__(
        self,
        runtime: ModelRuntime,
        settings: ModelSettings,
        sleep: Callable[[float], None] = time.sleep,
        log: logging.Logger | None = None,
    ) -> None:
        self._runtime = runtime
        self._settings = settings
        self._sleep = sleep
        self._log = log or logger
        self._ledger = _SpendLedger(settings.spend_ledger_path, settings.run_id)

    @classmethod
    def from_settings(cls, settings: ModelSettings) -> Self:
        import boto3
        from botocore.config import Config

        for name in _QUIET_LOGGERS:
            quiet = logging.getLogger(name)
            if quiet.getEffectiveLevel() < logging.WARNING:
                quiet.setLevel(logging.WARNING)
        config = Config(
            retries={"max_attempts": 1},  # i tentativi li fa questo client
            read_timeout=settings.read_timeout_s,
            connect_timeout=settings.connect_timeout_s,
        )
        runtime = boto3.client("bedrock-runtime", region_name=settings.region, config=config)
        return cls(runtime, settings)

    def _build(
        self,
        request: ModelRequest,
        schema: type[BaseModel] | None,
        retry_errors: list[dict[str, str]] | None,
    ) -> dict[str, Any]:
        messages = [_message_to_wire(message) for message in request.messages]
        if retry_errors:
            lines = [f"- {error['path']}: {error['type']}" for error in retry_errors]
            block = {"text": "\n".join([_SCHEMA_RETRY_TEXT, *lines])}
            if messages and messages[-1]["role"] == "user":
                last = messages[-1]
                messages[-1] = {**last, "content": [*last["content"], block]}
            else:
                messages.append({"role": "user", "content": [block]})
        kwargs: dict[str, Any] = {
            "modelId": self._settings.model_id,
            "messages": messages,
            "inferenceConfig": {"maxTokens": self._settings.max_tokens},
        }
        system = [request.system] if request.system else []
        if schema is not None:
            system.append(_TOOL_INSTRUCTION)
            kwargs["toolConfig"] = {
                "tools": [
                    {
                        "toolSpec": {
                            "name": _TOOL_NAME,
                            "description": _TOOL_INSTRUCTION,
                            "inputSchema": {"json": schema.model_json_schema()},
                        }
                    }
                ],
                "toolChoice": {"auto": {}},
            }
        if system:
            kwargs["system"] = [{"text": text} for text in system]
        if _is_gen55(self._settings.model_id) and self._settings.effort is not None:
            kwargs["additionalModelRequestFields"] = {
                "output_config": {"effort": self._settings.effort}
            }
        return kwargs

    def _converse_with_retries(
        self,
        kwargs: dict[str, Any],
        *,
        base_calls: int = 0,
        purpose: str = "",
        schema_attempt: int = 0,
    ) -> tuple[dict[str, Any], int]:
        """Chiama il modello con i tentativi tecnici. Restituisce risposta e tentativi usati."""
        settings = self._settings
        kind = "unknown"
        for attempt in range(1, settings.max_attempts + 1):
            fields: dict[str, Any] = {
                "purpose": purpose,
                "attempt": attempt,
                "schema_attempt": schema_attempt,
            }
            estimate = _estimate_usd(kwargs)
            rid = self._ledger.reserve(estimate, settings.spend_cap_usd)
            if rid is None:
                self._record(
                    logging.ERROR,
                    "model spend cap reached",
                    {**fields, "cap": settings.spend_cap_usd},
                )
                raise ModelPermanentError("cost", base_calls + attempt - 1)
            started = time.monotonic()
            try:
                response = self._runtime.converse(**kwargs)
            except Exception as exc:
                fields["duration_s"] = round(time.monotonic() - started, 3)
                category = classify_error(exc)
                self._ledger.settle(rid, 0.0 if category in _NOT_BILLED else estimate)
                fields["error"] = _loggable_name(exc)
                if category is None:
                    self._record(logging.ERROR, "model call unclassified error", fields)
                    raise
                fields["category"] = category
                if category in _PERMANENT:
                    self._record(logging.WARNING, "model call permanent error", fields)
                    raise ModelPermanentError(category, base_calls + attempt) from exc
                kind = category
                if attempt < settings.max_attempts:
                    wait = min(
                        settings.backoff_base_s * settings.backoff_factor ** (attempt - 1),
                        settings.backoff_max_s,
                    )
                    self._record(
                        logging.WARNING, "model call temporary error", {**fields, "wait_s": wait}
                    )
                    self._sleep(wait)
                    continue
                self._record(logging.WARNING, "model call temporary error", fields)
                continue
            fields["duration_s"] = round(time.monotonic() - started, 3)
            usage = response.get("usage") or {}
            if "inputTokens" in usage and "outputTokens" in usage:
                cost = _cost_usd(
                    settings.model_id, int(usage["inputTokens"]), int(usage["outputTokens"])
                )
            else:
                cost = estimate
            self._ledger.settle(rid, cost)
            self._record(
                logging.INFO,
                "model call ok",
                {
                    **fields,
                    "input_tokens": usage.get("inputTokens"),
                    "output_tokens": usage.get("outputTokens"),
                },
            )
            return response, attempt
        raise ModelTemporaryError(kind, base_calls + settings.max_attempts)

    def _record(self, level: int, message: str, fields: dict[str, Any]) -> None:
        merged = {**call_context_fields(), **fields}
        self._log.log(level, "%s %s", message, json.dumps(merged, sort_keys=True, default=str))

    def call_text(self, request: ModelRequest) -> ModelResult[str]:
        kwargs = self._build(request, None, None)
        response, calls = self._converse_with_retries(kwargs, purpose=request.purpose)
        _check_stop(response, calls)
        texts = [block["text"] for block in _content(response) if "text" in block]
        if not texts:
            raise ModelPermanentError("empty_output", calls)
        return ModelResult[str](value="".join(texts), usage=_usage(response, calls))

    def call_json[T: BaseModel](self, request: ModelRequest, schema: type[T]) -> ModelResult[T]:
        """Da uno a due tentativi di schema (impostazioni); ogni tentativo ha i suoi tentativi
        tecnici. Fuori schema dopo l'ultimo: `ModelSchemaError`."""
        calls = tokens_in = tokens_out = 0
        errors: list[dict[str, str]] = []
        for schema_attempt in range(self._settings.schema_retries + 1):
            kwargs = self._build(request, schema, errors or None)
            response, used = self._converse_with_retries(
                kwargs, base_calls=calls, purpose=request.purpose, schema_attempt=schema_attempt
            )
            calls += used
            usage = _usage(response, used)
            tokens_in += usage.input_tokens
            tokens_out += usage.output_tokens
            _check_stop(response, calls)
            value, errors = _parse(response, schema)
            if value is not None:
                total = ModelUsage(input_tokens=tokens_in, output_tokens=tokens_out, calls=calls)
                return ModelResult[T](value=value, usage=total)
            self._record(
                logging.WARNING,
                "model output outside schema",
                {
                    "purpose": request.purpose,
                    "schema_attempt": schema_attempt,
                    "errors": len(errors),
                    "paths": [error["path"] for error in errors],
                },
            )
        raise ModelSchemaError(calls, errors)


# --- Supporto ---


def _is_gen55(model_id: str) -> bool:
    return any(fragment in model_id for fragment in _GEN55)


def _message_to_wire(message: ModelMessage) -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    for block in message.blocks:
        if isinstance(block, ModelText):
            content.append({"text": block.text})
        else:
            content.append({"image": {"format": block.format, "source": {"bytes": block.data}}})
    return {"role": message.role, "content": content}


def _content(response: dict[str, Any]) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = (
        (response.get("output") or {}).get("message", {}).get("content", [])
    )
    return content


def _usage(response: dict[str, Any], calls: int) -> ModelUsage:
    usage = response.get("usage") or {}
    return ModelUsage(
        input_tokens=int(usage.get("inputTokens", 0)),
        output_tokens=int(usage.get("outputTokens", 0)),
        calls=calls,
    )


def _check_stop(response: dict[str, Any], calls: int) -> None:
    reason = response.get("stopReason")
    if reason in _REFUSAL_STOPS:
        raise ModelPermanentError("refused", calls)
    if reason == "max_tokens":
        raise ModelPermanentError("truncated", calls)


def _declared_names(node: Any) -> frozenset[str]:
    """Nomi delle proprietà dichiarate nello schema JSON (a ogni livello)."""
    names: set[str] = set()
    if isinstance(node, dict):
        properties = node.get("properties")
        if isinstance(properties, dict):
            names.update(key for key in properties if isinstance(key, str))
        for value in node.values():
            names |= _declared_names(value)
    elif isinstance(node, list):
        for value in node:
            names |= _declared_names(value)
    return frozenset(names)


def _safe_loc(loc: tuple[Any, ...], declared: frozenset[str]) -> str:
    """Percorso dell'errore senza testo del documento: indici e nomi dichiarati, il resto `*`."""
    parts = []
    for part in loc:
        if isinstance(part, int) and not isinstance(part, bool):
            parts.append(str(part))
        elif isinstance(part, str) and part in declared:
            parts.append(part)
        else:
            parts.append("*")
    return ".".join(parts)


def _parse[T: BaseModel](
    response: dict[str, Any], schema: type[T]
) -> tuple[T | None, list[dict[str, str]]]:
    tool = next(
        (
            block["toolUse"]
            for block in _content(response)
            if "toolUse" in block and block["toolUse"].get("name") == _TOOL_NAME
        ),
        None,
    )
    if tool is None:
        return None, [{"path": "", "type": "missing_tool_use"}]
    payload = tool.get("input")
    if not isinstance(payload, dict):
        return None, [{"path": "", "type": "bad_tool_input"}]
    try:
        return schema.model_validate(payload), []
    except ValidationError as exc:
        declared = _declared_names(schema.model_json_schema())
        return None, [
            {"path": _safe_loc(tuple(error["loc"]), declared), "type": error["type"]}
            for error in exc.errors()[:_MAX_SCHEMA_ERRORS]
        ]
