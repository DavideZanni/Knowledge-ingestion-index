"""Avviso di fine giro: contratto e composizione.

Il modulo non usa la rete: l'invio vero lo fa un'implementazione separata (`notify_sns.py`).
`FakeNotifier` tiene gli invii in memoria o simula un errore, per i test.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol, Self

from ingestion.models import Contract, FileStatus, Program
from ingestion.report_page import PublicationReport, counts_line, report_title, row_reasons

MAX_ROWS = 20  # righe di file al massimo nell'avviso
TOPIC_ENV = "INGESTION_NOTIFY_TOPIC_REF"  # nome della variabile, non il destinatario
_TITLE_SEPARATOR = " — "  # da confermare col confronto


class Notification(Contract):
    subject: str
    body: str
    report_key: str


class Notifier(Protocol):
    def send(self, notification: Notification) -> None: ...


class FakeNotifier:
    """Registra gli avvisi in memoria; con `fail_with` solleva quell'errore."""

    def __init__(self, fail_with: Exception | None = None):
        self.sent: list[Notification] = []
        self.fail_with = fail_with

    def send(self, notification: Notification) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.sent.append(notification)


class NotifySettings(Contract):
    topic_ref: str | None = None
    enabled: bool = False

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> Self:
        topic_ref = (environ.get(TOPIC_ENV) or "").strip() or None
        return cls(topic_ref=topic_ref, enabled=bool(topic_ref))


class NotifyOutcome(Contract):
    sent: bool
    disabled: bool = False
    error_type: str | None = None


def photo_line(report: PublicationReport) -> str | None:
    """Riga dei cambi della fotografia (solo conteggi), o `None` se non c'è il delta."""
    delta = report.delta
    if delta is None:
        return None
    return (
        f"Fotografia: nuovi {len(delta.added)} · cambiati {len(delta.changed)}"
        f" · tolti {len(delta.removed)} · trattenuti {len(delta.withheld)}"
    )


def build_notification(report: PublicationReport, report_key: str) -> Notification:
    title = report_title(report)
    parts = title.split(_TITLE_SEPARATOR)
    subject = f"{parts[0]}{_TITLE_SEPARATOR}{parts[-1]}" if len(parts) > 1 else title
    lines = [counts_line(report)]
    photo = photo_line(report)
    if photo is not None:
        lines.append(photo)
    if report.program != Program.ej200:
        not_ok = [row for row in report.files if row.status != FileStatus.ok]
        for row in not_ok[:MAX_ROWS]:
            reason = ", ".join(row_reasons(row)) or row.error_type or ""
            lines.append(f"- {row.key}: {row.status} {reason}".rstrip())
        if len(not_ok) > MAX_ROWS:
            lines.append(f"... e altri {len(not_ok) - MAX_ROWS} file non elencati")
    lines.append(f"Report: {report_key}")
    return Notification(subject=subject, body="\n".join(lines), report_key=report_key)


def notify_run(
    notifier: Notifier | None,
    report: PublicationReport,
    report_key: str,
    settings: NotifySettings | None = None,
) -> NotifyOutcome:
    """Manda l'avviso. Un errore d'invio non ferma il giro: si registra solo il tipo."""
    if notifier is None or (settings is not None and not settings.enabled):
        return NotifyOutcome(sent=False, disabled=True)
    notification = build_notification(report, report_key)
    try:
        notifier.send(notification)
    except Exception as exc:  # qualunque errore d'invio
        return NotifyOutcome(sent=False, error_type=type(exc).__name__)
    return NotifyOutcome(sent=True)
