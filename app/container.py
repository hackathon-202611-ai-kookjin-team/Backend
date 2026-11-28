"""컴포지션 루트: 설정에 따라 어댑터를 고르고 유스케이스에 주입한다.

의존성 방향을 거꾸로 거스르는 import는 오직 이 파일에서만 일어난다.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

import anthropic
import openai

from app.application.handover_ports import (
    AnswerTranscriber,
    DocumentPages,
    HandoverAi,
    QuestionVoice,
)
from app.application.ports import Clock, PageImageStore, SpeechStore, UsageLedger
from app.application.use_cases.handover import HandoverService
from app.application.use_cases.speech import QuestionSpeech
from app.config import AiMode, Settings
from app.domain.grounding import (
    handover_follow_up_problems,
    handover_question_problems,
    handover_sentence_problems,
    successor_answer_problems,
    voice_edit_problems,
)
from app.infrastructure.ai.claude_client import ClaudeJsonClient
from app.infrastructure.ai.claude_handover import (
    ClaudeHandoverSummarizer,
    ClaudeInterviewFollowUp,
    ClaudeQuestionWriter,
    ClaudeSuccessorAnswerer,
    ClaudeTaskExtractor,
    ClaudeVoiceEditor,
)
from app.infrastructure.ai.handover_fallback import (
    FallbackHandoverSummarizer,
    FallbackInterviewFollowUp,
    FallbackQuestionWriter,
    FallbackSuccessorAnswerer,
    FallbackTaskExtractor,
    FallbackVoiceEditor,
    ScriptedVoiceEditor,
)
from app.infrastructure.ai.hwpx_exporter import NodeHwpxExporter
from app.infrastructure.ai.openai_stt import OpenAISpeechTranscriber
from app.infrastructure.ai.openai_tts import OpenAISpeechSynthesizer
from app.infrastructure.ai.scripted_handover import HandoverDemoLoader, scripted_handover_ai
from app.infrastructure.file_stores import (
    FileHandoverRepository,
    FilePageImageStore,
    FileSpeechStore,
    prepare_data_dir,
)
from app.infrastructure.handover_store import InMemoryHandoverRepository
from app.infrastructure.page_images import InMemoryPageImageStore
from app.infrastructure.persistence import InMemorySpeechStore
from app.infrastructure.sources.pages.convert import OfficeConverter
from app.infrastructure.sources.pages.handover_pages import PdfDocumentPages
from app.infrastructure.system import RandomIdGenerator, SecureTokenGenerator, SystemClock
from app.infrastructure.usage_ledger import InMemoryUsageLedger, JsonlUsageLedger

logger = logging.getLogger(__name__)

Live = Literal["live", "fake"]


@dataclass(frozen=True, slots=True)
class AiStatus:
    transcriber: Live = "fake"  # 서버 음성 인식(없으면 브라우저 받아쓰기)
    speech: Literal["live", "off"] = "off"  # 질문 읽어 주기(음성 합성)
    # 넘겨줘 업무 뽑기·질문·꼬리질문·정리(live여도 실패·시간 초과면 그때만 대본 대역)
    handover: Live = "fake"


@dataclass(slots=True)
class Container:
    settings: Settings
    ai_status: AiStatus
    handover: HandoverService  # 넘겨줘(API.md)
    warnings: tuple[str, ...] = ()  # 운영자가 알아야 할 설정 문제(/api/health에 그대로 보인다)


def _claude_live(settings: Settings) -> bool:
    return settings.ai_mode is AiMode.LIVE and settings.anthropic_api_key is not None


def build_usage_ledger(settings: Settings) -> UsageLedger:
    if settings.usage_ledger_path:
        return JsonlUsageLedger(Path(settings.usage_ledger_path))
    return InMemoryUsageLedger()


def _live_handover_ai(
    settings: Settings | None, scripted: HandoverAi, ledger: UsageLedger | None
) -> HandoverAi:
    """Anthropic 키가 있으면(`AI_MODE=live`) 실제 Claude + 대역 전환 감싸기, 없으면 대본 대역."""
    if settings is None or settings.ai_mode is not AiMode.LIVE or not settings.anthropic_api_key:
        return scripted
    claude = ClaudeJsonClient(
        anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key.get_secret_value(),
            timeout=settings.anthropic_timeout_sec,
            max_retries=0,  # 재시도는 ClaudeJsonClient가 한다
        ),
        server_fallback=settings.anthropic_server_fallback,
        ledger=ledger,
        max_concurrency=settings.anthropic_max_concurrency,
    )
    return replace(
        scripted,
        tasks=FallbackTaskExtractor(
            ClaudeTaskExtractor(claude, model=settings.question_model),
            scripted.tasks,
            timeout_sec=settings.handover_tasks_timeout_sec,
        ),
        questions=FallbackQuestionWriter(
            ClaudeQuestionWriter(claude, model=settings.question_model),
            scripted.questions,
            timeout_sec=settings.handover_questions_timeout_sec,
            validate=handover_question_problems,  # 근거 검사: 짚은 쪽 글자에 없는 사실이 든 질문은 버리고 대역으로 채움
        ),
        follow_up=FallbackInterviewFollowUp(
            ClaudeInterviewFollowUp(claude, model=settings.follow_up_model),
            scripted.follow_up,
            timeout_sec=settings.follow_up_timeout_sec,
            validate=handover_follow_up_problems,  # 근거 검사(SPEC 6-2): 걸리면 한 번 다시, 또 걸리면 대역
        ),
        summarizer=FallbackHandoverSummarizer(
            ClaudeHandoverSummarizer(claude, model=settings.evaluation_model),
            scripted.summarizer,
            timeout_sec=settings.handover_summary_timeout_sec,
            validate=handover_sentence_problems,  # 근거 검사(SPEC 6-3): 걸리면 한 번 다시, 또 걸리면 대역
        ),
        successor=FallbackSuccessorAnswerer(
            ClaudeSuccessorAnswerer(claude, model=settings.follow_up_model),
            scripted.successor,
            timeout_sec=settings.handover_answer_timeout_sec,
            validate=successor_answer_problems,  # 근거 검사: 걸리면 한 번 다시, 또 걸리면 대역
        ),
        voice_editor=FallbackVoiceEditor(
            ClaudeVoiceEditor(claude, model=settings.handover_voice_edit_model),
            ScriptedVoiceEditor(),
            timeout_sec=settings.handover_voice_edit_timeout,
            validate=voice_edit_problems,  # 근거 검사: 걸리면 한 번 다시, 또 걸리면 대역(ScriptedVoiceEditor)
        ),
    )


def build_handover(
    clock: Clock | None = None,
    demo_dir: Path | None = None,
    settings: Settings | None = None,
    ledger: UsageLedger | None = None,
    *,
    data_dir: Path | None = None,
    pages: DocumentPages | None = None,
    transcriber: AnswerTranscriber | None = None,
    voice: QuestionVoice | None = None,
    stt_timeout_sec: float = 8.0,
) -> HandoverService:
    """넘겨줘 서비스. `data_dir`가 있으면 디스크 저장소, 없으면 메모리 저장소를 쓴다.

    `pages`(문서 → 쪽 그림)를 주지 않으면 메모리 쪽 그림 보관소 + 기본 LibreOffice 변환기를 쓴다.

    `transcriber`(서버 음성 인식)·`voice`(질문 읽어 주기)가 없으면 녹음 답은 브라우저 받아쓰기만,
    읽어 주기는 404다."""
    demo = HandoverDemoLoader(demo_dir)
    if pages is None:
        pages = PdfDocumentPages(InMemoryPageImageStore(), OfficeConverter())
    repository = (
        FileHandoverRepository(data_dir) if data_dir is not None else InMemoryHandoverRepository()
    )
    # HWPX 내보내기: AI와 무관하게 항상 NodeHwpxExporter 사용.
    # 엔진 파일(build.mjs) 또는 런타임(rhwp.js)이 없으면 503 EXPORT_UNAVAILABLE을 반환한다.
    engine_dir = (
        Path(settings.handover_hwpx_engine_dir)
        if settings is not None
        else Path("tools/hwpx_engine")
    )
    runtime_dir = (
        settings.handover_hwpx_runtime_dir
        if settings is not None and settings.handover_hwpx_runtime_dir
        else os.path.expanduser("~/.local/share/handover-rhwp/runtime")
    )
    exporter: NodeHwpxExporter = NodeHwpxExporter(
        engine_dir=engine_dir,
        runtime_dir=runtime_dir,
        node=settings.handover_hwpx_node if settings is not None else "node",
        timeout_sec=settings.handover_hwpx_timeout if settings is not None else 30.0,
    )
    return HandoverService(
        repository=repository,
        ai=_live_handover_ai(settings, scripted_handover_ai(demo), ledger),
        demo=demo,
        clock=clock or SystemClock(),
        ids=RandomIdGenerator(),
        tokens=SecureTokenGenerator(),
        pages=pages,
        transcriber=transcriber,
        voice=voice,
        stt_timeout_sec=stt_timeout_sec,
        exporter=exporter,
    )


@dataclass(frozen=True, slots=True)
class _Stores:
    page_images: PageImageStore
    speech: SpeechStore
    data_dir: Path | None  # 넘겨줘 저장소(None이면 메모리)


def build_stores(settings: Settings) -> _Stores:
    """메모리 또는 디스크(`store="file"`) 저장소. 디스크 쪽도 같은 포트를 따른다."""
    if settings.store == "file":
        root = prepare_data_dir(Path(settings.data_dir))
        logger.info("저장소: 디스크 %s", root.resolve())
        return _Stores(
            page_images=FilePageImageStore(
                root / "pages", max_total_bytes=settings.max_page_image_store_bytes
            ),
            speech=FileSpeechStore(root / "speech"),
            data_dir=Path(settings.data_dir),
        )
    return _Stores(
        page_images=InMemoryPageImageStore(max_total_bytes=settings.max_page_image_store_bytes),
        speech=InMemorySpeechStore(),
        data_dir=None,
    )


def build_container(settings: Settings) -> Container:
    wants_live = settings.ai_mode is AiMode.LIVE
    stores = build_stores(settings)
    ledger = build_usage_ledger(settings)
    warnings: list[str] = []

    transcriber: AnswerTranscriber | None = None
    if wants_live and settings.openai_api_key:
        transcriber = OpenAISpeechTranscriber(
            openai.AsyncOpenAI(api_key=settings.openai_api_key.get_secret_value(), max_retries=0),
            model=settings.stt_model,
            ledger=ledger,
            timeout_sec=settings.stt_timeout_sec,
        )
    elif wants_live:
        warnings.append(
            "음성 인식 미설정: 서버가 녹음 답을 받아쓰지 못해 브라우저 받아쓰기(device_transcript)를 "
            "써요. NEOMGYEOJWO_OPENAI_API_KEY를 넣으세요."
        )
    if wants_live and not settings.anthropic_api_key:
        logger.warning("ANTHROPIC API 키가 없어 넘겨줘 AI를 대본 대역으로 대체합니다")

    synthesizer: OpenAISpeechSynthesizer | None = None
    if wants_live and settings.openai_api_key and settings.tts_enabled:
        synthesizer = OpenAISpeechSynthesizer(
            openai.AsyncOpenAI(api_key=settings.openai_api_key.get_secret_value(), max_retries=0),
            model=settings.tts_model,
            voice=settings.tts_voice,
            ledger=ledger,
            timeout_sec=settings.tts_timeout_sec,
        )
    speech = QuestionSpeech(synthesizer=synthesizer, store=stores.speech)

    status = AiStatus(
        transcriber="live" if transcriber is not None else "fake",
        speech="live" if speech.available else "off",
        # build_handover도 같은 조건(AI_MODE=live + Anthropic 키)으로 실제 AI를 붙인다
        handover="live" if _claude_live(settings) else "fake",
    )
    logger.info("AI 구성: %s", status)
    for warning in warnings:
        logger.warning(warning)

    return Container(
        settings=settings,
        ai_status=status,
        handover=build_handover(
            SystemClock(),
            settings=settings,
            ledger=ledger,
            data_dir=stores.data_dir,
            pages=PdfDocumentPages(
                stores.page_images,
                OfficeConverter(
                    soffice_path=settings.soffice_path, timeout_sec=settings.convert_timeout_sec
                ),
                long_side_px=settings.page_render_px,
                max_pages=settings.max_pages,
            ),
            transcriber=transcriber,
            voice=speech if speech.available else None,
            stt_timeout_sec=settings.stt_timeout_sec,
        ),
        warnings=tuple(warnings),
    )
