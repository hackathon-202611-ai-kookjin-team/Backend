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
import httpx
import openai

from app.application.handover_ports import (
    AnswerTranscriber,
    DocumentPages,
    HandoverAi,
    QuestionVoice,
)
from app.application.ports import (
    AiToolkit,
    AnswerEvaluator,
    Clock,
    FollowUpPolicy,
    GoalDrafter,
    QuestionGenerator,
    RubricDrafter,
    SpeechTranscriber,
    UsageLedger,
    WrittenStyleDetector,
)
from app.application.sources import SourceLoaderRegistry
from app.application.use_cases.assignment_views import AssignmentViews
from app.application.use_cases.assignments import (
    ApproveReview,
    CreateAssignment,
    CreatePreview,
    DraftGoals,
    DraftRubric,
    GetAssignment,
    GetReviewQueue,
    ListAssignments,
    SubmitToAssignment,
    UpdateAssignment,
    UpdateGrading,
)
from app.application.use_cases.class_map import GetClassMap
from app.application.use_cases.complete_session import CompleteSession
from app.application.use_cases.courses import Courses
from app.application.use_cases.evidence import GetEvidence
from app.application.use_cases.frames import GetFrame, IngestFrame, ReportScreenSurface
from app.application.use_cases.get_answer_audio import GetAnswerAudio
from app.application.use_cases.handover import HandoverService
from app.application.use_cases.observations import RecordObservations
from app.application.use_cases.page_image import GetPageImage
from app.application.use_cases.pairing import CreatePairing, RedeemPairing
from app.application.use_cases.profile import GetProfile, UpdateProfile
from app.application.use_cases.queries import GetReport, GetSession, ListSamples, ListSessions
from app.application.use_cases.question_editing import EditQuestionPrompt, RegenerateQuestion
from app.application.use_cases.record_face_check import RecordFaceCheck
from app.application.use_cases.record_judgment import RecordJudgment
from app.application.use_cases.record_tap import RecordTap
from app.application.use_cases.recordings import (
    RecordingLimits,
    RecordingService,
    pending_recording_settings,
)
from app.application.use_cases.results import GetResultAudio, GetStudentResult, UpdateResults
from app.application.use_cases.seed_demo import SeedDemoSessions, SeedDependencies
from app.application.use_cases.session_start import SessionStartFlow
from app.application.use_cases.speech import QuestionSpeech
from app.application.use_cases.start_session import StartSession
from app.application.use_cases.submit_turn_answer import SubmitTurnAnswer
from app.application.use_cases.usage import GetUsage
from app.config import AiMode, Settings
from app.domain.answer import AnswerRules
from app.domain.grounding import (
    handover_follow_up_problems,
    handover_question_problems,
    handover_sentence_problems,
    successor_answer_problems,
    voice_edit_problems,
)
from app.domain.session import AnswerHandling, SessionMode
from app.infrastructure.ai.claude_client import ClaudeJsonClient
from app.infrastructure.ai.claude_evaluator import ClaudeAnswerEvaluator
from app.infrastructure.ai.claude_follow_up import ClaudeFollowUpPolicy
from app.infrastructure.ai.claude_goals import ClaudeGoalDrafter
from app.infrastructure.ai.claude_handover import (
    ClaudeHandoverSummarizer,
    ClaudeInterviewFollowUp,
    ClaudeQuestionWriter,
    ClaudeSuccessorAnswerer,
    ClaudeTaskExtractor,
    ClaudeVoiceEditor,
)
from app.infrastructure.ai.claude_handwriting import ClaudeHandwritingReader
from app.infrastructure.ai.claude_questions import ClaudeQuestionGenerator
from app.infrastructure.ai.claude_rubric import ClaudeRubricDrafter
from app.infrastructure.ai.claude_style import ClaudeStyleDetector
from app.infrastructure.ai.claude_verifier import ClaudeQuestionVerifier
from app.infrastructure.ai.fake import (
    FakeAnswerEvaluator,
    FakeFollowUpPolicy,
    FakeSpeechTranscriber,
    FakeTelemetrySimulator,
)
from app.infrastructure.ai.goals import RuleBasedGoalDrafter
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
from app.infrastructure.ai.plain_questions import TemplatePlainQuestionWriter
from app.infrastructure.ai.rubric import RuleBasedRubricDrafter
from app.infrastructure.ai.scripted import (
    DemoPackSource,
    ScriptedAnswerEvaluator,
    ScriptedFollowUpPolicy,
    ScriptedQuestionGenerator,
    ScriptedSpeechTranscriber,
)
from app.infrastructure.ai.scripted_handover import HandoverDemoLoader, scripted_handover_ai
from app.infrastructure.exam_stores import (
    InMemoryFrameStore,
    InMemoryObservationLog,
    InMemoryPairingStore,
    InMemoryPresenceTracker,
)
from app.infrastructure.fake_feed import FakeExamFeedSimulator
from app.infrastructure.file_stores import (
    FileAssignmentRepository,
    FileAudioStore,
    FileCourseNotesRepository,
    FileFrameStore,
    FileHandoverRepository,
    FileObservationLog,
    FilePageImageStore,
    FilePairingStore,
    FileProfileStore,
    FileSessionRepository,
    FileSpeechStore,
    FileStartRegistry,
    prepare_data_dir,
)
from app.infrastructure.handover_store import InMemoryHandoverRepository
from app.infrastructure.integrity.rules import RuleBasedIntegrityAnalyzer
from app.infrastructure.integrity.style import RuleBasedStyleDetector
from app.infrastructure.page_images import InMemoryPageImageStore
from app.infrastructure.persistence import (
    InMemoryAssignmentRepository,
    InMemoryAudioStore,
    InMemoryCourseNotesRepository,
    InMemoryProfileStore,
    InMemorySessionRepository,
    InMemorySpeechStore,
    InMemoryStartRegistry,
)
from app.infrastructure.recording_store import FfmpegRemuxer, FileRecordingStore
from app.infrastructure.sources.github import GithubLimits, GithubRepoLoader
from app.infrastructure.sources.pages.convert import OfficeConverter
from app.infrastructure.sources.pages.handover_pages import PdfDocumentPages
from app.infrastructure.sources.pages.loader import (
    HandwritingReader,
    PageDocumentReader,
    PageFileLoader,
)
from app.infrastructure.sources.pdf import PdfLoader
from app.infrastructure.sources.samples import SampleLibrary
from app.infrastructure.system import RandomIdGenerator, SecureTokenGenerator, SystemClock
from app.infrastructure.usage_ledger import InMemoryUsageLedger, JsonlUsageLedger

