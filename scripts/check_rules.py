"""Commit check for this repo's own rules that Ruff, ty and Biome don't cover.

Usage: python3 scripts/check_rules.py FILE.py...   (paths relative to the repo root)

App code, tests and proof-video scripts each get their own rules; imports,
check-skipping comments and docstrings that Ruff can't see are checked everywhere.
Only one rule here can be turned off for a line: SQL001 (raw SQL), with
`# noqa: SQL001 - <why>`.
"""

import ast
import functools
import io
import re
import sys
import tokenize
import tomllib
from collections.abc import Iterator
from pathlib import Path

Problem = tuple[int, str]  # line number, what to do instead

MUTABLE_CALLS = {"dict", "list", "set", "defaultdict", "deque", "Counter", "OrderedDict"}
MODEL_CLIENTS = {"Anthropic", "AsyncAnthropic", "OpenAI", "AsyncOpenAI"}
SECRET_NAME = re.compile(r"(^|_)(key|token|secret|password)$")
DATED_MODEL = re.compile(r"claude-[a-z0-9-]+-20\d{6}")
SUPPRESSION = re.compile(r"#\s*(?:ruff:\s*)?(?:noqa|ty:\s*ignore|type:\s*ignore)", re.IGNORECASE)
# Rule codes or names after the directive, then a reason with at least one real word.
# The reason may start with a one-letter word ("- a lost connection ...").
EXPLAINED = re.compile(
    r"#\s*(?:ruff:\s*)?(?:noqa:\s*[A-Z]+\d+(?:[,\s]+[A-Z]+\d+)*|ty:\s*ignore\[[^\]]+\])"
    r"[\s#:-]+.*?\w{2,}.*",
    re.IGNORECASE,
)
# ty is set to ignore these (respect-type-ignore-comments = false), so they do nothing.
TYPE_IGNORE = re.compile(r"#\s*type:\s*ignore", re.IGNORECASE)
# Raw SQL in a repo that has an ORM. The only check_rules.py rule with an ignore comment,
# because a few jobs (COPY bulk loads) have no ORM form. Ruff keeps the code: lint.external.
RAW_SQL = "SQL001"
# Libraries whose `sleep` is a real fixed wait in a test.
SLEEP_MODULES = ("time", "asyncio", "anyio", "trio")
ORM_PACKAGES = {"sqlalchemy", "sqlmodel", "flask-sqlalchemy"}
SQL_BUILDERS = {
    "sqlalchemy.text",
    "sqlalchemy.sql.text",
    "sqlalchemy.sql.expression.text",
    "sqlmodel.text",
    "sqlalchemy.DDL",
    "sqlalchemy.schema.DDL",
    "sqlalchemy.sql.ddl.DDL",
}
# Fine for a bare name or number (literal_column("total")), raw SQL for anything more,
# such as literal_column("count(*) FILTER (WHERE ...)").
LITERAL_COLUMN = {
    "sqlalchemy.literal_column",
    "sqlalchemy.sql.literal_column",
    "sqlalchemy.sql.expression.literal_column",
    "sqlmodel.literal_column",
}
PLAIN_COLUMN = re.compile(r'\s*("?[\w.]+"?|\*)\s*')
# Calls flagged when their first argument is a statement written as a string. psycopg's
# sql.SQL is here, not above, so pieces such as SQL(", ") aren't flagged.
TAKES_SQL = {"execute", "executemany", "executescript", "copy", "SQL"}
# The first word of a statement passed straight to a database call.
SQL_START = re.compile(
    r"\s*(SELECT|INSERT|UPDATE|DELETE|WITH|COPY|TRUNCATE|MERGE|CREATE|ALTER|DROP|UPSERT|"
    r"VACUUM|ANALYZE|REFRESH|LOCK|GRANT|SET|CALL)\b",
    re.IGNORECASE,
)
# A whole statement in any other string. Uppercase only, so prose such as
# "delete from cache failed" in a log message isn't mistaken for SQL.
SQL_STATEMENT = re.compile(
    r"^\s*(SELECT\s.+?\sFROM\s|INSERT\s+INTO\s|UPDATE\s+\S+\s+SET\s|DELETE\s+FROM\s|"
    r"COPY\s+\S+.*\s(FROM|TO)\s|TRUNCATE\s|MERGE\s+INTO\s|WITH\s+\w+\s+AS\s*\()",
    re.DOTALL,
)


