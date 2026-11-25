"""Load and validate everything in config/. Any problem is an error, never a default."""

from collections.abc import Iterator
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, Self
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from trader.models import Strategy
from trader.risk import ceilings

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class ConfigError(Exception):
    """The config can't be trusted, so nothing may run."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


Pct = Annotated[float, Field(gt=0, le=100)]
Usd = Annotated[float, Field(gt=0)]
PositiveInt = Annotated[int, Field(gt=0)]
Ticker = Annotated[str, Field(pattern=r"^[A-Z]{1,5}(\.[A-Z])?$")]


# --- risk_limits.yaml -------------------------------------------------------------------


def _exactly_one(model: BaseModel, name: str) -> None:
    given = [u for u in ("pct", "usd") if getattr(model, f"{name}_{u}") is not None]
    if len(given) != 1:
        raise ValueError(f"set exactly one of {name}_pct or {name}_usd")


class AccountLimits(_Model):
    max_drawdown_halt_pct: Pct | None = None
    max_drawdown_halt_usd: Usd | None = None
    daily_loss_halt_pct: Pct | None = None
    daily_loss_halt_usd: Usd | None = None
    weekly_loss_halt_pct: Pct | None = None
    weekly_loss_halt_usd: Usd | None = None

    @model_validator(mode="after")
    def _one_unit_each(self) -> Self:
        for name in ("max_drawdown_halt", "daily_loss_halt", "weekly_loss_halt"):
            _exactly_one(self, name)
        return self


class PerTradeLimits(_Model):
    max_loss_pct: Pct | None = None
    max_loss_usd: Usd | None = None

    @model_validator(mode="after")
    def _one_unit(self) -> Self:
        _exactly_one(self, "max_loss")
        return self


class PortfolioLimits(_Model):
    max_open_positions: PositiveInt
    max_total_risk_pct: Pct
    max_per_ticker_exposure_pct: Pct
    max_new_entries_per_day: PositiveInt


class OrderLimits(_Model):
    option_order_types: list[str] = Field(min_length=1)
    max_quote_age_seconds: PositiveInt

    @model_validator(mode="after")
    def _only_allowed_types(self) -> Self:
        bad = set(self.option_order_types) - ceilings.OPTION_ORDER_TYPES
        if bad:
            raise ValueError(f"order types not allowed for options: {sorted(bad)}")
        return self


class LiquidityLimits(_Model):
    min_open_interest: PositiveInt
    min_option_volume: PositiveInt
    max_spread_pct_of_mid: Pct
    min_underlying_avg_volume: PositiveInt


class TimingLimits(_Model):
    same_day_round_trips: bool
    hold_through_earnings: bool
    close_before_expiry_days: PositiveInt
    entry_dte_range: list[PositiveInt] = Field(min_length=2, max_length=2)

    @model_validator(mode="after")
    def _range_makes_sense(self) -> Self:
        low, high = self.entry_dte_range
        if low > high:
            raise ValueError(f"entry_dte_range starts at {low} but ends at {high}")
        if low <= self.close_before_expiry_days:
            raise ValueError("entry_dte_range must start after close_before_expiry_days")
        return self


class RiskProfile(_Model):
    account: AccountLimits
    per_trade: PerTradeLimits
    portfolio: PortfolioLimits
    strategies_allowed: list[Annotated[Strategy, Field(strict=False)]] = Field(min_length=1)
    strategies_forbidden: list[str]
    orders: OrderLimits
    liquidity: LiquidityLimits
    timing: TimingLimits

    @model_validator(mode="after")
    def _within_ceilings(self) -> Self:
        problems = [p for key, v in self._numbers() if (p := ceilings.violation(key, v))]
        missing = ceilings.ALWAYS_FORBIDDEN - set(self.strategies_forbidden)
        if missing:
            problems.append(f"strategies_forbidden must include {sorted(missing)}")
        both = set(self.strategies_allowed) & set(self.strategies_forbidden)
        if both:
            problems.append(f"both allowed and forbidden: {sorted(both)}")
        if len(set(self.strategies_allowed)) != len(self.strategies_allowed):
            problems.append("strategies_allowed lists something twice")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def _numbers(self) -> Iterator[tuple[str, float]]:
        """Every numeric limit, so none can skip its ceiling check."""
        for section in ("account", "per_trade", "portfolio", "orders", "liquidity", "timing"):
            for name, value in getattr(self, section):
                if isinstance(value, int | float) and not isinstance(value, bool):
                    yield f"{section}.{name}", value


# --- settings.yaml ----------------------------------------------------------------------


class Mode(StrEnum):
    PAPER = "paper"
    SHADOW = "shadow"
    LIVE = "live"


class ApprovalSettings(_Model):
    required: bool
    mode: Literal["session", "github_pr"]
    proposal_ttl_minutes: PositiveInt


class NotifySettings(_Model):
    channels: list[Literal["claude_session", "email", "slack", "discord"]] = Field(min_length=1)
    on: list[
        Literal["daily_report", "proposal_needs_approval", "order_filled", "halt", "error"]
    ] = Field(min_length=1)

    @model_validator(mode="after")
    def _never_silent_about_trouble(self) -> Self:
        missing = {"halt", "error"} - set(self.on)
        if missing:
            raise ValueError(f"notify.on must include {sorted(missing)}")
        return self


class RunSettings(_Model):
    timezone: str
    max_deep_dives_per_run: PositiveInt
    profile: Literal["daily_single", "open_mid_close"]

    @model_validator(mode="after")
    def _known_timezone(self) -> Self:
        try:
            ZoneInfo(self.timezone)
        except (KeyError, ValueError, OSError):
            raise ValueError(f"unknown timezone: {self.timezone}") from None
        return self


class Settings(_Model):
    mode: Annotated[Mode, Field(strict=False)]
    broker: Literal["alpaca", "schwab"]
    risk_profile: str
    approval: ApprovalSettings
    notify: NotifySettings
    run: RunSettings

    @model_validator(mode="after")
    def _safe_combination(self) -> Self:
        if self.mode is Mode.LIVE and not ceilings.LIVE_TRADING_ENABLED:
            raise ValueError("mode: live is switched off in code until Phase 9")
        if self.mode is Mode.LIVE and self.broker != "schwab":
            raise ValueError("live trading is only planned for schwab")
        if self.mode is Mode.PAPER and self.broker != "alpaca":
            raise ValueError("schwab has no paper trading, so its orders would be real")
        return self


# --- universe.yaml ----------------------------------------------------------------------


class Universe(_Model):
    when_unlisted: Literal["deny"]
    sectors: dict[str, Annotated[list[Ticker], Field(min_length=1)]] = Field(min_length=1)
    deny_tickers: list[Ticker]

    @model_validator(mode="after")
    def _one_sector_each(self) -> Self:
        seen: dict[str, str] = {}
        for sector, tickers in self.sectors.items():
            for t in tickers:
                if t in seen:
                    raise ValueError(f"{t} is listed under both {seen[t]} and {sector}")
                seen[t] = sector
        return self

    @property
    def tickers(self) -> list[str]:
        """Every listed ticker that isn't denied, in list order."""
        return [t for names in self.sectors.values() for t in names if t not in self.deny_tickers]

    def sector_of(self, symbol: str) -> str | None:
        for sector, tickers in self.sectors.items():
            if symbol in tickers:
                return sector
        return None