logger = logging.getLogger(__name__)

Live = Literal["live", "fake"]


@dataclass(frozen=True, slots=True)
class AiStatus:
    question_generator: Live
    follow_up: Live
    evaluator: Live
    transcriber: Live
    style_detector: Literal["llm", "rules"]
    speech: Literal["live", "off"] = "off"  # 질문 읽어 주기(음성 합성)
    # 넘겨줘 업무 뽑기·질문·꼬리질문·정리(live여도 실패·시간 초과면 그때만 대본 대역)
    handover: Live = "fake"


class ModeToolkitProvider:
    """`AiToolkitProvider` 구현: 설정된 AI(live) 툴킷과 시연 대본(demo) 툴킷을 들고 있다.

    질문은 세션 모드로 고르고(demo → 대본의 검수된 질문), 답은 그 세션의 답 처리 방식으로 고른다
    (live → 설정된 AI로 받아쓰기·꼬리질문·평가, scripted → 대본). `live_answers_available`이 거짓이면
    demo 세션의 답은 늘 대본이다.
    """

    def __init__(
        self, *, live: AiToolkit, demo: AiToolkit, live_answers_available: bool = False
    ) -> None:
        self._toolkits = {SessionMode.LIVE: live, SessionMode.DEMO: demo}
        self._answers = {AnswerHandling.LIVE: live, AnswerHandling.SCRIPTED: demo}
        self._live_answers_available = live_answers_available

    def for_mode(self, mode: SessionMode) -> AiToolkit:
        return self._toolkits[mode]

    def for_answers(self, handling: AnswerHandling) -> AiToolkit:
        return self._answers[handling]

    @property
    def live_answers_available(self) -> bool:
        return self._live_answers_available


