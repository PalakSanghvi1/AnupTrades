"""Read keys from the environment or the dotenv file. Values are never printed or logged."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from pydantic import SecretStr

from trader.config import PROJECT_ROOT


class CredentialsError(Exception):
    """A key is missing or isn't safe to use. The message never contains a value."""


@dataclass(frozen=True)
class AlpacaPaperKeys:
    key_id: SecretStr
    secret_key: SecretStr


def read_dotenv(path: Path) -> dict[str, str]:
    """NAME=value lines. Blank lines and # comments are skipped; quotes are removed."""
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError):
        raise CredentialsError("the .env file can't be read as plain text") from None
    values = {}
    for line in lines:
        name, sep, value = line.strip().removeprefix("export ").partition("=")
        if not sep or name.startswith("#"):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name.strip()] = value.strip()
    return values


def _lookup(name: str, root: Path, env: Mapping[str, str], stored: Mapping[str, str]) -> str:
    value = env.get(name) or stored.get(name)
    if not value:
        exists = (root / ".env").exists()
        where = "is empty or missing in .env" if exists else "not found: no .env file"
        raise CredentialsError(f"{name} {where}")
    return value


def alpaca_paper_keys(
    root: Path = PROJECT_ROOT, env: Mapping[str, str] = os.environ
) -> AlpacaPaperKeys:
    """The Alpaca paper keys. Anything that isn't a paper key is refused."""
    stored = read_dotenv(root / ".env")
    key_id = _lookup("ALPACA_API_KEY_ID", root, env, stored)
    secret_key = _lookup("ALPACA_API_SECRET_KEY", root, env, stored)
    if not key_id.startswith("PK"):
        raise CredentialsError(
            "ALPACA_API_KEY_ID is not a paper key (those start with PK), so it won't be used"
        )
    return AlpacaPaperKeys(SecretStr(key_id), SecretStr(secret_key))


def finnhub_key(root: Path = PROJECT_ROOT, env: Mapping[str, str] = os.environ) -> SecretStr:
    """The Finnhub key, used for earnings dates."""
    return SecretStr(_lookup("FINNHUB_API_KEY", root, env, read_dotenv(root / ".env")))
