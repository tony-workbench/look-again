"""The working rules name only things that exist, stay short, and lead to every document."""

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RULES = ("AGENTS.md", "CONTRIBUTING.md", "RELEASE.md")
# made by a run or an install, so a fresh clone does not have them
MADE = ("runs/", ".env", ".venv/", "node_modules", "../", "report.json", "tests/test_new.py", "exams/blind-")


def named(text: str) -> set[str]:
    """Every path in backticks or in a command block: something with a folder or a known ending."""
    spans = re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", "", text, flags=re.S))
    words = [w for s in [*spans, *re.findall(r"```\w*\n(.*?)```", text, flags=re.S)] for w in s.split()]
    path = re.compile(r"\.?[\w.*-]+(/[\w.*-]*)+|[\w-]+\.(md|py|sh|toml|json|yml|sha256)")
    return {w.strip("(),;:") for w in words if path.fullmatch(w.strip("(),;:"))}


@pytest.mark.parametrize("name", RULES)
def test_every_path_named_exists(name):
    def there(p: str) -> bool:
        return bool([*ROOT.glob(p.rstrip("/"))] or [*ROOT.glob(f"*/{p}")] or [*ROOT.glob(f"exams/**/{p}")])

    found = {p for p in named((ROOT / name).read_text()) if not p.startswith(MADE) and not p.startswith("origin/")}
    assert len(found) > 3
    assert not sorted(p for p in found if not there(p))


@pytest.mark.parametrize("name", RULES)
def test_every_module_run_by_a_command_exists(name):
    modules = re.findall(r"python -m (lookagain[\w.]*)", (ROOT / name).read_text())
    assert not [m for m in modules if not (ROOT / (m.replace(".", "/") + ".py")).exists()]


def test_the_agent_page_is_short_and_the_other_name_points_to_it():
    assert len((ROOT / "AGENTS.md").read_text().splitlines()) < 150
    other = (ROOT / "CLAUDE.md").read_text()
    assert len(other.splitlines()) == 1 and "(AGENTS.md)" in other


def test_the_scripts_that_cost_money_are_on_the_agent_page():
    """scripts/verify.py knows which checks reach a paid service; the page names each of their scripts."""
    page = (ROOT / "AGENTS.md").read_text()
    cases = tomllib.loads((ROOT / "tests/cases.toml").read_text())
    paid = [
        p.name for p in (ROOT / "scripts").glob("*.py") if re.search(r"^(from|import).*\bpaid\b", p.read_text(), re.M)
    ]
    assert cases and paid
    assert not [name for name in paid if name not in page]


def test_links_in_the_folders_of_the_documents_work():
    """tests/test_readme_numbers.py does the same for the pages one level up."""
    bad = []
    for page in [*ROOT.glob("docs/design/*.md"), *ROOT.glob("docs/adr/*.md"), *ROOT.glob("investigations/*.md")]:
        for link in re.findall(r"\]\(([^)#\s]+)", page.read_text()):
            if not link.startswith(("http", "<")) and not (page.parent / link).exists():
                bad.append(f"{page.relative_to(ROOT)}: {link}")
    assert not bad


def test_every_decision_is_in_the_list_and_has_its_four_parts():
    folder = ROOT / "docs/adr"
    listed = (folder / "README.md").read_text()
    files = sorted(p for p in folder.glob("0*.md"))
    assert [p.name[:4] for p in files] == [f"{n:04d}" for n in range(1, len(files) + 1)]
    for p in files:
        text = p.read_text()
        assert p.name in listed
        assert all(f"**{part}**" in text for part in ("Question.", "Decision.", "Why.", "What follows."))


@pytest.mark.parametrize("svg", sorted((ROOT / "docs").glob("**/*.svg")), ids=lambda p: p.name)
def test_a_figure_reads_in_light_and_dark_and_has_words_for_it(svg):
    text = svg.read_text()
    assert "prefers-color-scheme" in text and "<title" in text
    pages = [p.read_text() for p in [*ROOT.glob("*.md"), *ROOT.glob("docs/**/*.md")]]
    assert any(
        re.search(rf"!\[[^\]]{{20,}}\]\([^)]*{re.escape(svg.name)}\)|<img[^>]*{re.escape(svg.name)}", p) for p in pages
    )