@dataclass(slots=True)
class Container:
    settings: Settings
    ai_status: AiStatus
    ai: ModeToolkitProvider
    start_session: StartSession
    session_start: SessionStartFlow
    speech: QuestionSpeech
    submit_turn_answer: SubmitTurnAnswer
    record_tap: RecordTap
    complete_session: CompleteSession
    get_session: GetSession
    get_report: GetReport
    list_sessions: ListSessions
    list_samples: ListSamples
    record_judgment: RecordJudgment
    record_face_check: RecordFaceCheck
    get_answer_audio: GetAnswerAudio
    # 학생에게 결과 보내기(#25)
    update_results: UpdateResults
    get_student_result: GetStudentResult
    get_result_audio: GetResultAudio
    create_pairing: CreatePairing
    redeem_pairing: RedeemPairing
    ingest_frame: IngestFrame
    report_screen_surface: ReportScreenSurface
    record_observations: RecordObservations
    get_evidence: GetEvidence
    get_frame: GetFrame
    seed_demo: SeedDemoSessions
    create_assignment: CreateAssignment
    get_assignment: GetAssignment
    list_assignments: ListAssignments
    submit_to_assignment: SubmitToAssignment
    draft_goals: DraftGoals
    draft_rubric: DraftRubric
    update_assignment: UpdateAssignment
    update_grading: UpdateGrading
    create_preview: CreatePreview
    get_review_queue: GetReviewQueue
    approve_review: ApproveReview
    regenerate_question: RegenerateQuestion
    edit_question: EditQuestionPrompt
    get_class_map: GetClassMap
    # 성적표·한눈에·기준별 답·여러 답 판단(§5-3)
    assignment_views: AssignmentViews
    get_page_image: GetPageImage
    get_usage: GetUsage
    get_profile: GetProfile
    update_profile: UpdateProfile
    recordings: RecordingService
    http_client: httpx.AsyncClient
    courses: Courses
    handover: HandoverService  # 넘겨줘(API.md §8)
    warnings: tuple[str, ...] = ()  # 운영자가 알아야 할 설정 문제(/api/health에 그대로 보인다)

    async def aclose(self) -> None:
        await self.http_client.aclose()


def live_answers_available(status: AiStatus) -> bool:
    """시연(demo) 과제에 응시한 사람의 답을 실제로 다룰 수 있나.

    실제 받아쓰기나 실제 꼬리질문·평가 가운데 하나라도 붙어 있으면 그렇다(없는 쪽은 실제 응시와 똑같이
    대체된다: 받아쓰기는 브라우저 받아쓰기, 꼬리질문·평가는 규칙 기반). 둘 다 없으면(AI_MODE=fake, 키 없음)
    지금까지처럼 시연 대본으로 돈다."""
    return status.follow_up == "live" or status.transcriber == "live"


def _demo_toolkit(analyzer: RuleBasedIntegrityAnalyzer, packs: DemoPackSource) -> AiToolkit:
    """시연 대본: 항상 오프라인. 시연 과제는 대본(demo.json)을, 나머지는 규칙 기반을 쓴다.

    demo 세션의 질문은 늘 여기서 나온다. 답까지 여기서 다루는 것은 대본으로 도는 세션뿐이다
    (시드의 반 학생·낭독 시연·실제 AI가 없을 때) — 그 밖의 demo 세션의 답은 live 툴킷이 다룬다."""
    return AiToolkit(
        question_generator=ScriptedQuestionGenerator(packs),
        follow_up_policy=ScriptedFollowUpPolicy(),
        evaluator=ScriptedAnswerEvaluator(),
        transcriber=ScriptedSpeechTranscriber(),
        integrity_analyzer=analyzer,
        typed_answers_allowed=True,
        telemetry_simulator=FakeTelemetrySimulator(),
        goal_drafter=RuleBasedGoalDrafter(),
        rubric_drafter=RuleBasedRubricDrafter(),
    )


