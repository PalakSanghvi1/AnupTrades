"""A bad config value must fail loudly."""

import shutil
from pathlib import Path

import pytest

from trader.config import PROJECT_ROOT, ConfigError, load_config
from trader.models import Strategy
from trader.risk import ceilings


@pytest.fixture
def root(tmp_path: Path) -> Path:
    shutil.copytree(PROJECT_ROOT / "config", tmp_path / "config")
    return tmp_path


def edit(root: Path, name: str, old: str, new: str) -> None:
    path = root / "config" / name
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not in {name}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def fails(root: Path, *expected: str) -> None:
    with pytest.raises(ConfigError) as e:
        load_config(root)
    for part in expected:
        assert part in str(e.value)


# --- the real files ---------------------------------------------------------------------


def test_the_real_config_loads():
    c = load_config()
    assert c.settings.mode == "paper"
    assert c.settings.broker == "alpaca"
    assert c.settings.notify.channels == ["slack"]
    assert "halt" in c.settings.notify.on
    assert c.risk is c.profiles["paper_10k"]
    assert "protecting capital first" in c.charter


def test_the_owners_decisions_are_in_the_config():
    c = load_config()
    assert set(c.risk.strategies_allowed) == {
        Strategy.LONG_CALL,
        Strategy.LONG_PUT,
        Strategy.DEBIT_SPREAD,
        Strategy.CREDIT_SPREAD,
        Strategy.IRON_CONDOR,
    }
    assert c.risk.timing.entry_dte_range == [21, 45]
    assert c.risk.timing.same_day_round_trips is True  # closes the day a trade opened, 2026-11-25
    assert c.universe.when_unlisted == "deny"
    assert set(c.universe.sectors) == {"tech", "health", "pharma", "energy"}
    assert len(c.universe.tickers) == 50
    assert not {"KR", "ZTS", "WMT", "COST", "TGT", "SPY"} & set(c.universe.tickers)


def test_live_tiny_takes_dollar_limits_and_keeps_every_other_limit():
    tiny, base = load_config().profiles["live_tiny"], load_config().profiles["paper_10k"]
    assert tiny.per_trade.max_loss_usd == 100
    assert tiny.per_trade.max_loss_pct is None
    assert tiny.account.max_drawdown_halt_usd == 150
    assert tiny.account.max_drawdown_halt_pct is None
    assert tiny.account.weekly_loss_halt_pct == 6
    assert tiny.portfolio.max_open_positions == 2
    assert tiny.portfolio.max_total_risk_pct == base.portfolio.max_total_risk_pct
    assert tiny.strategies_forbidden == base.strategies_forbidden
    assert tiny.liquidity == base.liquidity
    assert len(tiny.strategies_allowed) == 3


# --- risk limits ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("max_drawdown_halt_pct: 10", "max_drawdown_halt_pct: 11"),
        ("daily_loss_halt_pct: 3", "daily_loss_halt_pct: 4"),
        ("weekly_loss_halt_pct: 6", "weekly_loss_halt_pct: 7"),
        ("max_loss_pct: 4", "max_loss_pct: 4.5"),
        ("max_open_positions: 5", "max_open_positions: 6"),
        ("max_total_risk_pct: 20", "max_total_risk_pct: 21"),
        ("max_per_ticker_exposure_pct: 30", "max_per_ticker_exposure_pct: 31"),
        ("max_new_entries_per_day: 3", "max_new_entries_per_day: 4"),
        ("max_quote_age_seconds: 60", "max_quote_age_seconds: 61"),
        ("min_open_interest: 500", "min_open_interest: 499"),
        ("min_option_volume: 100", "min_option_volume: 99"),
        ("max_spread_pct_of_mid: 10", "max_spread_pct_of_mid: 10.1"),
        ("min_underlying_avg_volume: 1000000", "min_underlying_avg_volume: 999999"),
        ("max_drawdown_halt_usd: 150", "max_drawdown_halt_usd: 151"),
        ("daily_loss_halt_usd: 75", "daily_loss_halt_usd: 76"),
        ("max_loss_usd: 100", "max_loss_usd: 101"),
    ],
)
def test_loosening_a_limit_past_its_ceiling_fails(root, old, new):
    edit(root, "risk_limits.yaml", old, new)
    fails(root, "risk_limits.yaml", new.split(":")[0], "set in code")


def test_every_limit_with_a_ceiling_is_checked_when_loading():
    seen = {k for p in load_config().profiles.values() for k, _ in p._numbers()}
    unused = {"account.weekly_loss_halt_usd"}  # no profile sets it in dollars today
    assert seen | unused == set(ceilings.AT_MOST) | set(ceilings.AT_LEAST)


def test_tightening_a_limit_is_fine(root):
    edit(root, "risk_limits.yaml", "max_loss_pct: 4", "max_loss_pct: 1")
    assert load_config(root).risk.per_trade.max_loss_pct == 1


@pytest.mark.parametrize("bad", ["0", "-2", ".nan", ".inf", '"2"', "null", "true", "", "101"])
def test_a_nonsense_number_fails(root, bad):
    edit(root, "risk_limits.yaml", "max_loss_pct: 4", f"max_loss_pct: {bad}")
    fails(root, "risk_limits.yaml", "max_loss")


@pytest.mark.parametrize(
    "line",
    [
        "      max_drawdown_halt_pct: 10",
        "      max_loss_pct: 4",
        "      max_total_risk_pct: 20",
        "      max_quote_age_seconds: 60",
        "      min_open_interest: 500",
        "      same_day_round_trips: true",
        "      entry_dte_range: [21, 45]",
        "    timing:",
    ],
)
def test_a_missing_limit_fails(root, line):
    path = root / "config" / "risk_limits.yaml"
    lines = path.read_text(encoding="utf-8").splitlines()
    i = next(i for i, text in enumerate(lines) if text.startswith(line))
    del lines[i]
    path.write_text("\n".join(lines), encoding="utf-8")
    fails(root, "risk_limits.yaml")