def call_name(node: ast.AST) -> str:
    """`Depends` for `fastapi.Depends(...)`, or an empty string for anything but a call."""
    if not isinstance(node, ast.Call):
        return ""
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def keyword(call: ast.Call, name: str) -> ast.expr | None:
    """The value passed as `name=` in a call, if any."""
    return next((item.value for item in call.keywords if item.arg == name), None)


def is_int(node: ast.expr | None) -> bool:
    """True for an int literal (not a bool)."""
    return isinstance(node, ast.Constant) and type(node.value) is int


def is_own_code(package: str, file: Path) -> bool:
    """True if `package` is a module or package in the project, so not third-party."""
    return any(
        (base / package).is_dir() or (base / f"{package}.py").is_file()
        for folder in file.resolve().parents
        for base in (folder, folder / "src")
    )


# --- Every Python file ---


def check_imports(tree: ast.Module, file: Path) -> Iterator[Problem]:
    """Third-party code must be imported qualified: `import httpx`, not `from httpx import`."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.level or node.module is None:
            continue
        package = node.module.split(".")[0]
        if package in sys.stdlib_module_names or is_own_code(package, file):
            continue
        name = node.names[0].name
        yield node.lineno, f"use `import {node.module}`, then `{node.module}.{name}`"


def check_suppressions(source: str) -> Iterator[Problem]:
    """Every comment that turns a check off names the rule and says why."""
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type != tokenize.COMMENT or not SUPPRESSION.search(token.string):
            continue
        if TYPE_IGNORE.search(token.string):
            yield (
                token.start[0],
                "ty ignores `# type: ignore`; write `# ty: ignore[<rule>] # <why>` instead",
            )
        elif not EXPLAINED.search(token.string):
            yield (
                token.start[0],
                (
                    "this comment turns a check off; name the rule and say why, for example "
                    "`# noqa: S608 - the table name is a constant` or `# ty: ignore[<rule>] # <why>`"
                ),
            )


def definitions(body: list[ast.stmt], private: bool = False) -> Iterator[tuple[ast.AST, bool]]:
    """Each class, function and method, but not functions nested in functions.

    The flag says whether Ruff treats it as private (a leading underscore on it or on a
    class around it), because Ruff's docstring rules only check public names.
    """
    for node in body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            dunder = node.name.startswith("__") and node.name.endswith("__")
            hidden = private or (node.name.startswith("_") and not dunder)
            yield node, hidden
            if isinstance(node, ast.ClassDef):
                yield from definitions(node.body, hidden)


def check_docstrings(tree: ast.Module, file: Path) -> Iterator[Problem]:
    """Docstrings Ruff doesn't ask for: private helpers, and helpers in test files.

    A body of one statement is exempt: it reads as fast as a docstring would.
    Magic methods and functions nested in functions are exempt too.
    """
    test_file = file.name.startswith("test_")
    for node, private in definitions(tree.body):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        if ast.get_docstring(node) is not None or len(node.body) < 2:
            continue
        if node.name.startswith("__") and node.name.endswith("__"):
            continue
        if private or (test_file and not node.name.startswith(("test_", "Test"))):
            yield (
                node.lineno,
                (
                    f"add a docstring to `{node.name}`: what it does, and anything a caller "
                    "can't see from its signature"
                ),
            )


# --- App code ---


def check_globals(tree: ast.Module) -> Iterator[Problem]:
    """No module-level mutable state or settings built at import time."""
    for node in tree.body:
        if not isinstance(node, ast.Assign | ast.AnnAssign) or node.value is None:
            continue
        value = node.value
        if call_name(value).endswith("Settings"):
            yield node.lineno, "don't build settings at import time; use get_settings()"
        literal = isinstance(
            value, ast.List | ast.Dict | ast.Set | ast.ListComp | ast.DictComp | ast.SetComp
        )
        if not literal and call_name(value) not in MUTABLE_CALLS:
            continue
        empty = not any(getattr(value, field, None) for field in ("elts", "keys", "args"))
        empty = empty and not isinstance(value, ast.ListComp | ast.DictComp | ast.SetComp)
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            name = getattr(target, "id", "__")
            if not name.startswith("__") and (empty or not name.isupper()):
                yield (
                    node.lineno,
                    (
                        f"`{name}` is a global that requests could share; keep state in a class "
                        "or dependency (a constant that never changes is fine in UPPER_CASE)"
                    ),
                )


def check_settings(tree: ast.Module, file: Path) -> Iterator[Problem]:
    """Settings live in config.py, secrets are SecretStr, and .env.example lists them."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        is_settings = any(ast.unparse(base).endswith("BaseSettings") for base in node.bases)
        if is_settings and file.name != "config.py":
            yield node.lineno, "settings classes belong in config.py"
        if not is_settings and file.name != "config.py":
            continue
        for field in node.body:
            if not isinstance(field, ast.AnnAssign) or not isinstance(field.target, ast.Name):
                continue
            annotation = ast.unparse(field.annotation)
            if SECRET_NAME.search(field.target.id) and "Secret" not in annotation:
                yield field.lineno, f"type `{field.target.id}` as pydantic.SecretStr"
            documented = any((folder / ".env.example").is_file() for folder in file.parents)
            if "Secret" in annotation and not documented:
                yield (
                    field.lineno,
                    f"add a .env.example that lists `{field.target.id}`, without its value",
                )


