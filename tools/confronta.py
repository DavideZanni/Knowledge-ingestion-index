"""Confronta il progetto originale (sul PC) con questa copia, senza modificare niente.

Uso, dalla cartella `ingestion_v2` del PC:

    python -B C:\\copie\\Knowledge-ingestion-index\\tools\\confronta.py . C:\\copie\\Knowledge-ingestion-index

Con `--file src/ingestion/llm.py`: solo quel file, tutte le differenze e i testi interi.

Per i file `.py` confronta la struttura, non le righe (la copia è riscritta): import, costanti,
classi con basi e campi, funzioni con argomenti e default, e dentro ogni funzione i letterali, le
chiamate, gli errori sollevati e catturati e quanti `if`, cicli, `try` e `return` ci sono. Per gli
altri file (prompt, toml, Markdown) confronta le righe e mostra solo i numeri.

A schermo non escono mai valori sospetti: un letterale con 6 o più cifre, o con una parola di
`valori.txt` (facoltativo, terzo argomento, una parola per riga), diventa `<VALORE>`. I letterali
della copia con `VALORE_SUL_PC` sono attesi e non contano. Solo libreria standard.
"""

import ast
import re
import sys
from collections import Counter
from pathlib import Path

PARTS = ("src/ingestion", "prompts")
SINGLE = ("pyproject.toml", "Dockerfile", ".dockerignore")
SKIP_DIRS = {"__pycache__", ".venv", ".git", "data", "runs"}
PLACEHOLDER = "VALORE_SUL_PC"
MAX_LINES = 12  # righe di differenze al massimo per file
_LONG_NUMBER = re.compile(r"\d{6,}")
_COUNTED = {
    "if": (ast.If, ast.IfExp),
    "for": (ast.For, ast.AsyncFor, ast.comprehension),
    "while": (ast.While,),
    "try": (ast.Try,),
    "return": (ast.Return,),
    "raise": (ast.Raise,),
}


class Masker:
    def __init__(self, words: list[str]) -> None:
        self.words = [word for word in words if word]
        self.width = 70  # con --file: 400

    def hide(self, text: str) -> str:
        if _LONG_NUMBER.search(text) or any(word in text for word in self.words):
            return "<VALORE>"
        return text

    def __call__(self, text: str) -> str:
        text = self.hide(text)
        return text if len(text) <= self.width else text[: self.width - 3] + "..."


