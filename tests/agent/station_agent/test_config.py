"""The review's settings: three secrets, each named when missing and never shown."""

import pathlib

import pydantic
import pytest

from velib.agent.station_agent.config import ReviewSettings

NAMES = ("MISTRAL_API_KEY", "EXA_API_KEY", "LLM_DATABASE_URL")
LLM_URL = "postgresql+psycopg://llm_reader:pass-123@127.0.0.1:5432/velib"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Hide the developer's own settings: no env vars and no .env in the working folder."""
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


def _set_all(monkeypatch: pytest.MonkeyPatch, *, leave_out: str | None = None) -> None:
    """Set every review setting in the environment, except `leave_out`."""
    values = {
        "MISTRAL_API_KEY": "mistral-123",
        "EXA_API_KEY": "exa-456",
        "LLM_DATABASE_URL": LLM_URL,
    }
    for name, value in values.items():
        if name != leave_out:
            monkeypatch.setenv(name, value)


@pytest.mark.parametrize("missing", NAMES)
def test_a_missing_setting_is_named(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    """Each of the three is required: without it the program stops and names it."""
    _set_all(monkeypatch, leave_out=missing)

    with pytest.raises(pydantic.ValidationError, match=missing.lower()):
        ReviewSettings()


def test_the_values_are_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_all(monkeypatch)

    settings = ReviewSettings()

    assert settings.mistral_api_key.get_secret_value() == "mistral-123"
    assert settings.exa_api_key.get_secret_value() == "exa-456"
    assert settings.llm_database_url.get_secret_value() == LLM_URL


def test_no_secret_shows_when_the_settings_are_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A log line or an error that prints the settings shows stars, not a key or a password."""
    _set_all(monkeypatch)

    shown = repr(ReviewSettings()) + str(ReviewSettings().model_dump())

    assert "mistral-123" not in shown
    assert "exa-456" not in shown
    assert "pass-123" not in shown


def test_the_env_file_in_the_working_folder_is_read(tmp_path: pathlib.Path) -> None:
    (tmp_path / ".env").write_text(
        f"MISTRAL_API_KEY=mistral-123\nEXA_API_KEY=exa-456\nLLM_DATABASE_URL={LLM_URL}\n"
        "DATABASE_URL=someone-elses-setting\n",
        encoding="utf-8",
    )

    assert ReviewSettings().exa_api_key.get_secret_value() == "exa-456"


def test_the_example_file_lists_every_setting_without_a_value() -> None:
    """`.env.example` names each setting the review reads, and holds no value."""
    example = pathlib.Path(__file__).parents[3] / ".env.example"
    lines = example.read_text(encoding="utf-8").splitlines()

    for name in NAMES:
        assert f"{name}=" in lines