@dataclass(frozen=True, slots=True)
class _LiveParts:
    toolkit: AiToolkit
    status: AiStatus
    handwriting: HandwritingReader | None
    warnings: tuple[str, ...] = ()


def build_usage_ledger(settings: Settings) -> UsageLedger:
    if settings.usage_ledger_path:
        return JsonlUsageLedger(Path(settings.usage_ledger_path))
    return InMemoryUsageLedger()


def _live_toolkit(
    settings: Settings,
    packs: DemoPackSource,
    images: InMemoryPageImageStore,
    ledger: UsageLedger | None = None,
) -> _LiveParts:
    """키가 없는 포트는 fake로 대체하고 그 사실을 기록한다."""
    wants_live = settings.ai_mode is AiMode.LIVE
    fake_questions = ScriptedQuestionGenerator(packs)
    fake_follow_up = FakeFollowUpPolicy()
    fake_evaluator = FakeAnswerEvaluator()
    rules_style = RuleBasedStyleDetector()
    rules_goals = RuleBasedGoalDrafter()
    rules_rubric = RuleBasedRubricDrafter()

    questions: QuestionGenerator = fake_questions
    follow_up: FollowUpPolicy = fake_follow_up
    evaluator: AnswerEvaluator = fake_evaluator
    style: WrittenStyleDetector = rules_style
    goals: GoalDrafter = rules_goals
    rubric: RubricDrafter = rules_rubric
    handwriting: HandwritingReader | None = None
    claude_live = False
    if wants_live and settings.anthropic_api_key:
        claude = ClaudeJsonClient(
            anthropic.AsyncAnthropic(
                api_key=settings.anthropic_api_key.get_secret_value(),
                timeout=settings.anthropic_timeout_sec,
                max_retries=0,  # 재시도는 ClaudeJsonClient가 한다(차선·장부와 함께)
            ),
            server_fallback=settings.anthropic_server_fallback,
            ledger=ledger,
            max_concurrency=settings.anthropic_max_concurrency,
        )
        questions = ClaudeQuestionGenerator(
            claude,
            model=settings.question_model,
            fallback=fake_questions,
            images=images,
            verifier=ClaudeQuestionVerifier(claude, model=settings.question_model)
            if settings.verify_questions
            else None,
        )
        goals = ClaudeGoalDrafter(claude, model=settings.question_model, fallback=rules_goals)
        rubric = ClaudeRubricDrafter(claude, model=settings.question_model, fallback=rules_rubric)
        handwriting = ClaudeHandwritingReader(claude, model=settings.question_model)
        follow_up = ClaudeFollowUpPolicy(
            claude,
            model=settings.follow_up_model,
            fallback=fake_follow_up,
            timeout_sec=settings.follow_up_timeout_sec,
        )
        evaluator = ClaudeAnswerEvaluator(
            claude, model=settings.evaluation_model, fallback=fake_evaluator
        )
        if settings.llm_style_check:
            style = ClaudeStyleDetector(claude, model=settings.style_model, fallback=rules_style)
        claude_live = True
    elif wants_live:
        logger.warning("ANTHROPIC API 키가 없어 질문 생성·꼬리질문·평가를 fake로 대체합니다")

    transcriber: SpeechTranscriber = FakeSpeechTranscriber()
    stt_live = False
    if wants_live and settings.openai_api_key:
        transcriber = OpenAISpeechTranscriber(
            openai.AsyncOpenAI(api_key=settings.openai_api_key.get_secret_value(), max_retries=0),
            model=settings.stt_model,
            ledger=ledger,
            timeout_sec=settings.stt_timeout_sec,
        )
        stt_live = True
    elif wants_live:
        logger.warning("OPENAI API 키가 없어 음성 인식을 fake로 대체합니다")

    # 실제 시험(AI_MODE=live)에서는 타이핑을 막는다 — 말로 설명하는 것이 전제다. 키를 빠뜨렸다고 조용히
    # 열리지 않는다. 여는 길은 SEOLMYEONG_TYPED_FALLBACK=true 하나뿐이다(AI_MODE=fake는 개발·테스트용이라 허용).
    typed_allowed = (
        settings.typed_fallback if settings.typed_fallback is not None else not wants_live
    )
    warnings: list[str] = []
    if wants_live and not stt_live:
        warnings.append(
            "음성 인식 미설정: 서버가 녹음을 받아쓰지 못해 브라우저 받아쓰기(device_transcript)를 "
            "써요. 받아쓰기가 없는 브라우저에서는 답할 수 없어요. SEOLMYEONG_OPENAI_API_KEY를 넣으세요."
        )
    if wants_live and typed_allowed:
        warnings.append(
            "타이핑 답변 허용(SEOLMYEONG_TYPED_FALLBACK=true): 실제 시험에서는 붙여 넣은 답을 "
            "막을 수 없어요."
        )
    toolkit = AiToolkit(
        question_generator=questions,
        follow_up_policy=follow_up,
        evaluator=evaluator,
        transcriber=transcriber,
        integrity_analyzer=RuleBasedIntegrityAnalyzer(style),
        typed_answers_allowed=typed_allowed,
        goal_drafter=goals,
        rubric_drafter=rubric,
        # 실제 시험인데 서버 음성 인식이 없을 때: 지어낸 받아쓰기 대신 브라우저가 들은 말을 쓴다.
        trusts_device_transcript=wants_live and not stt_live,
    )
    mode: Live = "live" if claude_live else "fake"
    status = AiStatus(
        question_generator=mode,
        follow_up=mode,
        evaluator=mode,
        transcriber="live" if stt_live else "fake",
        style_detector="llm" if claude_live and settings.llm_style_check else "rules",
        handover=mode,  # build_handover도 같은 조건(AI_MODE=live + Anthropic 키)으로 실제 AI를 붙인다
    )
    logger.info("AI 구성: %s, 타이핑 답변 허용(live)=%s", status, typed_allowed)
    return _LiveParts(
        toolkit=toolkit, status=status, handwriting=handwriting, warnings=tuple(warnings)
    )


