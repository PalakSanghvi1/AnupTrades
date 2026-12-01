"""The knowledge base stays consistent: numbers are right, links work, every term is defined."""

import re
from datetime import date
from decimal import Decimal

import pytest
import yaml

from trader.config import PROJECT_ROOT, load_config
from trader.models import Leg, Strategy
from trader.risk.structure import analyze

KB = PROJECT_ROOT / "kb"
CONFIG = load_config()
PLAYBOOKS = sorted((KB / "trading" / "strategies").glob("*.md"))
COMPANIES = sorted((KB / "companies").glob("*.md"))
PAGES = sorted(KB.rglob("*.md"))
HEADINGS = [
    "What it does", "What moves the stock", "Upcoming dates", "Option liquidity", "Our trades",
    "Open questions",
]  # fmt: skip


def read(path):
    return path.read_text(encoding="utf-8")


def test_every_allowed_strategy_has_a_playbook():
    # Paused strategies keep their playbooks, marked as paused.
    assert set(CONFIG.risk.strategies_allowed) <= {p.stem for p in PLAYBOOKS}
    for path in PLAYBOOKS:
        if path.stem not in CONFIG.risk.strategies_allowed:
            assert "**Paused**" in read(path), path.stem


@pytest.mark.parametrize("path", PLAYBOOKS, ids=lambda p: p.stem)
def test_a_playbooks_example_is_right(path):
    """The numbers a beginner reads must be the ones the risk engine works out."""
    block = re.search(r"```yaml\n(.*?)```", read(path), re.S)
    x = yaml.safe_load(block.group(1))
    assert x["strategy"] == path.stem
    legs = [
        Leg(
            side=y["side"], type=y["type"], strike=Decimal(str(y["strike"])),
            expiry=date(2026, 12, 31), qty=y["qty"],
        )
        for y in x["legs"]
    ]  # fmt: skip
    s = analyze(Strategy(x["strategy"]), legs, Decimal(str(x["price"])))
    assert s.max_loss == x["max_loss"]
    assert s.max_gain == x["max_gain"]
    assert s.breakevens == [Decimal(str(b)) for b in x["breakevens"]]
    assert s.max_loss <= 400
    text = read(path)
    assert f"${x['max_loss']:,}" in text.split("```")[2]
    for b in x["breakevens"]:
        assert f"${b:.2f}" in text.split("```")[2]


@pytest.mark.parametrize("path", PLAYBOOKS, ids=lambda p: p.stem)
def test_a_playbook_covers_what_it_must(path):
    for heading in ("Example", "When it fits", "How it goes wrong", "Getting out", "Our limits"):
        assert f"## {heading}" in read(path)


def test_the_limits_quoted_match_the_config():
    r = CONFIG.risk
    low, high = r.timing.entry_dte_range
    for path in PLAYBOOKS:
        text = read(path)
        if "% of the account" in text:
            assert f"{r.per_trade.max_loss_pct:g}% of the account" in text
        if "days to expiry" in text:
            assert f"{low} to {high} days to expiry" in text


@pytest.mark.parametrize("path", PAGES, ids=lambda p: str(p.relative_to(KB)))
def test_links_point_somewhere(path):
    for target in re.findall(r"\]\(([^)#]+)(?:#[^)]*)?\)", read(path)):
        if target.startswith(("http://", "https://")):
            continue
        assert (path.parent / target).exists(), f"{path.name} links to {target}"


def test_the_glossary_is_sorted_and_has_no_repeats():
    terms = re.findall(r"^\*\*(.+?)\*\* —", read(KB / "trading" / "glossary.md"), re.M)
    assert len(terms) > 50
    assert len(set(terms)) == len(terms)
    assert terms == sorted(terms, key=str.lower)


def test_bold_terms_in_the_primer_are_defined():
    glossary = read(KB / "trading" / "glossary.md").lower()
    for term in ("strike", "expiry", "call", "put", "premium", "in the money", "delta",
                 "time decay", "implied volatility", "bid", "ask", "debit spread",
                 "credit spread", "iron condor", "early assignment"):  # fmt: skip
        assert re.search(rf"\*\*{term}", glossary), term


def test_hypotheses_say_what_would_prove_them_wrong():
    text = read(KB / "trading" / "hypotheses.md")
    ids = re.findall(r"^\| (H-\d{3}) \|", text, re.M)
    assert len(ids) == len(set(ids)) >= 5
    for hid in ids:
        section = re.search(rf"^## {hid} .*?(?=^## |\Z)", text, re.M | re.S)
        assert section, hid
        if hid != "H-000":
            assert "**Wrong if:**" in section.group(0), hid


def test_no_lesson_without_trades():
    rows = re.findall(r"^\| (?!Lesson|---)(.+) \|$", read(KB / "trading" / "lessons.md"), re.M)
    for row in rows:
        assert re.search(r"P-\d{4}-\d{2}-\d{2}-\d{3}", row), "a lesson must cite its trades"


def watchlist():
    return re.findall(r"^\| ([A-Z]{1,5}) \|", read(KB / "watchlist.md"), re.M)


def test_the_watchlist_is_on_the_owners_list_and_has_notes():
    names = watchlist()
    assert names
    assert set(names) <= set(CONFIG.universe.tickers)
    assert {p.stem for p in COMPANIES} == set(names)


@pytest.mark.parametrize("path", COMPANIES, ids=lambda p: p.stem)
def test_company_notes_have_the_fixed_shape(path):
    text = read(path)
    assert re.findall(r"^## (.+)$", text, re.M) == HEADINGS
    facts = text.split("## Open questions")[0]
    for line in facts.splitlines():
        if line.startswith("- ") and "None yet" not in line:
            assert re.search(r"\(\d{4}-\d{2}-\d{2}", line), f"no date: {line[:60]}"