def test_setting_a_limit_in_both_units_fails(root):
    edit(root, "risk_limits.yaml", "max_loss_pct: 4", "max_loss_usd: 50\n      max_loss_pct: 4")
    fails(root, "exactly one of max_loss_pct or max_loss_usd")


def test_a_misspelled_key_fails(root):
    edit(root, "risk_limits.yaml", "max_open_positions: 5", "max_open_postions: 5")
    fails(root, "max_open_postions")


def test_a_repeated_key_fails(root):
    edit(root, "risk_limits.yaml", "max_loss_pct: 4", "max_loss_pct: 1\n      max_loss_pct: 4")
    fails(root, "risk_limits.yaml", "appears twice")


@pytest.mark.parametrize("name", sorted(ceilings.ALWAYS_FORBIDDEN))
def test_dropping_a_forbidden_strategy_fails(root, name):
    edit(root, "risk_limits.yaml", f"      - {name}\n", "")
    fails(root, "strategies_forbidden must include", name)


@pytest.mark.parametrize("name", ["naked_call", "short_stock", "anything_goes"])
def test_allowing_an_unknown_or_forbidden_strategy_fails(root, name):
    edit(root, "risk_limits.yaml", "- iron_condor", f"- {name}")
    fails(root, "strategies_allowed")


def test_listing_a_strategy_twice_fails(root):
    edit(root, "risk_limits.yaml", "- iron_condor", "- long_call")
    fails(root, "twice")


@pytest.mark.parametrize("types", ["[market]", "[limit, market]", "[]"])
def test_market_orders_on_options_fail(root, types):
    edit(root, "risk_limits.yaml", "option_order_types: [limit]", f"option_order_types: {types}")
    fails(root, "option_order_types" if types == "[]" else "order types not allowed")


@pytest.mark.parametrize("bad", ["null", "[45, 21]", "[21]", "[1, 45]", "[21, 45, 60]", "21"])
def test_a_bad_expiry_range_fails(root, bad):
    edit(root, "risk_limits.yaml", "entry_dte_range: [21, 45]", f"entry_dte_range: {bad}")
    fails(root, "risk_limits.yaml")


@pytest.mark.parametrize("parent", ["nobody", "live_tiny", "null"])
def test_inheriting_from_a_bad_profile_fails(root, parent):
    edit(root, "risk_limits.yaml", "inherits: paper_10k", f"inherits: {parent}")
    fails(root, "must inherit from a complete profile")


# --- settings ---------------------------------------------------------------------------


def test_live_mode_is_off_in_code(root):
    edit(root, "settings.yaml", "mode: paper", "mode: live")
    fails(root, "switched off in code")


def test_paper_mode_on_schwab_fails_because_orders_would_be_real(root):
    edit(root, "settings.yaml", "broker: alpaca", "broker: schwab")
    fails(root, "no paper trading")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("mode: paper", "mode: papr"),
        ("broker: alpaca", "broker: robinhood"),
        ("risk_profile: paper_10k", "risk_profile: yolo"),
        ("required: false", "required: maybe"),
        ("required: false", "required: no"),
        ("mode: session", "mode: telepathy"),
        ("proposal_ttl_minutes: 60", "proposal_ttl_minutes: 0"),
        ("channels: [slack]", "channels: []"),
        ("channels: [slack]", "channels: [pager]"),
        ("America/New_York", "America/Nowhere"),
        ("max_deep_dives_per_run: 6", "max_deep_dives_per_run: lots"),
        ("profile: daily_single", "profile: hourly"),
    ],
)
def test_a_bad_setting_fails(root, old, new):
    edit(root, "settings.yaml", old, new)
    fails(root, "settings.yaml")


@pytest.mark.parametrize("event", [", halt", ", error"])
def test_halts_and_errors_must_always_be_reported(root, event):
    edit(root, "settings.yaml", event, "")
    fails(root, "notify.on must include")


# --- universe and files -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("when_unlisted: deny", "when_unlisted: allow"),
        ("tech: [AAPL", "tech: [LLY, AAPL"),  # LLY is in two sectors
        ("tech: [AAPL", "tech: [aapl"),
        ("tech: [AAPL, MSFT", "tech: []\n  tech2: [AAPL, MSFT"),
        ("deny_tickers: []", "deny_tickers: [Apple]"),
        ("deny_tickers: []", "deny_tickers: []\nextra: 1"),
    ],
)
def test_a_bad_universe_fails(root, old, new):
    edit(root, "universe.yaml", old, new)
    fails(root, "universe.yaml")


@pytest.mark.parametrize(
    "name", ["risk_limits.yaml", "settings.yaml", "universe.yaml", "charter.md"]
)
def test_a_missing_or_empty_file_fails(root, name):
    path = root / "config" / name
    path.write_text("", encoding="utf-8")
    fails(root, name)
    path.unlink()
    fails(root, name)


@pytest.mark.parametrize("text", ["a: [1,", "- just\n- a list", "!!python/object:os.system {}"])
def test_broken_yaml_fails(root, text):
    (root / "config" / "settings.yaml").write_text(text, encoding="utf-8")
    fails(root, "settings.yaml")


def test_error_messages_do_not_repeat_the_value(root):
    edit(root, "settings.yaml", "broker: alpaca", "broker: PRETEND-SECRET")
    with pytest.raises(ConfigError) as e:
        load_config(root)
    assert "PRETEND-SECRET" not in str(e.value)
