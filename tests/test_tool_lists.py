"""Lists that have to say the same thing in two places: versions, settings, CI, the site's pages."""

import re
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

from lookagain import settings
from scripts import pins, verify

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text())
LOCKED = {p["name"]: p for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"]}


def same(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.split("[")[0].strip()).lower()


def pinned(file: str) -> dict[str, str]:
    """name -> version of every `name==version` line."""
    lines = [x.split(";")[0].split("#")[0].split(" --hash")[0] for x in (ROOT / file).read_text().splitlines()]
    return {same(a): b.strip(" \\") for a, b in (x.split("==") for x in lines if "==" in x)}


# --- versions -------------------------------------------------------------------------------------------


def test_the_pip_way_and_the_uv_way_install_the_same_versions():
    asked = {same(d.split("==")[0]): d.split("==")[1] for d in PROJECT["project"]["dependencies"] if "==" in d}
    assert pinned("requirements.txt") == asked
    for name, version in pinned("constraints.txt").items():
        assert LOCKED[name]["version"] == version, name
    rev = PROJECT["tool"]["uv"]["sources"]["rulegate"]["rev"]
    assert f"rulegate@{rev}" in (ROOT / "requirements.txt").read_text()
    assert rev in LOCKED["rulegate"]["source"]["git"]


def test_the_checking_tools_have_one_version_everywhere_and_a_hash():
    dev = pinned("requirements-dev.txt")
    for name, version in verify.dev_tools().items():
        assert dev[same(name)] == version == LOCKED[same(name)]["version"]
    text = (ROOT / "requirements-dev.txt").read_text()
    assert text.count("==") <= text.count("--hash=sha256:")
    said = re.findall(r"(pip-audit|ruff|pyright|shellcheck-py)==([\d.]+)", "".join(p.read_text() for p in WORKFLOWS))
    assert all(verify.dev_tools()[n] == v for n, v in said)


def test_the_programs_have_a_hash_for_this_machine_and_for_ci():
    for platform in ("darwin-arm64", "linux-amd64"):
        hashes = [pins.RELATE_SHA[platform], *(pins.DAPR_ARCHIVE_SHA[n, platform] for n in pins.DAPR)]
        assert len(set(hashes)) == 4 and all(re.fullmatch(r"[0-9a-f]{64}", h) for h in hashes)
    local = (ROOT / "LOCAL_DEV.md").read_text()
    assert f"Relate {pins.RELATE_VERSION} and Dapr {pins.DAPR_VERSION}" in local


# --- settings -------------------------------------------------------------------------------------------


def test_the_environment_is_read_in_one_place():
    """settings.py declares every variable with its default; anything else asks it."""
    readers = [
        str(p.relative_to(ROOT))
        for folder in ("lookagain", "scripts")
        for p in sorted((ROOT / folder).glob("*.py"))
        if re.search(r"\bos\.(environ|getenv)\b", p.read_text())
    ]
    assert readers == ["lookagain/settings.py"]


def test_every_setting_is_in_the_example_file_and_in_the_docs():
    example = re.findall(r"^#? ?([A-Z][A-Z0-9_]+)=", (ROOT / ".env.example").read_text(), re.M)
    assert len(example) == len(set(example))
    table = (ROOT / "docs" / "run-it.md").read_text()
    inner = {n for n in settings.SETTINGS if n not in example}  # set by the harness for its own worker
    assert set(example) <= settings.SETTINGS.keys()
    assert inner <= {"LA_BOOT"}, inner
    assert not [n for n in example if f"`{n}`" not in table]


def test_the_example_file_holds_no_secret():
    values = dict(re.findall(r"^([A-Z][A-Z0-9_]+)=(.*)$", (ROOT / ".env.example").read_text(), re.M))
    assert not [n for n, s in settings.SETTINGS.items() if s.secret and values.get(n)]


# --- the workflows in .github ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_a_workflow_can_only_read_and_uses_fixed_actions(path):
    text = path.read_text()
    flow = yaml.safe_load(text)
    assert flow["permissions"] == {"contents": "read"}
    assert "secrets." not in text and "pull_request_target" not in text
    for name, job in flow["jobs"].items():
        assert job["timeout-minutes"] <= 30 and re.fullmatch(r"ubuntu-\d\d\.\d\d", job["runs-on"]), name
        assert "permissions" not in job
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w-]+/[\w-]+@[0-9a-f]{40}", step["uses"]), step["uses"]
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False
            # text from a pull request must not become part of a command
            assert "github.event" not in step.get("run", "") and "github.head_ref" not in step.get("run", "")
    assert all(re.search(r"# v\d+\.\d+\.\d+$", x) for x in text.splitlines() if "uses:" in x)


