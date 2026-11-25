"""Keys are found, checked, and never shown. All values here are made up."""

import pytest

from trader.credentials import CredentialsError, alpaca_paper_keys, finnhub_key, read_dotenv

PAPER, LIVE, SECRET = "PK" + "FAKE", "AK" + "FAKE", "made-up"


def write(root, text):
    (root / ".env").write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    "text",
    [
        f"ALPACA_API_KEY_ID={PAPER}\nALPACA_API_SECRET_KEY={SECRET}\n",
        f"# note\n\nALPACA_API_KEY_ID = '{PAPER}'\nexport ALPACA_API_SECRET_KEY=\"{SECRET}\"",
        f"﻿ALPACA_API_KEY_ID={PAPER}\r\nALPACA_API_SECRET_KEY={SECRET}\r\n",
    ],
)
def test_keys_load_from_the_file(tmp_path, text):
    write(tmp_path, text)
    keys = alpaca_paper_keys(tmp_path, {})
    assert keys.key_id.get_secret_value() == PAPER
    assert keys.secret_key.get_secret_value() == SECRET


def test_the_environment_wins(tmp_path):
    write(tmp_path, f"ALPACA_API_KEY_ID=x\nALPACA_API_SECRET_KEY={SECRET}")
    keys = alpaca_paper_keys(tmp_path, {"ALPACA_API_KEY_ID": PAPER})
    assert keys.key_id.get_secret_value() == PAPER


def test_a_live_key_is_refused_and_not_repeated(tmp_path):
    write(tmp_path, f"ALPACA_API_KEY_ID={LIVE}\nALPACA_API_SECRET_KEY={SECRET}")
    with pytest.raises(CredentialsError, match="not a paper key") as e:
        alpaca_paper_keys(tmp_path, {})
    assert LIVE not in str(e.value)


@pytest.mark.parametrize("text", ["", "ALPACA_API_KEY_ID=", f"ALPACA_API_KEY_ID={PAPER}"])
def test_missing_keys_are_an_error(tmp_path, text):
    write(tmp_path, text)
    with pytest.raises(CredentialsError, match="empty or missing"):
        alpaca_paper_keys(tmp_path, {})


def test_no_file_is_an_error(tmp_path):
    with pytest.raises(CredentialsError, match=r"no \.env file"):
        alpaca_paper_keys(tmp_path, {})


def test_an_unreadable_file_is_an_error(tmp_path):
    (tmp_path / ".env").write_bytes(b"\xff\xfe\x00A")
    with pytest.raises(CredentialsError, match="plain text"):
        read_dotenv(tmp_path / ".env")


def test_printing_the_keys_hides_them(tmp_path):
    write(tmp_path, f"ALPACA_API_KEY_ID={PAPER}\nALPACA_API_SECRET_KEY={SECRET}")
    shown = repr(alpaca_paper_keys(tmp_path, {}))
    assert PAPER not in shown
    assert SECRET not in shown


def test_finnhub_key(tmp_path):
    write(tmp_path, "FINNHUB_API_KEY=made-up\n")
    key = finnhub_key(tmp_path, {})
    assert key.get_secret_value() == "made-up"
    assert "made-up" not in repr(key)


@pytest.mark.parametrize("text", [None, "", "FINNHUB_API_KEY="])
def test_missing_finnhub_key_is_an_error(tmp_path, text):
    if text is not None:
        write(tmp_path, text)
    with pytest.raises(CredentialsError, match="FINNHUB_API_KEY"):
        finnhub_key(tmp_path, {})
