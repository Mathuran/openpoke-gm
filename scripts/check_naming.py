#!/usr/bin/env python3
"""Structural naming checks that ruff cannot express (docs/NAMING.md, section A). Stdlib only, no baseline: it passes.

N1  a `get_<x>()` accessor that returns a class instance is named after the class (`get_inbox() -> Inbox` is wrong)
N2  no `Stub*` classes in tests: a minimal double is a `Fake*` (the repo-shipped mock is a `Mock*`)
N3  tests use `monkeypatch`, not `unittest.mock`
N4  `make_*` is `build_*`; `clear_all` is `clear`; `get_*schemas` / `get_*system_prompt` build a value, so `build_*`
N5  every non-empty `__init__.py` declares `__all__`
N6  environment variables read by the code are `OPENPOKE_*` or a listed third-party name
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

THIRD_PARTY_ENV = re.compile(r"^(OPENROUTER_\w+|COMPOSIO_\w+|UPDATE_GOLDEN)$")
# Names still read under their legacy spelling until the rename lands; delete each entry with its migration.
LEGACY_ENV = {
    "MOCK_GMAIL_STATE_PATH",
    "MOCK_GMAIL_SEED",
    "MOCK_GMAIL_STRICT",
    "MOCK_GMAIL_AUTO_CONNECT",
    "MOCK_GMAIL_PUBLIC_URL",
    "MOCK_GMAIL_USER_NAME",
    "MOCK_GMAIL_USER_EMAIL",
}
ENV_READERS = {"env", "getenv"}
SYSTEM_ENV = {"HOME", "PATH", "PORT", "HOST", "CI", "TZ", "PYTHONPATH"}
BUILDER_GETTERS = re.compile(r"^get_(\w+_)?(schemas|schema|system_prompt)$")


def snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()


def python_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [ROOT / n for n in out.splitlines() if not n.startswith("benchmarks/reports/")]


def is_test(path: Path) -> bool:
    return path.name.startswith("test_") or path.name == "conftest.py"


def returned_class(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """The class name in `-> Cls` or `-> Cls | None`, when it looks like a class."""
    ann = node.returns
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        left, right = ann.left, ann.right
        if isinstance(right, ast.Constant) and right.value is None:
            ann = left
    if isinstance(ann, ast.Name) and ann.id[:1].isupper() and not ann.id.isupper():
        return ann.id
    return None


def env_name(call: ast.Call) -> str | None:
    func = call.func
    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
    reads_environ = name == "get" and isinstance(func, ast.Attribute) and ast.unparse(func.value) == "os.environ"
    if not (reads_environ or name in ENV_READERS):
        return None
    if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
        value = call.args[0].value
        return value if re.fullmatch(r"[A-Z][A-Z0-9_]+", value) else None
    return None


Finding = tuple[ast.AST, str, str]  # node, rule, message


def declares_all(tree: ast.Module) -> bool:
    for node in tree.body:
        targets = (
            node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        )
        if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
            return True
    return False


def function_findings(node: ast.FunctionDef | ast.AsyncFunctionDef, in_server: bool) -> list[Finding]:
    name = node.name
    found: list[Finding] = []
    takes_nothing = not node.args.args and not node.args.kwonlyargs
    cls = returned_class(node) if name.startswith("get_") and takes_nothing and in_server else None
    if cls and name != f"get_{snake(cls)}":
        found.append((node, "N1", f"{name}() returns {cls}: name it get_{snake(cls)}()"))
    if BUILDER_GETTERS.match(name):
        found.append((node, "N4", f"{name} builds a value: use build_{name[4:]}"))
    if name.startswith("make_"):
        found.append((node, "N4", f"{name}: use build_{name[5:]}"))
    if name == "clear_all":
        found.append((node, "N4", "clear_all: use clear"))
    return found


def imports_unittest_mock(node: ast.Import | ast.ImportFrom) -> bool:
    module = node.module if isinstance(node, ast.ImportFrom) else None
    names = [a.name for a in node.names]
    return module == "unittest.mock" or "unittest.mock" in names or (module == "unittest" and "mock" in names)


def env_finding(node: ast.Call) -> Finding | None:
    var = env_name(node)
    if var is None or var.startswith("OPENPOKE_") or THIRD_PARTY_ENV.match(var) or var in LEGACY_ENV | SYSTEM_ENV:
        return None
    return node, "N6", f"environment variable {var}: use OPENPOKE_<AREA>_<NAME>"


def node_findings(node: ast.AST, rel: str, testing: bool) -> list[Finding]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return function_findings(node, rel.startswith("server/") and not rel.startswith("server/routes/"))
    if isinstance(node, ast.ClassDef) and testing and node.name.startswith("Stub"):
        return [(node, "N2", f"{node.name}: a minimal test double is a Fake*, not a Stub*")]
    if isinstance(node, (ast.Import, ast.ImportFrom)) and testing and imports_unittest_mock(node):
        return [(node, "N3", "tests use monkeypatch, not unittest.mock")]
    if isinstance(node, ast.Call):
        return [f for f in [env_finding(node)] if f]
    return []


def check(path: Path) -> list[str]:
    rel = path.relative_to(ROOT).as_posix()
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    problems: list[str] = []
    if path.name == "__init__.py" and text.strip() and not declares_all(tree):
        problems.append(f"{rel}:1 N5: __init__.py has no __all__")
    for node in ast.walk(tree):
        problems.extend(
            f"{rel}:{getattr(n, 'lineno', 1)} {rule}: {msg}" for n, rule, msg in node_findings(node, rel, is_test(path))
        )
    return problems


def main() -> int:
    problems: list[str] = []
    for path in python_files():
        if path.is_file():
            problems.extend(check(path))
    if problems:
        print("\n".join(sorted(problems)))
        print(f"\nnaming: {len(problems)} finding(s). See docs/NAMING.md, section A.")
        return 1
    print("naming OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