@dataclass(frozen=True, slots=True)
class _Stores:
    sessions: InMemorySessionRepository
    assignments: InMemoryAssignmentRepository
    profile: InMemoryProfileStore | FileProfileStore
    audio: InMemoryAudioStore
    page_images: InMemoryPageImageStore
    frames: InMemoryFrameStore
    observations: InMemoryObservationLog
    starts: InMemoryStartRegistry
    speech: InMemorySpeechStore
    pairing: InMemoryPairingStore
    course_notes: InMemoryCourseNotesRepository


def build_stores(settings: Settings) -> _Stores:
    """메모리 또는 디스크(`store="file"`) 저장소. 디스크 쪽도 같은 포트를 따른다."""
    if settings.store == "file":
        root = prepare_data_dir(Path(settings.data_dir))
        logger.info("저장소: 디스크 %s", root.resolve())
        return _Stores(
            sessions=FileSessionRepository(root / "sessions"),
            assignments=FileAssignmentRepository(root / "assignments"),
            profile=FileProfileStore(root / "profile"),
            audio=FileAudioStore(root / "audio", max_total_bytes=settings.max_audio_store_bytes),
            page_images=FilePageImageStore(
                root / "pages", max_total_bytes=settings.max_page_image_store_bytes
            ),
            frames=FileFrameStore(
                root / "frames", capacity_per_channel=settings.frames_per_channel
            ),
            observations=FileObservationLog(root / "observations"),
            starts=FileStartRegistry(root / "starts"),
            speech=FileSpeechStore(root / "speech"),
            pairing=FilePairingStore(root / "pairing"),
            course_notes=FileCourseNotesRepository(root / "course_notes"),
        )
    return _Stores(
        sessions=InMemorySessionRepository(),
        assignments=InMemoryAssignmentRepository(),
        profile=InMemoryProfileStore(),
        audio=InMemoryAudioStore(max_total_bytes=settings.max_audio_store_bytes),
        page_images=InMemoryPageImageStore(max_total_bytes=settings.max_page_image_store_bytes),
        frames=InMemoryFrameStore(capacity_per_channel=settings.frames_per_channel),
        observations=InMemoryObservationLog(),
        starts=InMemoryStartRegistry(),
        speech=InMemorySpeechStore(),
        pairing=InMemoryPairingStore(),
        course_notes=InMemoryCourseNotesRepository(),
    )