def test_ci_covers_every_supported_python():
    jobs = yaml.safe_load((ROOT / ".github/workflows/check.yml").read_text())["jobs"]
    ran = set(jobs["python"]["strategy"]["matrix"]["python"])
    ran |= {s["with"]["python-version"] for s in jobs["verify"]["steps"] if "python-version" in s.get("with", {})}
    assert ran == {"3.11", "3.12", "3.13"}
    assert PROJECT["project"]["requires-python"] == ">=3.11,<3.14"


def test_every_script_a_workflow_or_a_guide_names_is_there():
    texts = [*WORKFLOWS, *ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md"), ROOT / "tests" / "README.md"]
    named = {n for p in texts for n in re.findall(r"\bscripts/[\w./-]+\.(?:py|sh|js)\b", p.read_text())}
    assert named and not [n for n in sorted(named) if not (ROOT / n).exists()]


@pytest.mark.parametrize("path", sorted((ROOT / ".github" / "ISSUE_TEMPLATE").glob("*.yml")), ids=lambda p: p.name)
def test_an_issue_form_is_valid(path):
    form = yaml.safe_load(path.read_text())
    if path.name == "config.yml":
        assert form["blank_issues_enabled"] is False
        return
    assert form["name"] and form["description"]
    asked = [b for b in form["body"] if b["type"] != "markdown"]
    ids = [b["id"] for b in asked]
    assert len(ids) == len(set(ids))
    for b in asked:
        assert b["type"] in ("input", "textarea", "dropdown") and b["attributes"]["label"]
        if b["type"] == "dropdown":
            assert all(isinstance(o, str) for o in b["attributes"]["options"]), b["id"]


def test_the_bug_form_and_the_guide_name_the_same_severities():
    form = yaml.safe_load((ROOT / ".github/ISSUE_TEMPLATE/bug.yml").read_text())
    (severity,) = (b for b in form["body"] if b.get("id") == "severity")
    guide = (ROOT / "CONTRIBUTING.md").read_text()
    for name in severity["attributes"]["options"]:
        assert f"| {name} |" in guide and f"{name}:" in severity["attributes"]["description"]


def test_every_owner_line_names_files_that_exist():
    for line in (ROOT / ".github" / "CODEOWNERS").read_text().splitlines():
        if line and not line.startswith("#"):
            pattern, *owners = line.split()
            assert owners and all(o.startswith("@") for o in owners)
            assert pattern == "*" or list(ROOT.glob(pattern.strip("/"))), pattern


# --- the public site ------------------------------------------------------------------------------------


def test_the_sitemap_lists_the_pages_of_the_demo():
    base = "https://tony-workbench.github.io/look-again/demo/"
    listed = re.findall(r"<loc>([^<]+)</loc>", (ROOT / "sitemap.xml").read_text())
    pages = {p.name for p in (ROOT / "demo").glob("*.html")} - {"index.html"}
    assert sorted(listed) == sorted([base, *(base + p for p in pages)])


def test_the_root_address_leads_to_the_demo_at_once():
    root, demo = ((ROOT / f).read_text() for f in ("index.html", "demo/index.html"))
    assert '<meta http-equiv="refresh" content="0; url=demo/">' in root and '<a href="demo/">' in root
    for said in (
        r'<html lang="\w+">',
        r"<title>.+</title>",
        r'<meta name="description".+>',
        r'<link rel="canonical".+>',
    ):
        assert re.search(said, root)[0] == re.search(said, demo)[0]


def test_personal_notes_and_downloads_stay_out_of_git():
    for path in ("CLAUDE.local.md", ".tools/bin/relate", "runs/secrets/relate.auth", ".env", "node_modules/x"):
        r = subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT)
        assert r.returncode == 0, path
