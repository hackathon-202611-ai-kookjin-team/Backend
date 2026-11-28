"""환경 설정(접두사 `NEOMGYEOJWO_`). `.env` 파일도 읽는다.

예전 접두사 `SEOLMYEONG_`(이전 프로젝트 이름)도 그대로 읽는다 — 팀원의 `.env`를 고치지 않아도 된다.
둘 다 있으면 새 이름이 이긴다(셸 환경이든 `.env`든 새 이름을 먼저 본다). API 키는 접두사 없는
`ANTHROPIC_API_KEY`·`OPENAI_API_KEY`도 읽는다(키는 셸 환경 → `.env` 순서로, 같은 곳에서는 새 이름 → 옛 이름 →
접두사 없는 이름 순서로 본다).
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    EnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

ENV_PREFIX = "NEOMGYEOJWO_"
LEGACY_ENV_PREFIX = "SEOLMYEONG_"  # 이전 이름. 읽기만 한다(새 이름이 있으면 새 이름)


def _key_alias(name: str) -> AliasChoices:
    """API 키: 새 접두사 → 옛 접두사 → 접두사 없는 이름."""
    return AliasChoices(f"{ENV_PREFIX}{name}", f"{LEGACY_ENV_PREFIX}{name}", name)


class AiMode(StrEnum):
    LIVE = "live"
    FAKE = "fake"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    ai_mode: AiMode = AiMode.LIVE

    anthropic_api_key: SecretStr | None = Field(
        default=None, validation_alias=_key_alias("ANTHROPIC_API_KEY")
    )
    # 넘겨줘 모델: 업무 뽑기·질문 = question_model, 꼬리질문·후임자 답 = follow_up_model,
    # 인수인계서 정리 = evaluation_model, 말로 고치기 = handover_voice_edit_model
    question_model: str = "claude-sonnet-5-5"
    evaluation_model: str = "claude-sonnet-5-5"
    follow_up_model: str = "claude-haiku-5-5"
    anthropic_server_fallback: bool = True
    anthropic_timeout_sec: float = 60.0
    # Claude 동시 호출 수(차선마다: 오래 걸리는 생성·정리 / 전임자가 기다리는 꼬리질문).
    anthropic_max_concurrency: int = 8
    follow_up_timeout_sec: float = 6.0
    # 넘겨줘 AI가 이 시간 안에 답하지 않거나 실패하면 그 작업만 대본 대역으로 넘어간다(API.md §8-9).
    # 꼬리질문은 위 `follow_up_timeout_sec`을 같이 쓴다.
    handover_tasks_timeout_sec: float = 25.0
    handover_questions_timeout_sec: float = 35.0
    handover_summary_timeout_sec: float = 15.0
    handover_answer_timeout_sec: float = 15.0  # 후임자 답
    handover_voice_edit_model: str = "claude-haiku-5-5"
    handover_voice_edit_timeout: float = 8.0

    # 저장소: "file"이면 인수인계·올린 문서·녹음·쪽 그림·읽어 준 소리를 `data_dir`에 적어 서버를 다시 켜도
    # 이어진다(개발 서버 기본값). "memory"는 켤 때마다 비어 있다(테스트).
    store: Literal["memory", "file"] = "file"
    data_dir: str = ".data"

    # 사용량 장부(Anthropic·OpenAI 호출 usage, JSON Lines). 비우면 장부를 쓰지 않는다(메모리만).
    # API로 내보내지 않는다 — 서버에서 `uv run python -m app.usage_report`로 본다.
    usage_ledger_path: str = ".usage/ledger.jsonl"
    # 추정 잔액의 시작 금액(달러). 계정 잔액은 API 키로 읽을 수 없어 이 값에서 뺀다.
    credit_start_usd: float = 200.0

    openai_api_key: SecretStr | None = Field(
        default=None, validation_alias=_key_alias("OPENAI_API_KEY")
    )
    # 음성 인식. gpt-transcribe는 침묵·소음에서 지어내지 않는다(gpt-4o-transcribe는 지어낸다 — 실측).
    stt_model: str = "gpt-transcribe"
    # 받아쓰기를 기다리는 시간. 넘기면 브라우저 받아쓰기로 대신한다(전임자가 꼬리질문을 기다린다).
    stt_timeout_sec: float = 8.0

    # 질문 읽어 주기(음성 합성). OpenAI 키가 있고 tts_enabled면 켜진다. 실패해도 인터뷰는 글로 계속된다.
    tts_enabled: bool = True
    tts_model: str = "gpt-4o-mini-tts"
    tts_voice: str = "marin"
    tts_timeout_sec: float = 10.0

    max_audio_bytes: int = 15_000_000
    max_upload_bytes: int = 25_000_000  # 올린 문서(PDF·한글·워드·발표·사진)
    max_page_image_store_bytes: int = 400_000_000
    page_render_px: int = 1600  # 쪽 그림 긴 변
    max_pages: int = 30
    soffice_path: str | None = None  # 비우면 PATH의 soffice, 없으면 /opt/homebrew/bin/soffice
    convert_timeout_sec: float = 60.0

    # 넘겨줘 HWPX 내보내기(API.md §8-9): node build.mjs <blocks.json> <out.hwpx>
    handover_hwpx_engine_dir: str = "tools/hwpx_engine"
    handover_hwpx_runtime_dir: str = ""  # 비우면 자동(~/.local/share/handover-rhwp/runtime)
    handover_hwpx_node: str = "node"
    handover_hwpx_timeout: float = 30.0

    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    log_level: str = "INFO"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """새 접두사(셸 환경 → `.env`) 다음에 옛 접두사(셸 환경 → `.env`)를 본다. 먼저 찾은 값이 이긴다."""
        env_file = (
            dotenv_settings.env_file if isinstance(dotenv_settings, DotEnvSettingsSource) else None
        )
        legacy_env = EnvSettingsSource(settings_cls, env_prefix=LEGACY_ENV_PREFIX)
        legacy_dotenv = DotEnvSettingsSource(
            settings_cls, env_file=env_file, env_prefix=LEGACY_ENV_PREFIX
        )
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            legacy_env,
            legacy_dotenv,
            file_secret_settings,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