def _files(root: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for part in PARTS:
        base = root / part
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if path.is_file() and not SKIP_DIRS.intersection(path.relative_to(root).parts):
                found[path.relative_to(root).as_posix()] = path
    for name in SINGLE:
        if (root / name).is_file():
            found[name] = root / name
    return found


def _text(node: ast.AST | None) -> str:
    return "" if node is None else ast.unparse(node)


def _is_docstring(node: ast.AST, parent: ast.AST) -> bool:
    body = getattr(parent, "body", None)
    return (
        isinstance(body, list)
        and bool(body)
        and body[0] is node
        and isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _literals(node: ast.AST) -> Counter[str]:
    """Letterali (stringhe e numeri) dentro `node`, senza docstring e senza i figli definiti
    a parte (funzioni e classi annidate)."""
    found: Counter[str] = Counter()

    def visit(current: ast.AST, parent: ast.AST | None) -> None:
        if parent is not None and _is_docstring(current, parent):
            return
        if isinstance(current, ast.Constant) and isinstance(current.value, str | int | float):
            if not isinstance(current.value, bool):
                found[repr(current.value)] += 1
        for child in ast.iter_child_nodes(current):
            if not isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                visit(child, current)

    for child in ast.iter_child_nodes(node):
        if not isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            visit(child, node)
    return found


def _calls(node: ast.AST) -> Counter[str]:
    found: Counter[str] = Counter()
    for item in ast.walk(node):
        if isinstance(item, ast.Call):
            func = item.func
            name = func.attr if isinstance(func, ast.Attribute) else _text(func)
            found[name] += 1
    return found


def _errors(node: ast.AST) -> tuple[set[str], set[str]]:
    raised, caught = set(), set()
    for item in ast.walk(node):
        if isinstance(item, ast.Raise) and item.exc is not None:
            exc = item.exc.func if isinstance(item.exc, ast.Call) else item.exc
            raised.add(_text(exc))
        if isinstance(item, ast.ExceptHandler):
            caught.add(_text(item.type) or "(tutte)")
    return raised, caught


def _shape(node: ast.AST) -> dict[str, int]:
    counts = dict.fromkeys(_COUNTED, 0)
    for item in ast.walk(node):
        for name, kinds in _COUNTED.items():
            if isinstance(item, kinds):
                counts[name] += 1
    return counts


def _signature(func: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """Nome, argomenti, default e decoratori; senza tipi (non cambiano il comportamento)."""
    args = func.args
    plain = ast.arguments(
        posonlyargs=[ast.arg(arg=item.arg) for item in args.posonlyargs],
        args=[ast.arg(arg=item.arg) for item in args.args],
        vararg=ast.arg(arg=args.vararg.arg) if args.vararg else None,
        kwonlyargs=[ast.arg(arg=item.arg) for item in args.kwonlyargs],
        kw_defaults=args.kw_defaults,
        kwarg=ast.arg(arg=args.kwarg.arg) if args.kwarg else None,
        defaults=args.defaults,
    )
    decorators = "".join(f"@{_text(item)} " for item in func.decorator_list)
    return f"{decorators}{func.name}({_text(plain)})"


def _describe_function(func: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, object]:
    raised, caught = _errors(func)
    return {
        "firma": _signature(func),
        "letterali": _literals(func),
        "chiamate": _calls(func),
        "solleva": raised,
        "cattura": caught,
        "forma": _shape(func),
    }


def _describe(tree: ast.Module) -> dict[str, dict[str, object]]:
    """Voce per voce: `import`, `costante NOME`, `classe NOME`, `funzione NOME`,
    `metodo CLASSE.NOME`."""
    items: dict[str, dict[str, object]] = {}
    imports: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import | ast.ImportFrom):
            module = getattr(node, "module", None) or ""
            for alias in node.names:
                imports.add(f"{module}.{alias.name}" if module else alias.name)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [
                item
                for target in targets
                for item in (target.elts if isinstance(target, ast.Tuple) else [target])
            ]
            for target in names:
                items[f"costante {_text(target)}"] = {
                    "tipo": _text(getattr(node, "annotation", None)),
                    "letterali": _literals(node),
                    "chiamate": _calls(node),
                }
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            items[f"funzione {node.name}"] = _describe_function(node)
        elif isinstance(node, ast.ClassDef):
            fields = []
            for child in node.body:
                if isinstance(child, ast.AnnAssign):
                    fields.append(
                        f"{_text(child.target)}: {_text(child.annotation)}"
                        + (f" = {_text(child.value)}" if child.value is not None else "")
                    )
                elif isinstance(child, ast.Assign):
                    fields.append(f"{_text(child.targets[0])} = {_text(child.value)}")
                elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                    items[f"metodo {node.name}.{child.name}"] = _describe_function(child)
            items[f"classe {node.name}"] = {
                "basi": [_text(base) for base in node.bases]
                + [f"{kw.arg}={_text(kw.value)}" for kw in node.keywords],
                "decoratori": [_text(item) for item in node.decorator_list],
                "campi": fields,
            }
    items["import"] = {"nomi": imports}
    return items


def _counter_diff(original: Counter[str], copy: Counter[str], mask: Masker) -> list[str]:
    placeholders = sum(value for key, value in copy.items() if PLACEHOLDER in key)
    copy = Counter({key: value for key, value in copy.items() if PLACEHOLDER not in key})
    only_original = original - copy
    # Ogni VALORE_SUL_PC della copia sta al posto di un valore vero: quelli non si mostrano.
    for key in sorted(only_original):
        while placeholders and only_original[key]:
            only_original[key] -= 1
            placeholders -= 1
    only_original = +only_original
    only_copy = copy - original
    out = []
    if only_original:
        out.append("solo nell'originale: " + ", ".join(sorted(mask(k) for k in only_original)))
    if only_copy:
        out.append("solo nella copia: " + ", ".join(sorted(mask(k) for k in only_copy)))
    return out


def _compare_item(
    name: str, original: dict[str, object], copy: dict[str, object], mask: Masker
) -> list[str]:
    out = []
    for key, value in original.items():
        other = copy.get(key)
        if isinstance(value, Counter):
            assert isinstance(other, Counter)
            out += [f"{name}, {key} {line}" for line in _counter_diff(value, other, mask)]
        elif isinstance(value, set):
            assert isinstance(other, set)
            if value - other:
                out.append(f"{name}, {key}: manca nella copia {', '.join(sorted(value - other))}")
            if other - value:
                out.append(f"{name}, {key}: in più nella copia {', '.join(sorted(other - value))}")
        elif isinstance(value, dict):
            assert isinstance(other, dict)
            diff = [f"{k} {value[k]} contro {other[k]}" for k in value if value[k] != other[k]]
            if diff:
                out.append(f"{name}, {key} (originale contro copia): " + "; ".join(diff))
        elif value != other:
            out.append(
                f"{name}, {key}:\n      originale: {mask.hide(str(value))}"
                f"\n      copia:     {mask.hide(str(other))}"
            )
    return out


def compare_python(original: Path, copy: Path, mask: Masker) -> list[str]:
    try:
        left = _describe(ast.parse(original.read_text("utf-8")))
    except SyntaxError as exc:
        return [f"l'originale non si legge: riga {exc.lineno}"]
    try:
        right = _describe(ast.parse(copy.read_text("utf-8")))
    except SyntaxError as exc:
        return [f"ERRORE DI SINTASSI nella copia: riga {exc.lineno}"]
    out = []
    for name in left:
        if name not in right:
            out.append(f"MANCA nella copia: {name}")
        else:
            out += _compare_item(name, left[name], right[name], mask)
    out += [f"IN PIÙ nella copia: {name}" for name in right if name not in left]
    return out


def compare_text(original: Path, copy: Path) -> list[str]:
    left = original.read_text("utf-8", errors="replace").splitlines()
    right = copy.read_text("utf-8", errors="replace").splitlines()
    lines = [
        number + 1
        for number in range(max(len(left), len(right)))
        if (left[number] if number < len(left) else None)
        != (right[number] if number < len(right) else None)
        and PLACEHOLDER not in (right[number] if number < len(right) else "")
    ]
    if not lines:
        return []
    shown = ",".join(str(number) for number in lines[:15])
    return [f"righe diverse: {len(lines)} (righe {len(left)} contro {len(right)}), prime: {shown}"]


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    only: str | None = None
    if "--file" in argv:
        at = argv.index("--file")
        only = argv[at + 1].replace("\\", "/")
        argv = argv[:at] + argv[at + 2 :]
    if len(argv) not in (2, 3):
        print(__doc__)
        return 2
    original_root, copy_root = Path(argv[0]), Path(argv[1])
    words = []
    if len(argv) == 3:
        words = Path(argv[2]).read_text("utf-8").splitlines()
    mask = Masker([word.strip() for word in words])
    limit = MAX_LINES
    if only is not None:
        mask.width, limit = 400, 10_000  # un file solo: tutte le differenze, testi interi

    left, right = _files(original_root), _files(copy_root)
    missing = sorted(name for name in left if name not in right)
    equal, different = 0, 0
    for name in sorted(left):
        if name in missing or (only is not None and name != only):
            continue
        if name.endswith(".py"):
            diff = compare_python(left[name], right[name], mask)
        else:
            diff = compare_text(left[name], right[name])
        if not diff:
            equal += 1
            continue
        different += 1
        print(f"\n== DIVERSO {name}")
        for line in diff[:limit]:
            print(f"   - {line}")
        if len(diff) > limit:
            print(f"   ... e altre {len(diff) - limit} differenze (tutte: --file {name})")
    if only is not None:
        return 0
    if missing:
        print(f"\n== MANCANO nella copia ({len(missing)}):")
        print("   " + ", ".join(missing))
    extra = sorted(name for name in right if name not in left)
    if extra:
        print(f"\n== IN PIÙ nella copia ({len(extra)}): " + ", ".join(extra))
    print(f"\nCONFRONTO: uguali {equal}, diversi {different}, mancanti {len(missing)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
