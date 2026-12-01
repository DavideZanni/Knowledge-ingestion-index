"""Comando `knowledge-index`.

    knowledge-index costruisci --programma civil --da CARTELLA --a CARTELLA_NUOVA
    knowledge-index costruisci --formato ingestion --programma civil --da USCITA_INGESTION --a NUOVA
    knowledge-index pubblica   --programma civil --da CARTELLA --cartella-store BUCKET_FINTO
    knowledge-index pubblica   --programma civil --da CARTELLA --bucket NOME --base "Manufacturing AI/cv3/"

Codici di uscita: 0 riuscito; 1 indice non valido, calo bloccato o puntatore conteso;
2 argomenti o cartelle non validi.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ingestion.knowledge.build import PROGRAMS, KnowledgeIndex, build_index, parse_aliases
from ingestion.knowledge.ingestion import read_ingestion_folder
from ingestion.knowledge.publish import find_orphans, publish_index, remove_orphan
from ingestion.knowledge.sources import ALIASES_FILE, read_folder
from ingestion.knowledge.stores import LocalDirStore, S3Store, Store
from ingestion.knowledge.text import (
    DEFAULT_DOCUMENT_CODE,
    DEFAULT_LONG_TASK_LINES,
    DEFAULT_TASK_CODE,
    DEFAULT_TOC_LINE,
    TaskRules,
)

REPORT_MD = "rapporto_indice.md"
REPORT_JSON = "rapporto_indice.json"


class UsageError(Exception):
    """Argomenti o cartelle non validi: uscita 2."""


def load_rules(path: Path | None) -> TaskRules:
    """`regole.json`: {"codice_task": regex, "riga_sommario": regex o null, "avviso_righe": N,
    "codice_documento": regex o null}."""
    if path is None:
        return TaskRules()
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UsageError(f"regole non leggibili: {path} ({type(exc).__name__})") from exc
    if not isinstance(loaded, dict):
        raise UsageError("regole: atteso un oggetto JSON")
    try:
        return TaskRules(
            task_code=loaded.get("codice_task", DEFAULT_TASK_CODE),
            toc_line=loaded.get("riga_sommario", DEFAULT_TOC_LINE),
            long_task_lines=int(loaded.get("avviso_righe", DEFAULT_LONG_TASK_LINES)),
            document_code=loaded.get("codice_documento", DEFAULT_DOCUMENT_CODE),
        )
    except (TypeError, ValueError) as exc:
        raise UsageError(str(exc)) from exc


def _print(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _source(args: argparse.Namespace) -> Path:
    source = Path(args.da).resolve()
    if not source.is_dir():
        raise UsageError(f"cartella sorgente non trovata: {source}")
    return source


def _build(args: argparse.Namespace, source: Path) -> KnowledgeIndex:
    reader = read_ingestion_folder if args.formato == "ingestion" else read_folder
    entries, skipped = reader(source, args.programma)
    aliases_path = Path(args.alias) if args.alias else source / ALIASES_FILE
    aliases = parse_aliases(aliases_path.read_bytes() if aliases_path.is_file() else None)
    version = args.versione or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return build_index(
        args.programma,
        entries,
        version=version,
        aliases=aliases,
        rules=load_rules(Path(args.regole) if args.regole else None),
        skipped=skipped,
    )


def _costruisci(args: argparse.Namespace) -> int:
    source = _source(args)
    out = Path(args.a).resolve()
    if out.is_relative_to(source):
        raise UsageError("la cartella di destinazione non può stare dentro la sorgente")
    if out.exists() and any(out.iterdir()):
        raise UsageError(f"la cartella di destinazione non è vuota: {out}")
    index = _build(args, source)
    for path, data in index.files.items():
        target = out / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (out / REPORT_MD).write_text(index.report.render(), encoding="utf-8")
    (out / REPORT_JSON).write_text(
        json.dumps(index.report.to_json(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    _print(index.report.to_json())
    return 0


def _store(args: argparse.Namespace) -> Store:
    if args.cartella_store:
        return LocalDirStore(Path(args.cartella_store))
    try:
        import boto3
    except ImportError as exc:
        raise UsageError("per --bucket serve boto3: installa con `uv sync --extra aws`") from exc
    return S3Store(boto3.client("s3"), args.bucket, base=args.base)


def _pubblica(args: argparse.Namespace) -> int:
    source = _source(args)
    store = _store(args)
    index = _build(args, source)
    result = publish_index(
        store,
        args.radice,
        index,
        max_drop_percent=args.max_calo,
        keep=args.tieni,
        workers=args.paralleli,
    )
    if args.rapporto:
        Path(args.rapporto).write_text(index.report.render(), encoding="utf-8")
    _print(
        {
            "stato": result.status,
            "versione": result.version,
            "precedente": result.previous,
            "documenti": result.documents,
            "versioni_rimosse": list(result.removed),
            "conteggi": index.report.counts(),
        }
    )
    return 0 if result.status in {"published", "unchanged"} else 1


def _orfane(args: argparse.Namespace) -> int:
    store = _store(args)
    if args.rimuovi:
        removed = remove_orphan(
            store,
            args.radice,
            args.rimuovi,
            confirm_stopped=args.processo_fermo,
            min_age_minutes=args.eta_minima,
        )
        _print({"stato": "rimossa", "versione": args.rimuovi, "file_rimossi": removed})
        return 0
    _print(
        {
            "orfane": [
                {
                    "versione": item.version,
                    "prenotata": item.reserved,
                    "creata": item.created,
                    "stato": item.state,
                    "ferma": item.stopped,
                    "file": item.files,
                }
                for item in find_orphans(store, args.radice)
            ]
        }
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="knowledge-index", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="comando", required=True)

    def common(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--programma", choices=PROGRAMS, required=True)
        sub.add_argument("--da", required=True, help="Cartella dei documenti (.md, .json).")
        sub.add_argument(
            "--formato",
            choices=("cartella", "ingestion"),
            default="cartella",
            help="cartella: .md/.json convertiti; ingestion: output di ingestion_v2.",
        )
        sub.add_argument("--alias", help="aliases.json (predefinito: quello nella sorgente).")
        sub.add_argument("--regole", help="regole.json per riconoscere i titoli dei task.")
        sub.add_argument("--versione", help="Nome della versione (predefinito: data e ora UTC).")

    build = commands.add_parser("costruisci", help="Scrive l'indice e il rapporto in una cartella.")
    common(build)
    build.add_argument("--a", required=True, help="Cartella nuova o vuota.")
    build.set_defaults(handler=_costruisci)

    publish = commands.add_parser(
        "pubblica", help="Pubblica l'indice con il puntatore current.json."
    )
    common(publish)
    where = publish.add_mutually_exclusive_group(required=True)
    where.add_argument("--cartella-store", help="Cartella con la forma del bucket (prove).")
    where.add_argument("--bucket", help="Bucket S3 (serve boto3).")
    publish.add_argument(
        "--base", default="", help="Prefisso nel bucket, es. 'Manufacturing AI/cv3/'."
    )
    publish.add_argument("--radice", required=True, help="Es. knowledge/civil")
    publish.add_argument("--max-calo", type=int, default=10, help="Calo massimo in percentuale.")
    publish.add_argument("--tieni", type=int, default=3, help="Versioni da tenere.")
    publish.add_argument("--paralleli", type=int, default=8, help="Caricamenti contemporanei.")
    publish.add_argument("--rapporto", help="Dove scrivere il rapporto in markdown.")
    publish.set_defaults(handler=_pubblica)

    orphans = commands.add_parser(
        "orfane", help="Elenca (o toglie) le versioni prenotate o scritte e mai puntate."
    )
    where = orphans.add_mutually_exclusive_group(required=True)
    where.add_argument("--cartella-store", help="Cartella con la forma del bucket (prove).")
    where.add_argument("--bucket", help="Bucket S3 (serve boto3).")
    orphans.add_argument("--base", default="", help="Prefisso nel bucket.")
    orphans.add_argument("--radice", required=True, help="Es. knowledge/civil")
    orphans.add_argument("--rimuovi", metavar="VERSIONE", help="Toglie questa versione orfana.")
    orphans.add_argument(
        "--processo-fermo",
        action="store_true",
        help="Conferma che nessuna pubblicazione è in corso: serve per togliere una versione "
        "il cui stato non dice che il giro si è fermato.",
    )
    orphans.add_argument(
        "--eta-minima",
        type=int,
        default=60,
        help="Con --processo-fermo: minuti minimi dalla prenotazione.",
    )
    orphans.set_defaults(handler=_orfane)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(encoding="utf-8")
    args = _parser().parse_args(argv)
    try:
        code: int = args.handler(args)
        return code
    except UsageError as exc:
        _print({"errore": str(exc)})
        return 2
    except ValueError as exc:
        _print({"errore": str(exc)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