def check_http(tree: ast.Module) -> Iterator[Problem]:
    """Named HTTP statuses, built-in SSE, and no exception details sent to the caller."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            first = node.args[0] if node.args and call_name(node) == "HTTPException" else None
            if is_int(keyword(node, "status_code")) or is_int(first):
                yield node.lineno, "use a named status, such as fastapi.status.HTTP_404_NOT_FOUND"
        if isinstance(node, ast.JoinedStr) and node.values:
            start = node.values[0]
            if isinstance(start, ast.Constant) and str(start.value).startswith("data: "):
                yield node.lineno, "don't hand-write SSE; yield fastapi.sse.ServerSentEvent"
        if isinstance(node, ast.ExceptHandler) and node.name:
            calls = (c for c in ast.walk(node) if isinstance(c, ast.Call))
            for call in (c for c in calls if call_name(c) == "HTTPException"):
                names = {n.id for n in ast.walk(call) if isinstance(n, ast.Name)}
                if node.name in names:
                    yield (
                        call.lineno,
                        "don't send the exception to the caller; log it and return a safe message",
                    )


def check_libraries(tree: ast.Module) -> Iterator[Problem]:
    """Current library usage: model client limits, Pydantic v2 names, undated model IDs."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if call_name(node) in MODEL_CLIENTS and not (
                keyword(node, "timeout") and keyword(node, "max_retries")
            ):
                yield node.lineno, "set timeout= and max_retries= on the model client"
            if keyword(node, "populate_by_name"):
                yield node.lineno, "use validate_by_name; it replaced populate_by_name"
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and DATED_MODEL.search(node.value)
        ):
            yield node.lineno, "use the model ID without a date, such as claude-opus-5-5"
        if isinstance(node, ast.FunctionDef) and node.args.args:
            for decorator in node.decorator_list:
                mode = keyword(decorator, "mode") if isinstance(decorator, ast.Call) else None
                if (
                    call_name(decorator) == "model_validator"
                    and isinstance(mode, ast.Constant)
                    and mode.value == "after"
                    and node.args.args[0].arg != "self"
                ):
                    yield node.lineno, 'a model_validator(mode="after") takes self, not cls'


