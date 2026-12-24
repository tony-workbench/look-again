"""docs/api.md lists every route and every error code of the three services, and nothing else."""

import re
from pathlib import Path

import pytest

from lookagain import distributor, fal_openai, schemas, web, web_guard

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "docs/api.md").read_text()
CONSOLE, SUPPLIER, CONVERTER = PAGE.split("\n## ")[1:]
SERVICES = [
    pytest.param(CONSOLE, web.app, "web*.py", id="console"),
    pytest.param(SUPPLIER, distributor.app, "distributor.py", id="supplier"),
    pytest.param(CONVERTER, fal_openai.app, "fal_openai.py", id="converter"),
]


def rows(part: str) -> dict[tuple[str, str], list[str]]:
    """(method, path) -> the row's other cells."""
    found = re.findall(r"^\| `(GET|POST|DELETE) (\S+)` \|(.*)\|$", part, re.M)
    return {(m, p): [c.strip() for c in rest.split("|")] for m, p, rest in found}


def shape(schema: dict) -> str:
    return schema.get("$ref", "").split("/")[-1]


@pytest.mark.parametrize("part, app, _", SERVICES)
def test_the_routes_and_what_goes_in_and_out(part, app, _):
    table, real = rows(part), {}
    for path, methods in app.openapi()["paths"].items():
        for method, about in methods.items():
            real[method.upper(), path] = about
    assert set(table) == set(real)
    for route, about in real.items():
        _does, asks, answers = table[route]
        body = shape(about.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {}))
        assert body in asks, route
        for q in about.get("parameters", []):
            assert q["in"] == "path" or f"`{q['name']}`" in asks, route
        good = next(r for code, r in about["responses"].items() if code.startswith("2"))
        answer = good.get("content", {}).get("application/json", {}).get("schema", {})
        assert shape(answer) in answers, route
        if answer.get("type") == "array":
            assert answers == "list", route


@pytest.mark.parametrize("part, _app, files", SERVICES)
def test_the_error_codes(part, _app, files):
    code = "\n".join(p.read_text() for p in (ROOT / "lookagain").glob(files))
    used = {
        *re.findall(r'\b[45]\d\d,\s+"([A-Z][A-Z_]+)"', code),
        *re.findall(r'_error", "([A-Z][A-Z_]+)"', code),
    }
    told = set(re.findall(r"`([A-Z][A-Z_]{5,})`", part.split("| Status | Code")[1]))
    assert not used - told
    known = (ROOT / "lookagain/schemas.py").read_text() + code
    assert not {c for c in told if f'"{c}"' not in known}


def test_the_routes_a_phone_may_use():
    marked = {path for (_, path), cells in rows(CONSOLE).items() if cells[0].startswith("**phone**")}
    allowed = {p for _, p in rows(CONSOLE) if web_guard.PHONE_PATHS.fullmatch(p.replace("{ask_id}", "x"))}
    assert marked == allowed


def test_the_error_body():
    assert set(schemas.ErrorOut.model_fields) == {"detail", "code"}
