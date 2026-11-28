"""설정 이름: 새 접두사 `NEOMGYEOJWO_`와 옛 접두사 `SEOLMYEONG_`(팀원의 `.env`)를 함께 읽는다.

둘 다 있으면 새 이름이 이긴다. API 키는 접두사 없는 `ANTHROPIC_API_KEY`·`OPENAI_API_KEY`도 읽는다.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import AiMode, Settings

NAMES = ("DATA_DIR", "AI_MODE", "STT_TIMEOUT_SEC", "ANTHROPIC_API_KEY", "OPENAI_API_KEY")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in NAMES:
        for prefix in ("", "NEOMGYEOJWO_", "SEOLMYEONG_"):
            monkeypatch.delenv(f"{prefix}{name}", raising=False)


def settings(env_file: Path | None = None) -> Settings:
    return Settings(_env_file=env_file)  # type: ignore[call-arg]


def test_old_names_alone_still_work(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SEOLMYEONG_DATA_DIR", "/old/data")
    monkeypatch.setenv("SEOLMYEONG_AI_MODE", "fake")
    monkeypatch.setenv("SEOLMYEONG_ANTHROPIC_API_KEY", "sk-ant-old")
    loaded = settings()
    assert loaded.data_dir == "/old/data" and loaded.ai_mode is AiMode.FAKE
    assert loaded.anthropic_api_key is not None
    assert loaded.anthropic_api_key.get_secret_value() == "sk-ant-old"

    env = tmp_path / ".env"  # 팀원의 옛 .env 그대로
    env.write_text("SEOLMYEONG_STT_TIMEOUT_SEC=3\nSEOLMYEONG_OPENAI_API_KEY=sk-old\n")
    from_file = settings(env)
    assert from_file.stt_timeout_sec == 3.0
    assert from_file.openai_api_key is not None
    assert from_file.openai_api_key.get_secret_value() == "sk-old"


def test_new_names_alone_work(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NEOMGYEOJWO_DATA_DIR", "/new/data")
    monkeypatch.setenv("NEOMGYEOJWO_OPENAI_API_KEY", "sk-new")
    env = tmp_path / ".env"
    env.write_text("NEOMGYEOJWO_STT_TIMEOUT_SEC=4\n")
    loaded = settings(env)
    assert loaded.data_dir == "/new/data" and loaded.stt_timeout_sec == 4.0
    assert loaded.openai_api_key is not None
    assert loaded.openai_api_key.get_secret_value() == "sk-new"


def test_new_name_wins_when_both_are_set(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SEOLMYEONG_DATA_DIR", "/old/data")
    monkeypatch.setenv("NEOMGYEOJWO_DATA_DIR", "/new/data")
    monkeypatch.setenv("SEOLMYEONG_ANTHROPIC_API_KEY", "sk-ant-old")
    monkeypatch.setenv("NEOMGYEOJWO_ANTHROPIC_API_KEY", "sk-ant-new")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-bare")
    monkeypatch.setenv("SEOLMYEONG_STT_TIMEOUT_SEC", "3")  # 옛 이름은 셸에,
    env = tmp_path / ".env"
    env.write_text(
        "NEOMGYEOJWO_STT_TIMEOUT_SEC=4\nSEOLMYEONG_AI_MODE=fake\nNEOMGYEOJWO_AI_MODE=live\n"
    )
    loaded = settings(env)  # 새 이름은 .env에 있어도 새 이름이 이긴다
    assert loaded.data_dir == "/new/data"
    assert loaded.stt_timeout_sec == 4.0
    assert loaded.ai_mode is AiMode.LIVE
    assert loaded.anthropic_api_key is not None
    assert loaded.anthropic_api_key.get_secret_value() == "sk-ant-new"


def test_unprefixed_provider_keys_are_read_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-bare")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-bare")
    loaded = settings()
    assert loaded.anthropic_api_key is not None and loaded.openai_api_key is not None
    assert loaded.anthropic_api_key.get_secret_value() == "sk-ant-bare"
    assert loaded.openai_api_key.get_secret_value() == "sk-bare"
    monkeypatch.setenv(
        "SEOLMYEONG_OPENAI_API_KEY", "sk-old"
    )  # 접두사 붙은 이름이 먼저다(예전과 같다)
    old = settings().openai_api_key
    assert old is not None and old.get_secret_value() == "sk-old"


def test_keyword_arguments_still_beat_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEOMGYEOJWO_DATA_DIR", "/new/data")
    monkeypatch.setenv("SEOLMYEONG_DATA_DIR", "/old/data")
    assert Settings(_env_file=None, data_dir="/given").data_dir == "/given"  # type: ignore[call-arg]