@functools.cache
def declared_packages(folder: Path) -> frozenset[str]:
    """The runtime dependencies in the nearest pyproject.toml at or above `folder`."""
    for base in (folder, *folder.parents):
        pyproject = base / "pyproject.toml"
        if pyproject.is_file():
            project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {})
            extras = project.get("optional-dependencies", {}).values()
            specs = [*project.get("dependencies", []), *(s for group in extras for s in group)]
            names = (re.match(r"[\w.-]+", spec) for spec in specs)
            return frozenset(n[0].lower().replace("_", "-") for n in names if n)
    return frozenset()


def uses_orm(tree: ast.Module, file: Path) -> bool:
    """True if the project depends on SQLAlchemy or SQLModel, or this file imports one."""
    if declared_packages(file.resolve().parent) & ORM_PACKAGES:
        return True
    imported = (
        alias.name if isinstance(node, ast.Import) else node.module or ""
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    )
    return any(name.split(".")[0] in {"sqlalchemy", "sqlmodel"} for name in imported)


def literal_text(node: ast.expr) -> str | None:
    """The text of a string, f-string, `"..." % x`, `"..." + x` or `"...".format(x)`."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(str(v.value) if isinstance(v, ast.Constant) else "x" for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add | ast.Mod):
        return literal_text(node.left)
    if isinstance(node, ast.Call) and call_name(node) == "format":
        return literal_text(getattr(node.func, "value", node.func))
    return None


def check_raw_sql(tree: ast.Module, source: str) -> Iterator[Problem]:
    """No SQL written as strings: build statements with SQLAlchemy, like the rest of the repo."""
    flagged: list[ast.expr] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = call_name(node)
        first = literal_text(node.args[0]) if node.args else None
        if (
            ast.unparse(node.func) in SQL_BUILDERS
            or name == "exec_driver_sql"
            or (
                ast.unparse(node.func) in LITERAL_COLUMN
                and first is not None
                and not PLAIN_COLUMN.fullmatch(first)
            )
            or (name in TAKES_SQL and first is not None and SQL_START.match(first))
        ):
            flagged.append(node)
    inside = {id(child) for node in flagged for child in ast.walk(node)}
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and ast.get_docstring(node) is not None
        and isinstance(node.body[0], ast.Expr)
    }
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant | ast.JoinedStr):
            continue
        if id(node) in inside or id(node) in docstrings:
            continue
        text = literal_text(node)
        if text is not None and SQL_STATEMENT.match(text):
            flagged.append(node)
            inside |= {id(child) for child in ast.walk(node)}
    comments = {
        token.start[0]: token.string
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT
    }
    allowed = re.compile(rf"noqa:[^#]*\b{RAW_SQL}\b", re.IGNORECASE)
    for node in flagged:
        lines = range(node.lineno, (node.end_lineno or node.lineno) + 1)
        if any(allowed.search(comments.get(line, "")) for line in lines):
            continue
        yield (
            node.lineno,
            (
                f"{RAW_SQL}: SQL written as a string in a SQLAlchemy repo; build it with "
                "SQLAlchemy, e.g. sqlalchemy.select() or "
                "sqlalchemy.dialects.postgresql.insert(...).on_conflict_do_nothing(). If it "
                f"truly can't (e.g. COPY), add `# noqa: {RAW_SQL} - <why>`"
            ),
        )


# --- Tests and proof videos ---


def is_check(node: ast.AST) -> bool:
    """True for an assert or a call that checks something, such as expect() or raises()."""
    return isinstance(node, ast.Assert) or call_name(node).startswith(
        ("expect", "assert_", "check_", "raises")
    )


def is_success_status_only(node: ast.AST) -> bool:
    """True for `assert response.status_code == 200`, with nothing else checked."""
    if not isinstance(node, ast.Assert):
        return False
    attributes = {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
    numbers = [
        n.value
        for n in ast.walk(node.test)
        if isinstance(n, ast.Constant)
        and isinstance(n.value, int)
        and not isinstance(n.value, bool)
    ]
    success = any(200 <= number < 300 for number in numbers) or any(
        name.startswith("HTTP_2") for name in attributes
    )
    looks_inside = attributes & {"json", "text", "content", "headers", "cookies"}
    return bool("is_success" in attributes or ("status_code" in attributes and success)) and not (
        looks_inside
    )


def real_sleeps(tree: ast.Module) -> set[str]:
    """The call names in this file that are a library's fixed wait, not a fake clock's hook.

    Only these count: `time.sleep`, `asyncio.sleep` and the like, the bare `sleep` when it
    was imported from one of them, and Playwright's `*.wait_for_timeout`. A fake clock's
    `self.on_sleep(...)` or an injected `sleep` argument is how a test avoids waiting.
    """
    names = {f"{module}.sleep" for module in SLEEP_MODULES}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in SLEEP_MODULES:
            names |= {alias.asname or alias.name for alias in node.names if alias.name == "sleep"}
    return names


def check_tests(tree: ast.Module) -> Iterator[Problem]:
    """Tests check real outcomes: no mocks, no fixed waits, more than a status code."""
    sleeps = real_sleeps(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            arguments = {arg.arg for arg in node.args.args}
            if "mocker" in arguments:
                yield node.lineno, "don't mock; swap in a fake through dependency_overrides"
            if not node.name.startswith("test_"):
                continue
            checks = [n for n in ast.walk(node) if is_check(n)]
            if not checks:
                yield node.lineno, f"`{node.name}` checks nothing; assert what the user would see"
            elif all(is_success_status_only(check) for check in checks):
                yield (
                    node.lineno,
                    f"`{node.name}` only checks the status code; check the result too",
                )
        if isinstance(node, ast.Call):
            called = ast.unparse(node.func)
            if called in sleeps or called.endswith(".wait_for_timeout"):
                yield node.lineno, "don't wait a fixed time in a test; wait for the result itself"
            if call_name(node).startswith(("assert_called", "assert_awaited", "assert_not_called")):
                yield node.lineno, "don't check that a mock was called; check the outcome"


def check_browser(tree: ast.Module) -> Iterator[Problem]:
    """Browser code finds elements by role or label and fakes only /api responses."""
    if not any(
        isinstance(node, ast.Import) and any(n.name.startswith("playwright") for n in node.names)
        for node in tree.body
    ):
        return
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = call_name(node)
        if name == "locator" or name.startswith("query_selector"):
            yield node.lineno, "find elements by role or label: get_by_role(), get_by_label()"
        first = node.args[0] if node.args else None
        if name == "route" and isinstance(first, ast.Constant) and "/api" not in str(first.value):
            yield node.lineno, "fake only the /api responses in a browser test"


def check_proof(tree: ast.Module) -> Iterator[Problem]:
    """A proof-video script has a flow() with at least one expect() and chapter()."""
    flow = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "flow"), None)
    if flow is None:
        yield 1, "a proof script needs a flow() function"
        return
    for needed in ("expect", "chapter"):
        if not any(call_name(node) == needed for node in ast.walk(flow)):
            yield flow.lineno, f"flow() needs at least one {needed}() call"


def find_problems(file: Path) -> list[Problem]:
    """Every rule that applies to this file, sorted by line."""
    source = file.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(file))
    problems = [*check_imports(tree, file), *check_suppressions(source), *check_browser(tree)]
    problems += check_docstrings(tree, file)
    if file.name.startswith("proof_"):
        problems += check_proof(tree)
    elif file.name.startswith(("test_", "conftest")) or {"tests", "e2e_tests"} & set(file.parts):
        problems += check_tests(tree)
    else:
        # Migrations run SQL by design (op.execute); tests may TRUNCATE in fixtures.
        if not {"migrations", "alembic"} & set(file.parts) and uses_orm(tree, file):
            problems += check_raw_sql(tree, source)
        if file.parts[0] == "scripts":
            return sorted(problems)
        problems += check_globals(tree)
        problems += check_settings(tree, file)
        problems += check_http(tree)
        problems += check_libraries(tree)
    return sorted(problems)


if __name__ == "__main__":
    report = [
        f"{name}:{line}: {message}"
        for name in sys.argv[1:]
        for line, message in find_problems(Path(name))
    ]
    if report:
        sys.exit("\n".join(report))
