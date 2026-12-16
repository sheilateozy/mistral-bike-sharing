"""Commit check: load the FastAPI app and check its routes against the coding skill's rules.

Usage, from the backend folder: uv run python ../scripts/check_api.py
"""

import importlib
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import fastapi.datastructures
import fastapi.routing
import pydantic


def models_in(annotation: Any) -> set[type[pydantic.BaseModel]]:
    """Every Pydantic model named in a type, such as Note in `list[Note] | None`."""
    if isinstance(annotation, type) and issubclass(annotation, pydantic.BaseModel):
        return {annotation}
    parts = getattr(annotation, "__args__", ())
    return {model for part in parts for model in models_in(part)}


def check_route(route: fastapi.routing.RouteContext) -> Iterator[str]:
    """What one route breaks: the /api prefix, strict input models, a response schema."""
    path = route.path or ""
    if path != "/api" and not path.startswith("/api/"):
        yield "start the path with /api, so the frontend's proxy finds it"

    body = route.body_field.field_info.annotation if route.body_field else None
    for model in models_in(body):
        if model.model_config.get("extra") != "forbid":
            yield f'add `model_config = pydantic.ConfigDict(extra="forbid")` to {model.__name__}'
    for model in models_in(body) & models_in(route.response_model):
        yield f"split {model.__name__} into an input model and an output model"

    # No body to describe: an explicit response class (such as SSE or a file), or a 204.
    default_class = isinstance(route.response_class, fastapi.datastructures.DefaultPlaceholder)
    if route.response_model is None and default_class and route.status_code != 204:
        yield "add a return type, so the response has a schema"


def declared_dependencies(project: dict[str, Any]) -> list[str]:
    """Every dependency the project declares: its main ones, each extra and each uv group.

    A project may keep FastAPI out of its main dependencies on purpose, for example in a
    `web` group, so another image built from the same package doesn't carry it.
    `{ include-group = ... }` entries are tables, not dependencies, so they're skipped.
    """
    main = project.get("project", {})
    lists = [
        main.get("dependencies", []),
        *main.get("optional-dependencies", {}).values(),
        *project.get("dependency-groups", {}).values(),
    ]
    return [item for items in lists for item in items if isinstance(item, str)]


def load_app(project: dict[str, Any]) -> fastapi.FastAPI:
    """Import the app named by `[tool.fastapi] entrypoint`, or exit saying how to add it."""
    entrypoint = project.get("tool", {}).get("fastapi", {}).get("entrypoint")
    if entrypoint is None:
        sys.exit('pyproject.toml: add [tool.fastapi] with entrypoint = "app.main:app"')
    module, _, name = entrypoint.partition(":")
    sys.path.insert(0, str(Path.cwd()))
    return getattr(importlib.import_module(module), name or "app")


def main() -> None:
    """Check every API route of the app in the current folder; exit 1 listing the problems."""
    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    problems = []
    if not any("fastapi[standard]" in item for item in declared_dependencies(project)):
        problems.append("pyproject.toml: depend on fastapi[standard]; plain fastapi has no CLI")
    app = load_app(project)
    for route in fastapi.routing.iter_route_contexts(app.routes):
        if isinstance(route.original_route, fastapi.routing.APIRoute):
            methods = ",".join(sorted(route.methods or ()))
            problems += [f"{methods} {route.path}: {text}" for text in check_route(route)]
    if problems:
        sys.exit("\n".join(problems))


if __name__ == "__main__":
    main()
