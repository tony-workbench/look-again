"""The supplier letters on the public page are those of the exam set, with what Look Again really did with them."""

import json
from pathlib import Path

from scripts import demo_letters

ROOT = Path(__file__).resolve().parents[1]
SHOWN = json.loads((ROOT / "demo/data/letters.json").read_text())


def test_the_letters_are_the_ones_the_set_and_the_code_give():
    assert demo_letters.letters() == SHOWN


def test_each_letter_is_word_for_word_in_the_set_and_its_label_agrees_with_the_outcome():
    folder = ROOT / "exams" / SHOWN["set"]
    cases = [json.loads(x) for x in (folder / "acks.jsonl").read_text().splitlines() if x.strip()]
    notes = {c["note"]: c for c in cases}
    assert [x["asks"] for x in SHOWN["letters"]] == [False, True, True]
    for letter in SHOWN["letters"]:
        assert notes[letter["note"]]["line"] == letter["line"]


def test_the_words_marked_on_the_page_are_in_the_letters():
    page = (ROOT / "demo/try/letters.js").read_text()
    for letter in SHOWN["letters"]:
        quoted = page.split(f"  {letter['line']}: '", 1)[1].split("',", 1)[0]
        assert quoted in letter["note"]