def _live_handover_ai(
    settings: Settings | None, scripted: HandoverAi, ledger: UsageLedger | None
) -> HandoverAi:
    """Anthropic 키가 있으면(`_live_toolkit`과 같은 조건) 실제 Claude + 대역 전환 감싸기, 없으면 대본 대역."""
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

    `transcriber`(서버 음성 인식)·`voice`(질문 읽어 주기)는 설명해봐 컨테이너의 것을 함께 쓴다. 없으면
    녹음 답은 브라우저 받아쓰기만, 읽어 주기는 404다."""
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


def handover_transcriber(toolkit: AiToolkit) -> AnswerTranscriber | None:
    """넘겨줘 답하기는 실제 음성 인식만 쓴다(가짜는 설명해봐 대본을 내므로 넘겨줘 답이 될 수 없다)."""
    stt = toolkit.transcriber
    return stt if isinstance(stt, OpenAISpeechTranscriber) else None


def build_recordings(settings: Settings, stores: _Stores, clock: SystemClock) -> RecordingService:
    """응시 전체 녹화. 영상은 늘 디스크에 둔다(메모리 저장소면 임시 폴더) — 메모리에 쌓기에는 크다."""
    remuxer = FfmpegRemuxer.detect(settings.ffmpeg_path) if settings.recording_remux else None
    if settings.recording_remux and remuxer is None:
        logger.info("ffmpeg가 없어 녹화를 받은 그대로 보관합니다(탐색이 느리고 길이는 어림값)")
    root = Path(settings.data_dir) / "recordings" if settings.store == "file" else None

    return RecordingService(
        sessions=stores.sessions,
        assignments=stores.assignments,
        store=FileRecordingStore(root, remuxer=remuxer),
        clock=clock,
        limits=RecordingLimits(
            max_chunk_bytes=settings.max_recording_chunk_bytes,
            max_session_bytes=settings.max_recording_session_bytes,
            max_total_bytes=settings.max_recording_store_bytes,
        ),
        auto_finish_sec=settings.recording_auto_finish_sec,
        pending_settings=pending_recording_settings(stores.starts),
    )


def build_container(settings: Settings) -> Container:
    warnings: list[str] = []
    if settings.professor_token is None:
        warnings.append(
            "교수 토큰 미설정: 교수용 API(리포트·판정·과제 관리)가 누구에게나 열려 있어요. "
            "밖에 공개하기 전에 SEOLMYEONG_PROFESSOR_TOKEN을 넣으세요."
        )
        if settings.require_session_token:
            warnings.append(
                "세션 토큰만 강제 중: 교수 토큰이 없어 교수 화면이 학생의 제출물·쪽 그림을 열 수 "
                "없고, 리포트는 여전히 누구에게나 열려 있어요. SEOLMYEONG_PROFESSOR_TOKEN도 넣으세요."
            )
    stores = build_stores(settings)
    repository = stores.sessions
    audio_store = stores.audio
    clock = SystemClock()
    ids = RandomIdGenerator()
    rules = AnswerRules(
        main_time_limit_sec=settings.main_time_limit_sec,
        follow_up_time_limit_sec=settings.follow_up_time_limit_sec,
        grace_sec=settings.answer_grace_sec,
        max_rerecords_per_question=settings.max_rerecords_per_question,
    )

    http_client = httpx.AsyncClient(timeout=settings.github_timeout_sec)
    page_images = stores.page_images
    page_reader = PageDocumentReader(
        page_images, long_side_px=settings.page_render_px, max_pages=settings.max_pages
    )
    samples = SampleLibrary(reader=page_reader)
    ledger = build_usage_ledger(settings)
    live = _live_toolkit(settings, samples, page_images, ledger)
    warnings.extend(live.warnings)
    status = live.status
    registry = (
        SourceLoaderRegistry()
        .register("sample", samples)
        .register(
            "file",
            PageFileLoader(
                page_reader,
                OfficeConverter(
                    soffice_path=settings.soffice_path, timeout_sec=settings.convert_timeout_sec
                ),
                max_bytes=settings.max_upload_bytes,
                handwriting=live.handwriting,
            ),
        )
        .register("pdf", PdfLoader(max_bytes=settings.max_pdf_bytes))
        .register(
            "github",
            GithubRepoLoader(
                http_client,
                token=settings.github_token.get_secret_value() if settings.github_token else None,
                limits=GithubLimits(
                    max_files=settings.github_max_files,
                    max_fetch_bytes=settings.github_max_fetch_bytes,
                    max_file_bytes=settings.github_max_file_bytes,
                    fetch_concurrency=settings.github_fetch_concurrency,
                ),
            ),
        )
    )

    synthesizer: OpenAISpeechSynthesizer | None = None
    if settings.ai_mode is AiMode.LIVE and settings.openai_api_key and settings.tts_enabled:
        synthesizer = OpenAISpeechSynthesizer(
            openai.AsyncOpenAI(api_key=settings.openai_api_key.get_secret_value(), max_retries=0),
            model=settings.tts_model,
            voice=settings.tts_voice,
            ledger=ledger,
            timeout_sec=settings.tts_timeout_sec,
        )
        status = replace(status, speech="live")
    speech = QuestionSpeech(synthesizer=synthesizer, store=stores.speech, sessions=repository)

    for warning in warnings:
        logger.warning(warning)

    demo_toolkit = _demo_toolkit(RuleBasedIntegrityAnalyzer(RuleBasedStyleDetector()), samples)
    ai = ModeToolkitProvider(
        live=live.toolkit,
        demo=demo_toolkit,
        live_answers_available=live_answers_available(status),
    )
    assignments = stores.assignments

    frames = stores.frames
    # 접속 상태는 10초짜리라 메모리로 충분하다(프레임이 다시 오면 채워진다). 페어링은 디스크(#5).
    presence = InMemoryPresenceTracker()
    pairing = stores.pairing
    observations = stores.observations

    tokens = SecureTokenGenerator()
    start = StartSession(
        loader=registry,
        ai=ai,
        repository=repository,
        ids=ids,
        clock=clock,
        rules=rules,
        plain=TemplatePlainQuestionWriter(),
        tokens=tokens,
    )
    submit = SubmitTurnAnswer(repository=repository, ai=ai, audio_store=audio_store, clock=clock)
    tap = RecordTap(repository=repository)
    complete = CompleteSession(repository=repository, ai=ai, observations=observations, clock=clock)
    create_pairing = CreatePairing(
        repository=repository, pairing=pairing, tokens=tokens, clock=clock
    )
    redeem_pairing = RedeemPairing(
        pairing=pairing, presence=presence, ids=ids, tokens=tokens, clock=clock
    )
    ingest_frame = IngestFrame(
        repository=repository,
        frames=frames,
        presence=presence,
        pairing=pairing,
        ids=ids,
        clock=clock,
    )
    record_observations = RecordObservations(repository=repository, log=observations)
    record_judgment = RecordJudgment(repository=repository)
    record_face_check = RecordFaceCheck(repository=repository, clock=clock)
    create_assignment = CreateAssignment(assignments=assignments, ids=ids, clock=clock)
    submit_to_assignment = SubmitToAssignment(assignments=assignments, start=start)
    approve_review = ApproveReview(assignments=assignments, sessions=repository)
    edit_question = EditQuestionPrompt(sessions=repository, clock=clock)
    profile_store = stores.profile
    seed = SeedDemoSessions(
        SeedDependencies(
            submit_to_assignment=submit_to_assignment,
            create_assignment=create_assignment,
            submit=submit,
            tap=tap,
            complete=complete,
            create_pairing=create_pairing,
            redeem_pairing=redeem_pairing,
            ingest_frame=ingest_frame,
            record_observations=record_observations,
            record_judgment=record_judgment,
            record_face_check=record_face_check,
            approve_review=approve_review,
            edit_question=edit_question,
        ),
        ai=ai,
        catalog=samples,
        repository=repository,
        assignments=assignments,
        profile=profile_store,
        feed=FakeExamFeedSimulator(),
        clock=clock,
        course_notes=stores.course_notes,
    )
    return Container(
        settings=settings,
        ai_status=status,
        ai=ai,
        start_session=start,
        session_start=SessionStartFlow(
            start=start,
            sessions=repository,
            registry=stores.starts,
            ids=ids,
            clock=clock,
            rules=rules,
            timeout_sec=settings.generation_timeout_sec,
            on_started=speech.warm_session,  # 질문이 정해지면 읽어 줄 소리를 미리 만든다
            tokens=tokens,
        ),
        speech=speech,
        submit_turn_answer=submit,
        record_tap=tap,
        complete_session=complete,
        get_session=GetSession(repository=repository, presence=presence, clock=clock),
        get_report=GetReport(repository=repository),
        list_sessions=ListSessions(repository=repository),
        list_samples=ListSamples(catalog=samples),
        record_judgment=record_judgment,
        record_face_check=record_face_check,
        get_answer_audio=GetAnswerAudio(repository=repository, audio_store=audio_store),
        # 학생에게 결과 보내기(#25)
        update_results=UpdateResults(assignments=assignments, clock=clock),
        get_student_result=GetStudentResult(
            sessions=repository, assignments=assignments, profile=profile_store
        ),
        get_result_audio=GetResultAudio(
            results=GetStudentResult(
                sessions=repository, assignments=assignments, profile=profile_store
            ),
            audio=GetAnswerAudio(repository=repository, audio_store=audio_store),
        ),
        create_pairing=create_pairing,
        redeem_pairing=redeem_pairing,
        ingest_frame=ingest_frame,
        report_screen_surface=ReportScreenSurface(repository=repository, presence=presence),
        record_observations=record_observations,
        get_evidence=GetEvidence(repository=repository, frames=frames),
        get_frame=GetFrame(frames=frames),
        seed_demo=seed,
        create_assignment=create_assignment,
        get_assignment=GetAssignment(assignments=assignments, sessions=repository),
        list_assignments=ListAssignments(assignments=assignments, sessions=repository),
        submit_to_assignment=submit_to_assignment,
        draft_goals=DraftGoals(ai=ai),
        draft_rubric=DraftRubric(ai=ai),
        update_assignment=UpdateAssignment(assignments=assignments),
        update_grading=UpdateGrading(assignments=assignments),
        create_preview=CreatePreview(assignments=assignments, start=start),
        get_review_queue=GetReviewQueue(assignments=assignments, sessions=repository),
        approve_review=approve_review,
        regenerate_question=RegenerateQuestion(
            sessions=repository, assignments=assignments, ai=ai, clock=clock
        ),
        edit_question=edit_question,
        get_class_map=GetClassMap(assignments=assignments, sessions=repository),
        assignment_views=AssignmentViews.build(assignments=assignments, sessions=repository),
        get_page_image=GetPageImage(repository=repository, images=page_images),
        get_usage=GetUsage(ledger, credit_start_usd=settings.credit_start_usd),
        get_profile=GetProfile(store=profile_store),
        update_profile=UpdateProfile(store=profile_store),
        recordings=build_recordings(settings, stores, clock),
        http_client=http_client,
        courses=Courses(
            assignments=assignments,
            sessions=repository,
            notes=stores.course_notes,
            ids=ids,
            clock=clock,
        ),
        handover=build_handover(
            clock,
            settings=settings,
            ledger=ledger,
            data_dir=Path(settings.data_dir) if settings.store == "file" else None,
            pages=PdfDocumentPages(
                page_images,
                OfficeConverter(
                    soffice_path=settings.soffice_path, timeout_sec=settings.convert_timeout_sec
                ),
                long_side_px=settings.page_render_px,
                max_pages=settings.max_pages,
            ),
            transcriber=handover_transcriber(live.toolkit),
            voice=speech if speech.available else None,
            stt_timeout_sec=settings.stt_timeout_sec,
        ),
        warnings=tuple(warnings),
    )
