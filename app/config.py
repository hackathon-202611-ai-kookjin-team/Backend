"""환경 설정(접두사 `SEOLMYEONG_`). `.env` 파일도 읽는다."""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class AiMode(StrEnum):
    LIVE = "live"
    FAKE = "fake"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SEOLMYEONG_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    ai_mode: AiMode = AiMode.LIVE

    anthropic_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("SEOLMYEONG_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"),
    )
    question_model: str = "claude-sonnet-5-5"
    evaluation_model: str = "claude-sonnet-5-5"
    follow_up_model: str = "claude-haiku-5-5"
    style_model: str = "claude-haiku-5-5"
    llm_style_check: bool = False
    # 질문 검증 단계(같은 모델, effort=low로 한 번 더 점검). 결정적 근거 검사는 이 값과 상관없이 늘 돈다.
    verify_questions: bool = True
    anthropic_server_fallback: bool = True
    anthropic_timeout_sec: float = 60.0
    # Claude 동시 호출 수(차선마다: 오래 걸리는 생성·검증·평가 / 학생이 기다리는 꼬리질문).
    anthropic_max_concurrency: int = 8
    follow_up_timeout_sec: float = 6.0
    # 비동기 세션 시작(`?async=1`)에서 제출물 읽기 + 질문 생성 전체에 주는 시간. 넘으면 실패로 돌린다.
    generation_timeout_sec: float = 240.0
    # 넘겨줘 AI가 이 시간 안에 답하지 않거나 실패하면 그 작업만 대본 대역으로 넘어간다(API §8-9).
    # 꼬리질문은 위 `follow_up_timeout_sec`을 같이 쓴다.
    handover_tasks_timeout_sec: float = 25.0
    handover_questions_timeout_sec: float = 35.0
    handover_summary_timeout_sec: float = 15.0
    handover_answer_timeout_sec: float = 15.0  # 후임자 답(지금은 대본 대역만 — 설정만 둔다)
    handover_voice_edit_model: str = "claude-haiku-5-5"
    handover_voice_edit_timeout: float = 8.0

    # 저장소: "file"이면 세션·과제·프로필·녹음·쪽 그림·프레임을 `data_dir`에 적어 서버를 다시 켜도
    # 응시가 이어진다(개발 서버 기본값). "memory"는 켤 때마다 비어 있다(테스트).
    store: Literal["memory", "file"] = "file"
    data_dir: str = ".data"

    # 사용량 장부(Anthropic 호출 usage, JSON Lines). 비우면 장부를 쓰지 않는다(메모리만).
    usage_ledger_path: str = ".usage/ledger.jsonl"
    # AI 사용량(호출 수·추정 비용·남은 금액)은 밖에 보이지 않는다: `GET /api/usage`는 기본으로 꺼져 있다(404).
    # 켜더라도 교수 토큰이 있어야 열린다. 장부 파일은 늘 쓴다 — 서버에서 `python -m app.usage_report`로 본다.
    usage_api_enabled: bool = False
    # 추정 잔액의 시작 금액(달러). 계정 잔액은 API 키로 읽을 수 없어 이 값에서 뺀다.
    credit_start_usd: float = 200.0

    openai_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("SEOLMYEONG_OPENAI_API_KEY", "OPENAI_API_KEY"),
    )
    # 음성 인식. gpt-transcribe는 침묵·소음에서 지어내지 않는다(gpt-4o-transcribe는 지어낸다 — 실측).
    stt_model: str = "gpt-transcribe"
    # 받아쓰기를 기다리는 시간. 넘기면 브라우저 받아쓰기로 대신한다(학생이 꼬리질문을 기다린다).
    stt_timeout_sec: float = 8.0

    # 질문 읽어 주기(음성 합성). OpenAI 키가 있고 tts_enabled면 켜진다. 실패해도 시험은 글로 계속된다.
    tts_enabled: bool = True
    tts_model: str = "gpt-4o-mini-tts"
    tts_voice: str = "marin"
    tts_timeout_sec: float = 10.0

    typed_fallback: bool | None = None

    main_time_limit_sec: int = 90
    follow_up_time_limit_sec: int = 60
    answer_grace_sec: float = 3.0
    max_rerecords_per_question: int = 1

    max_audio_bytes: int = 15_000_000
    max_pdf_bytes: int = 20_000_000
    max_audio_store_bytes: int = 300_000_000
    max_upload_bytes: int = 25_000_000  # 쪽 제출물(PDF·한글·워드·발표·사진)
    max_page_image_store_bytes: int = 400_000_000
    page_render_px: int = 1600  # 쪽 그림 긴 변
    max_pages: int = 30
    soffice_path: str | None = None  # 비우면 PATH의 soffice, 없으면 /opt/homebrew/bin/soffice
    convert_timeout_sec: float = 60.0

    github_token: SecretStr | None = None
    github_max_files: int = 30  # 내용을 실을 파일 수(나머지는 저장소 지도에만)
    github_max_fetch_bytes: int = 600_000  # 내용을 받을 파일 크기 합
    github_max_file_bytes: int = 120_000  # 이보다 큰 소스 파일은 생성물로 보고 뺀다
    github_fetch_concurrency: int = 8
    github_timeout_sec: float = 20.0

    # 측면 휴대폰 QR이 가리킬 프런트엔드 주소(…/pair). 비우면 페어링을 요청한 PC 화면의 주소(Origin)로
    # 만든다 — 백엔드 하나를 여러 프런트(각자 PC의 https *.ts.net 주소)가 함께 쓸 때 사람마다 맞는 QR이 나오게.
    pair_url_base: str | None = None
    max_frame_bytes: int = 2_000_000

    # 넘겨줘 HWPX 내보내기(API.md §8-9): node build.mjs <blocks.json> <out.hwpx>
    handover_hwpx_engine_dir: str = "tools/hwpx_engine"
    handover_hwpx_runtime_dir: str = ""  # 비우면 자동(~/.local/share/handover-rhwp/runtime)
    handover_hwpx_node: str = "node"
    handover_hwpx_timeout: float = 30.0

    @field_validator("pair_url_base", mode="before")
    @classmethod
    def empty_pair_url_base_is_auto(cls, value: object) -> object:
        """빈 값·공백은 "자동(요청한 화면의 주소)"으로 본다."""
        return None if isinstance(value, str) and not value.strip() else value

    frames_per_channel: int = 600

    # 응시 전체 녹화(과제에서 켰을 때만). 조각은 디스크에 바로 적고, 끝나면 ffmpeg로 다시 인코딩 없이 정리한다.
    max_recording_chunk_bytes: int = 8_000_000  # 조각 하나
    max_recording_session_bytes: int = 400_000_000  # 응시 하나(카메라+화면)
    max_recording_store_bytes: int = 20_000_000_000  # 서버 전체. 넘으면 새 조각을 받지 않는다(413)
    # 마무리 요청(finish)이 끝내 오지 않은 녹화: 조각이 이 시간(초) 동안 오지 않으면 교수가 볼 때 정리한다.
    # 응시 완료는 녹화를 닫지 않는다(마지막 조각과 마무리 요청은 완료 뒤에 온다)
    recording_auto_finish_sec: float = 600.0
    # 마무리할 때 ffmpeg로 옮겨 담을지(탐색·길이). 끄거나 ffmpeg가 없으면 받은 그대로 둔다
    recording_remux: bool = True
    ffmpeg_path: str | None = None  # 비우면 PATH의 ffmpeg

    # 접근 제어. 교수 토큰을 비우면 교수용 API가 열려 있다(개발 편의 — 켤 때 경고를 남긴다).
    # 넣으면 교수·운영 API는 `Authorization: Bearer <토큰>`이 있어야 열린다.
    professor_token: SecretStr | None = None

    @field_validator("professor_token", mode="before")
    @classmethod
    def empty_professor_token_is_none(cls, value: object) -> object:
        """빈 값·공백만 있는 값은 "설정하지 않음"으로 본다(빈 토큰으로 인증이 통과하지 않게)."""
        if isinstance(value, SecretStr):
            return None if not value.get_secret_value().strip() else value
        return None if isinstance(value, str) and not value.strip() else value

    # true면 학생 API(조회·답변·탭·완료·페어링·프레임·관찰)가 그 세션의 `session_token`을 요구한다.
    # 세션을 만들 때 토큰은 늘 내려가므로, 화면이 토큰을 보내기 시작한 뒤에 켠다.
    require_session_token: bool = False

    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
