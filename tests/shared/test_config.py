"""Settings: a missing required value stops the program by name; defaults fill the rest."""

import pathlib
import socket
import tempfile

import pydantic
import pydantic_settings
import pytest

from velib.agent.station_agent.config import ReviewSettings
from velib.evals.judges.config import JudgeSettings
from velib.shared import config
from velib.shared.config import Settings


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Hide the developer's own settings: no env vars and no .env in the working folder."""
    for name in ("DATABASE_URL", "RAW_BUCKET", "HEARTBEAT_FILE", "COLLECTOR_NAME", "LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


def test_missing_database_url_names_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAW_BUCKET", "raw-files")

    with pytest.raises(pydantic.ValidationError, match="database_url"):
        Settings()


def test_misspelt_log_level_names_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://collector@127.0.0.1:5432/velib")
    monkeypatch.setenv("RAW_BUCKET", "raw-files")
    monkeypatch.setenv("LOG_LEVEL", "INFOO")

    with pytest.raises(pydantic.ValidationError, match="log_level"):
        Settings()


def test_required_values_from_environment_and_defaults_filled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://collector@127.0.0.1:5432/velib")
    monkeypatch.setenv("RAW_BUCKET", "raw-files")

    settings = Settings()

    assert settings.database_url == "postgresql+psycopg://collector@127.0.0.1:5432/velib"
    assert settings.raw_bucket == "raw-files"
    assert settings.collector_name == socket.gethostname()
    assert settings.log_level == "INFO"
    assert settings.heartbeat_file.parent == pathlib.Path(tempfile.gettempdir())


def test_env_file_in_working_folder_is_read(tmp_path: pathlib.Path) -> None:
    (tmp_path / ".env").write_text(
        "DATABASE_URL=postgresql+psycopg://collector@127.0.0.1:5432/velib\n"
        "RAW_BUCKET=raw-files\nCOLLECTOR_NAME=collector-0\nUNRELATED=ignored\n",
        encoding="utf-8",
    )

    settings = Settings()

    assert settings.raw_bucket == "raw-files"
    assert settings.collector_name == "collector-0"


@pytest.mark.parametrize(
    "settings",
    [config.DatabaseSettings, config.Settings, JudgeSettings, ReviewSettings],
    ids=lambda kind: kind.__name__,
)
def test_a_missing_setting_s_error_does_not_show_the_other_values(
    settings: type[pydantic_settings.BaseSettings],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """pydantic's error prints its input; a key read from .env must not appear in it."""
    secret = "sk-this-must-never-be-printed"
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(f"EXA_API_KEY={secret}\nMISTRAL_API_KEY={secret}\n")
    for name in (
        "DATABASE_URL",
        "ANTHROPIC_API_KEY",
        "MISTRAL_API_KEY",
        "EXA_API_KEY",
        "LLM_DATABASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(pydantic.ValidationError) as raised:
        settings()

    # pydantic shortens a long value to its ends, so look for each end too.
    shown = str(raised.value)
    assert all(piece not in shown for piece in (secret, secret[:8], secret[-8:]))
