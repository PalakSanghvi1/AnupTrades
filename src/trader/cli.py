"""The `trader` command: the agent's only way to reach account data and orders."""

import argparse
import sys
from collections.abc import Sequence
from importlib.metadata import version

from trader.config import Config, ConfigError, load_config

EXIT_OK = 0
EXIT_BAD_CONFIG = 3


def _check_config(config: Config, _: argparse.Namespace) -> int:
    s, r = config.settings, config.risk
    loss = r.per_trade
    per_trade = f"{loss.max_loss_pct}%" if loss.max_loss_usd is None else f"${loss.max_loss_usd}"
    low, high = r.timing.entry_dte_range
    print("Config is valid.")
    print(f"  mode:               {s.mode} on {s.broker}")
    print(f"  risk profile:       {s.risk_profile}")
    print(f"  max loss per trade: {per_trade}")
    print(f"  days to expiry:     {low} to {high} at entry")
    print(f"  strategies:         {', '.join(r.strategies_allowed)}")
    print(f"  notifications:      {', '.join(s.notify.channels)}")
    return EXIT_OK


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="trader",
        description="Options trading agent. The agent proposes; code decides.",
    )
    parser.add_argument("--version", action="version", version=f"trader {version('trader')}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    check = commands.add_parser("check-config", help="check every file in config/")
    check.set_defaults(run=_check_config)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    # Every command starts here, so nothing runs on a config that can't be trusted.
    try:
        config = load_config()
    except ConfigError as e:
        print(f"CONFIG ERROR: nothing was done.\n{e}", file=sys.stderr)
        return EXIT_BAD_CONFIG
    return args.run(config, args)


if __name__ == "__main__":
    sys.exit(main())
