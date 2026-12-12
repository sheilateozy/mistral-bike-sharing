"""Settings: a missing required value stops the program by name; defaults fill the rest."""

import pathlib
import socket
import tempfile

import pydantic
import pytest

from velib.config import Settings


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