# --- loading ----------------------------------------------------------------------------


class Config(_Model):
    settings: Settings
    profiles: dict[str, RiskProfile]
    universe: Universe
    charter: str

    @property
    def risk(self) -> RiskProfile:
        """The active risk profile."""
        return self.profiles[self.settings.risk_profile]


class _Loader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate keys and reads only true/false as booleans."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[Any] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=True)
            if key in seen:
                line = key_node.start_mark.line + 1
                raise ConfigError(f"{key!r} appears twice (line {line})")
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


# YAML 1.1 also reads on/off/yes/no as booleans, which breaks the key `on:`.
_BOOL = "tag:yaml.org,2002:bool"
_Loader.yaml_implicit_resolvers = {
    first: [(tag, rx) for tag, rx in rules if tag != _BOOL or first in "tTfF"]
    for first, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        # _Loader is a SafeLoader.
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)  # noqa: S506
    except FileNotFoundError:
        raise ConfigError(f"{path.name}: file is missing") from None
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise ConfigError(f"{path.name}: can't be read: {e}") from e
    except ConfigError as e:
        raise ConfigError(f"{path.name}: {e}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name}: expected settings, found {type(data).__name__}")
    return data


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Lay one profile over another. A _usd limit replaces the _pct one, and vice versa."""
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
            continue
        stem, _, unit = key.rpartition("_")
        other = {"usd": "pct", "pct": "usd"}.get(unit)
        if other:
            out.pop(f"{stem}_{other}", None)
        out[key] = value
    return out


def _resolve_profiles(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    if set(data) != {"profiles"} or not isinstance(data["profiles"], dict):
        raise ConfigError("risk_limits.yaml: expected one top-level key, 'profiles'")
    raw = data["profiles"]
    resolved = {}
    for name, body in raw.items():
        if not isinstance(body, dict):
            raise ConfigError(f"risk_limits.yaml: profile {name!r} is empty")
        if "inherits" in body:
            parent = raw.get(body["inherits"])
            if not isinstance(parent, dict) or "inherits" in parent:
                raise ConfigError(
                    f"risk_limits.yaml: {name!r} must inherit from a complete profile, "
                    f"not {body['inherits']!r}"
                )
            body = _merge(parent, {k: v for k, v in body.items() if k != "inherits"})
        resolved[name] = body
    return resolved


def _validate[M: BaseModel](model: type[M], data: Any, where: str) -> M:
    try:
        return model.model_validate(data)
    except ValidationError as e:
        lines = [
            f"{where}: {'.'.join(str(p) for p in err['loc']) or '(whole file)'}: {err['msg']}"
            for err in e.errors(include_url=False, include_input=False)
        ]
        raise ConfigError("\n".join(lines)) from None


def load_config(root: Path = PROJECT_ROOT) -> Config:
    """Load every config file under root/config, or raise ConfigError."""
    folder = root / "config"
    settings = _validate(Settings, _read_yaml(folder / "settings.yaml"), "settings.yaml")
    universe = _validate(Universe, _read_yaml(folder / "universe.yaml"), "universe.yaml")
    profiles = {
        name: _validate(RiskProfile, body, f"risk_limits.yaml: {name}")
        for name, body in _resolve_profiles(_read_yaml(folder / "risk_limits.yaml")).items()
    }
    if settings.risk_profile not in profiles:
        raise ConfigError(
            f"settings.yaml: risk_profile {settings.risk_profile!r} is not in risk_limits.yaml"
        )
    try:
        charter = (folder / "charter.md").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"charter.md: can't be read: {e}") from None
    if not charter.strip():
        raise ConfigError("charter.md: file is empty")
    return Config(settings=settings, profiles=profiles, universe=universe, charter=charter)
