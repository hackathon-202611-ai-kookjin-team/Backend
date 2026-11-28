"""포트: 유스케이스가 바깥 세계에 요구하는 작은 인터페이스들.

인터페이스 분리 원칙에 따라 역할마다 따로 둔다. 어댑터(실제 구현과 fake)는
infrastructure 계층에 있고, 유스케이스는 이 파일의 타입만 안다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Protocol, TypeVar

from app.domain.answer import ClientTelemetry, TurnKind
from app.domain.assessment import QuestionAssessment
from app.domain.assignment import Assignment
from app.domain.course_notes import CourseNotes
from app.domain.demo_script import DemoProfile
from app.domain.exam import (
    ChannelKind,
    ChannelPresence,
    DeviceBinding,
    Frame,
    Observation,
    PairToken,
    ScreenSurface,
)
from app.domain.glossary import Glossary
from app.domain.integrity import IntegrityReport
from app.domain.profile import ProfessorProfile
from app.domain.question import Question, QuestionDraft
from app.domain.rubric import Criterion
from app.domain.session import AnswerHandling, DemoScenario, Session, SessionMode
from app.domain.submission import MaterialKind, Submission
from app.domain.usage import UsageEntry

if TYPE_CHECKING:
    from app.application.use_cases.session_start import PendingStart

# ── 제출물 ───────────────────────────────────────────────────────────────


class SourceRequest(Protocol):
    """제출물 요청. `kind`로 어떤 로더가 처리할지 정해진다."""

    @property
    def kind(self) -> str: ...


RequestT_contra = TypeVar("RequestT_contra", contravariant=True)


class SourceLoader(Protocol[RequestT_contra]):
    """특정 종류의 제출물 하나를 읽어 `Submission`으로 만든다(종류마다 하나)."""

    async def load(self, request: RequestT_contra) -> Submission: ...


class SubmissionLoader(Protocol):
    """종류를 가리지 않고 제출물을 읽는다(보통 로더 레지스트리가 구현)."""

    async def load(self, request: SourceRequest) -> Submission: ...


@dataclass(frozen=True, slots=True)
class AssignmentTemplate:
    """시연 과제에 딸린 과제 안내(교수가 학생에게 준 그대로)."""

    course: str
    title: str
    instructions: str
    goals: tuple[str, ...]
    criteria: tuple[Criterion, ...] = ()  # 수준 문장·출제 틀까지 갖춘 루브릭(없으면 goals만)


@dataclass(frozen=True, slots=True)
class SampleInfo:
    """`variants`는 반 전체 시드용으로 같은 과제를 조금씩 다르게 낸 사본 수(0이면 없음)."""

    id: str
    title: str
    kind: MaterialKind
    description: str
    major: str | None = None
    assignment: AssignmentTemplate | None = None
    variants: int = 0


class SampleCatalog(Protocol):
    def list_samples(self) -> list[SampleInfo]: ...


# ── AI ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class QuestionBrief:
    """과제 맥락: 학생에게 준 안내문과 "확인하고 싶은 것"(goals = 기준 제목).

    - `criteria`: 루브릭 기준(수준 문장·출제 틀). 비어 있으면 goals 문장만 쓴다.
      생성기는 기준 i(위치 기준, 0부터)마다 질문 하나를 만들고 `goal_index = i`를 붙인다.
    - `sample_id`: 과제가 시연 과제에서 만들어졌을 때 그 id(체험 모드 대본을 찾는 데 쓴다).
    - `instruction`: 질문 하나 다시 만들기에서 교수가 준 지시("더 어렵게", "표를 짚어 줘").
    - `exclude`: 다시 만들 때 피할 것 — (지금 짚은 곳의 이름표, 지금 질문 문장).
    """

    instructions: str
    goals: tuple[str, ...]
    sample_id: str | None = None
    criteria: tuple[Criterion, ...] = ()
    instruction: str | None = None
    exclude: tuple[str, ...] = ()

    @classmethod
    def of(cls, assignment: Assignment) -> QuestionBrief:
        return cls(
            instructions=assignment.instructions,
            goals=assignment.goals,
            sample_id=assignment.sample_id,
            criteria=assignment.criteria,
        )

    @classmethod
    def for_criteria(
        cls,
        instructions: str,
        criteria: tuple[Criterion, ...],
        *,
        sample_id: str | None = None,
        instruction: str | None = None,
        exclude: tuple[str, ...] = (),
    ) -> QuestionBrief:
        return cls(
            instructions=instructions,
            goals=tuple(c.title for c in criteria),
            sample_id=sample_id,
            criteria=criteria,
            instruction=instruction,
            exclude=exclude,
        )

    @property
    def is_regeneration(self) -> bool:
        return self.instruction is not None or bool(self.exclude)


class QuestionGenerator(Protocol):
    """제출물의 실제 위치를 가리키는 질문 초안(탭 과제 포함)을 `count`개 만든다.

    `brief`가 있으면 과제 안내문과 goals를 겨냥해 만들고, 초안에 `goal_index`·`lens`를 붙인다.
    """

    async def generate(
        self, submission: Submission, count: int, brief: QuestionBrief | None = None
    ) -> list[QuestionDraft]: ...


class PlainQuestionWriter(Protocol):
    """같은 곳·같은 각도를 인용 없는 문장으로 바꿔 쓴다.

    근거가 확인되지 않은 질문을 교수 검수 없이 내보내지 않으려 할 때, 그 자리에 대신 넣는다.
    문장은 제출물의 값·용어를 말하지 않고, 근거 인용은 짚은 곳에서 그대로 따 온다.
    """

    def plain(self, submission: Submission, draft: QuestionDraft) -> QuestionDraft: ...


class GoalDrafter(Protocol):
    """과제 안내문에서 "확인하고 싶은 것" 초안 2~4개를 만든다(교수가 고친다)."""

    async def draft(self, instructions: str) -> list[str]: ...


class RubricDrafter(Protocol):
    """안내문(과 교수가 붙여 넣은 루브릭)에서 기준·수준 문장·출제 틀 초안 1~4개를 만든다."""

    async def draft(self, instructions: str, rubric_text: str | None = None) -> list[Criterion]: ...


@dataclass(frozen=True, slots=True)
class TurnRecord:
    """평가·꼬리질문 생성에 넘기는 턴 요약(유효한 마지막 시도 기준).

    `interjections`: 이 턴에 답하는 도중 화면에 실제로 뜬 끼어들기 질문 문장(학생이 받은 질문이다)."""

    kind: TurnKind
    prompt: str
    transcript: str
    interjections: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FollowUpContext:
    """`turns`의 마지막 항목이 방금 답한 턴이다. 꼬리질문은 그 답의 표현에서 만들어야 한다."""

    submission: Submission
    question: Question
    turns: tuple[TurnRecord, ...]
    required: bool  # True면 반드시 하나를 만들어야 한다(본 답변 직후)
    follow_up_number: int  # 만들 꼬리질문의 번호(1 또는 2)
    profile: DemoProfile | None = None  # 체험 모드 시연 대본의 학생 유형
    # 이 질문의 마지막 꼬리질문인가. 마지막이면 질문의 핵심 가운데 아직 설명하지 않은 것을 겨냥한다.
    is_final: bool = False


@dataclass(frozen=True, slots=True)
class FollowUpDraft:
    prompt: str
    reason: str


class FollowUpPolicy(Protocol):
    """학생이 방금 한 말로 꼬리질문을 만든다. 선택 상황에서 더 물을 게 없으면 None."""

    async def decide(self, context: FollowUpContext) -> FollowUpDraft | None: ...


@dataclass(frozen=True, slots=True)
class EvaluationContext:
    submission: Submission
    question: Question
    turns: tuple[TurnRecord, ...]
    profile: DemoProfile | None = None  # 체험 모드 시연 대본의 학생 유형


class AnswerEvaluator(Protocol):
    """답변을 근거와 함께 판정한다. 점수는 매기지 않는다."""

    async def evaluate(self, context: EvaluationContext) -> QuestionAssessment: ...


@dataclass(frozen=True, slots=True)
class AudioClip:
    content: bytes
    filename: str
    content_type: str


@dataclass(frozen=True, slots=True)
class TranscriptionRequest:
    audio: AudioClip
    glossary: Glossary
    question: Question
    turn_kind: TurnKind
    turn_prompt: str
    attempt_number: int
    scenario: DemoScenario | None = None
    turn_index: int = 0  # 0 = 본 턴, 1·2 = 꼬리 턴
    profile: DemoProfile | None = None  # 체험 모드 시연 대본의 학생 유형
    duration_sec: float | None = None  # 녹음 길이(지어낸 전사본을 가려내는 데 쓴다)
    script_variant: int = 0  # 시연 대본의 말투 변형 번호(0 = 원형). 시드가 학생마다 고르게 나눈다


class SpeechTranscriber(Protocol):
    """음성을 텍스트로 바꾼다. 용어집을 힌트로 받는다."""

    async def transcribe(self, request: TranscriptionRequest) -> str: ...


@dataclass(frozen=True, slots=True)
class SpeechClip:
    """읽어 준 질문 한 문장의 소리. `duration_ms`는 화면이 "다 읽었다"를 알 때 쓴다(모르면 None)."""

    content: bytes
    content_type: str = "audio/mpeg"
    duration_ms: int | None = None


class SpeechSynthesizer(Protocol):
    """글을 소리로 읽는다(면접관의 목소리). 읽는 말은 받은 문장 그대로다 — 낱말을 더하지 않는다.

    `voice_key`는 같은 문장이라도 소리가 달라지는 조건(모델·목소리·말투 지시)의 이름으로, 보관 키에 들어간다.
    실패하면 `SpeechSynthesisError`.
    """

    @property
    def voice_key(self) -> str: ...

    async def synthesize(self, text: str) -> SpeechClip: ...


class SpeechStore(Protocol):
    """읽어 준 소리 보관소. 키는 (목소리 조건 + 문장)의 해시라, 같은 문장은 한 번만 만든다."""

    def get(self, key: str) -> SpeechClip | None: ...

    def put(self, key: str, clip: SpeechClip) -> None: ...


@dataclass(frozen=True, slots=True)
class TelemetrySimulation:
    scenario: DemoScenario
    question: Question
    turn_kind: TurnKind
    duration_sec: float
    transcript: str
    base_ms: int  # 이 턴의 질문이 보인 시각으로 쓸 기준(epoch ms)


class TelemetrySimulator(Protocol):
    """체험 모드 시연 시나리오용 가짜 타이밍(실서비스 툴킷에는 없다)."""

    def simulate(self, request: TelemetrySimulation) -> ClientTelemetry | None: ...


@dataclass(frozen=True, slots=True)
class StyleAssessment:
    """문어체(낭독체) 정도 0~1과, 그렇게 본 표지들(예: "'따라서'", "'~입니다' 4문장 연속")."""

    score: float
    markers: tuple[str, ...]


class WrittenStyleDetector(Protocol):
    """전사본이 '글을 읽는 듯한' 문어체인 정도를 잰다."""

    async def assess(self, transcript: str) -> StyleAssessment: ...


@dataclass(frozen=True, slots=True)
class IntegrityContext:
    session: Session
    assessments: dict[str, QuestionAssessment]  # question_id → AI 평가
    observations: tuple[Observation, ...] = ()  # 클라이언트 온디바이스 관찰


class IntegritySignalAnalyzer(Protocol):
    """관찰 가능한 사실로 '대면 확인' 참고 신호를 만든다. 판정이 아니다."""

    async def analyze(self, context: IntegrityContext) -> IntegrityReport: ...


@dataclass(frozen=True, slots=True)
class AiToolkit:
    """한 세션 모드에서 쓰는 AI 포트 묶음과 답변 입력 정책."""

    question_generator: QuestionGenerator
    follow_up_policy: FollowUpPolicy
    evaluator: AnswerEvaluator
    transcriber: SpeechTranscriber
    integrity_analyzer: IntegritySignalAnalyzer
    typed_answers_allowed: bool
    telemetry_simulator: TelemetrySimulator | None = None
    goal_drafter: GoalDrafter | None = None
    rubric_drafter: RubricDrafter | None = None
    trusts_device_transcript: bool = False
    """서버에 음성 인식이 없을 때(실제 AI 모드), 녹음과 함께 온 브라우저 받아쓰기를 쓴다."""


class AiToolkitProvider(Protocol):
    """AI 포트 묶음을 고른다. 질문을 만들 때는 세션 모드로(`for_mode`), 답을 다룰 때(받아쓰기·꼬리질문·
    평가·확인 신호)는 그 세션의 답 처리 방식으로(`for_answers`) — 두 축은 따로 정해진다."""

    def for_mode(self, mode: SessionMode) -> AiToolkit: ...

    def for_answers(self, handling: AnswerHandling) -> AiToolkit: ...

    @property
    def live_answers_available(self) -> bool:
        """체험(demo) 세션의 답을 실제로 다룰 수 있나(서버에 실제 받아쓰기·꼬리질문 AI가 붙어 있나)."""
        ...


# ── 영속성과 시스템 ────────────────────────────────────────────────────────


class SessionRepository(Protocol):
    def add(self, session: Session) -> None: ...

    def exists(self, session_id: str) -> bool: ...

    def get(self, session_id: str) -> Session:
        """없으면 `SessionNotFoundError`."""
        ...

    def save(self, session: Session) -> None:
        """다른 요청이 먼저 저장했다면 `ConcurrentUpdateError`."""
        ...

    def list_all(self) -> list[Session]: ...

    def list_for_assignment(self, assignment_id: str) -> list[Session]:
        """그 과제에 낸 세션만(저장소 전체를 복사하지 않는다)."""
        ...

    def remove(self, session_id: str) -> None:
        """없으면 조용히 넘어간다."""
        ...


class StartRegistry(Protocol):
    """세션 시작 접수 기록(비동기 시작의 `PendingStart`)과 멱등 키 → 세션 id.

    디스크 구현은 켤 때 `generating`으로 남은 접수를 실패로 돌린다(생성 도중 서버가 꺼진 경우).
    `pending`의 값은 `use_cases.session_start.PendingStart`다.
    """

    def save_pending(self, pending: PendingStart) -> None: ...

    def pending(self, session_id: str) -> PendingStart | None: ...

    def drop_pending(self, session_id: str) -> None: ...

    def bind_key(self, key: str, session_id: str) -> None: ...

    def unbind_key(self, key: str) -> None: ...

    def session_for_key(self, key: str) -> str | None: ...


class AssignmentRepository(Protocol):
    def add(self, assignment: Assignment) -> None: ...

    def save(self, assignment: Assignment) -> None:
        """이미 있는 과제를 고친 값으로 바꾼다(없으면 `AssignmentNotFoundError`)."""
        ...

    def get(self, assignment_id: str) -> Assignment:
        """없으면 `AssignmentNotFoundError`."""
        ...

    def list_all(self) -> list[Assignment]: ...

    def remove(self, assignment_id: str) -> None:
        """없으면 조용히 넘어간다."""
        ...


class ProfileStore(Protocol):
    """교수 프로필 하나(해커톤: 교수 한 명)."""

    def get(self) -> ProfessorProfile | None: ...

    def save(self, profile: ProfessorProfile) -> None: ...


class PageImageStore(Protocol):
    """쪽 그림(PNG) 보관소. 키는 원본 파일 내용의 해시 + 쪽 번호라, 같은 파일을 낸 학생들이
    그림을 나눠 쓴다. `get`의 `width`를 주면 그 너비로 줄인 그림을 준다."""

    def has(self, key: str) -> bool: ...

    def put(self, key: str, png: bytes) -> None: ...

    def get(self, key: str, width: int | None = None) -> bytes | None: ...


class AudioStore(Protocol):
    """학생이 녹음한 원본 오디오 보관소(교수 재생용)."""

    def put(self, audio_id: str, clip: AudioClip) -> None: ...

    def get(self, audio_id: str) -> AudioClip | None: ...


class FrameStore(Protocol):
    """화면·웹캠·측면 카메라 프레임 보관소(세션·채널별 최근 N장 링 버퍼)."""

    def put(self, frame: Frame) -> None: ...

    def get(self, frame_id: str) -> Frame | None: ...

    def between(
        self, session_id: str, channel: ChannelKind, start_ms: int, end_ms: int
    ) -> list[Frame]: ...


class PresenceTracker(Protocol):
    """채널별 마지막 수신 시각과 화면 공유 대상(고빈도라 세션 밖에 둔다)."""

    def touch(self, session_id: str, channel: ChannelKind, at: datetime) -> None: ...

    def set_screen_surface(self, session_id: str, surface: ScreenSurface) -> None: ...

    def snapshot(self, session_id: str) -> ChannelPresence: ...


class PairingStore(Protocol):
    def save_token(self, token: PairToken) -> None: ...

    def take_token(self, token: str) -> PairToken | None:
        """토큰을 꺼내며 지운다(일회용). 없으면 None."""
        ...

    def save_device(self, device: DeviceBinding) -> None: ...

    def find_device(self, upload_token: str) -> DeviceBinding | None: ...


class ObservationLog(Protocol):
    def append(self, session_id: str, observations: list[Observation]) -> int: ...

    def list(self, session_id: str) -> list[Observation]: ...


class TokenGenerator(Protocol):
    """추측하기 어려운 긴 토큰(페어링·업로드 인증용)."""

    def new_token(self) -> str: ...


@dataclass(frozen=True, slots=True)
class SimulatedFrame:
    channel: ChannelKind
    at_ms: int
    content: bytes
    content_type: str = "image/jpeg"


@dataclass(frozen=True, slots=True)
class ExamFeed:
    frames: tuple[SimulatedFrame, ...]
    observations: tuple[Observation, ...]


class ExamFeedSimulator(Protocol):
    """체험용: 한 턴 동안의 화면·카메라 프레임과 관찰을 흉내 낸다."""

    def simulate(
        self, scenario: DemoScenario, question: Question, turn_kind: TurnKind,
        telemetry: ClientTelemetry, duration_sec: float,
    ) -> ExamFeed: ...  # fmt: skip


class UsageLedger(Protocol):
    """Anthropic 호출의 `usage`를 쌓아 두는 장부(비용 추정용)."""

    def record(self, entry: UsageEntry) -> None: ...

    def entries(self) -> list[UsageEntry]: ...


class Clock(Protocol):
    def now(self) -> datetime: ...


class IdGenerator(Protocol):
    def new_id(self) -> str: ...


class CourseNotesRepository(Protocol):
    """수업 노트(수업 이름마다 하나). 없는 수업은 빈 노트를 돌려준다."""

    def get(self, course: str) -> CourseNotes: ...

    def save(self, notes: CourseNotes) -> None: ...

    def list_all(self) -> list[CourseNotes]: ...
