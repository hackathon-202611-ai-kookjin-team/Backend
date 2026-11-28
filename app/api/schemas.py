"""HTTP 요청·응답 스키마(pydantic). 도메인 모델과 분리해 API 계약을 고정한다.

학생용 응답(`SessionOut`, `TurnAnswerOut`, `TapOut`, `CompleteOut`)에는 확인 신호·탭 정답·AI 판정을
넣지 않는다. 교수용 응답(`ReportOut`, `SessionListItemOut`)에만 들어간다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.api.recording_schemas import RecordingSettingsIO
from app.api.schemas_basis import BasisOut
from app.api.schemas_results import AssignmentResultsOut

VerdictValue = Literal["understood", "partial", "not_explained"]
AdjustValue = Literal[-1, 0, 1]
MapVerdictValue = Literal["understood", "partial", "not_explained", "pending"]
MaterialValue = Literal["code", "document", "pages"]
SourceKindValue = Literal["github", "pdf", "file", "sample"]
ChoiceKindValue = Literal["line", "paragraph", "region"]
BlockKindValue = Literal["text", "table", "figure", "handwriting"]
LensValue = Literal["근거", "과정", "바꿔 보기", "연결", "대안"]
FocusValue = Literal["any", "table", "figure", "text", "handwriting", "code"]
ReviewModeValue = Literal["auto", "review"]
SessionStatusValue = Literal["awaiting_review", "in_progress", "completed"]
# 비동기 시작(`?async=1`)을 쓴 클라이언트만 앞의 두 값을 본다.
StartStatusValue = Literal[
    "generating", "generation_failed", "awaiting_review", "in_progress", "completed"
]
Box = Annotated[
    list[float], Field(min_length=4, max_length=4, description="[x0,y0,x1,y1] 0~1 비율")
]
TurnKindValue = Literal["main", "follow_up"]
ExamModeValue = Literal["classroom", "pc_side_camera", "voice_only"]
AnswerHandlingValue = Literal["live", "scripted"]
ChannelValue = Literal["screen", "webcam", "side_camera"]
ObservationKindValue = Literal[
    "second_device",
    "extra_person",
    "face_missing",
    "gaze_off_while_speaking",
    "window_switch",
    "overlay_suspect",
]

# ── 공통 ────────────────────────────────────────────────────────────────


class SnippetLineOut(BaseModel):
    number: int
    text: str


class CodeAnchorOut(BaseModel):
    kind: Literal["code"] = "code"
    path: str
    line_start: int
    line_end: int
    highlight_line: int
    label: str = Field(description='짧은 위치 표기, 예: "42행"')
    snippet_lines: list[SnippetLineOut]


class DocumentAnchorOut(BaseModel):
    kind: Literal["document"] = "document"
    page: int
    paragraph: int
    label: str = Field(description='짧은 위치 표기, 예: "2쪽 3문단"')
    excerpt: str


class RegionAnchorOut(BaseModel):
    kind: Literal["region"] = "region"
    page: int
    block: int
    region_kind: BlockKindValue
    box: Box
    label: str = Field(description='짧은 위치 표기, 예: "1쪽 표 1"')
    excerpt: str


AnchorOut = Annotated[
    CodeAnchorOut | DocumentAnchorOut | RegionAnchorOut, Field(discriminator="kind")
]


class SubmissionOut(BaseModel):
    title: str
    source_kind: SourceKindValue
    source_label: str
    material: MaterialValue


class ParagraphOut(BaseModel):
    paragraph: int
    text: str


class PageOut(BaseModel):
    page: int
    paragraphs: list[ParagraphOut]


class CodeFileOut(BaseModel):
    path: str
    first_line: int
    lines: list[str]


class SheetBlockOut(BaseModel):
    block: int
    kind: BlockKindValue
    box: Box
    label: str
    text: str


class SheetOut(BaseModel):
    page: int
    width: float = Field(description="쪽 너비(pt)")
    height: float = Field(description="쪽 높이(pt)")
    image_url: str
    blocks: list[SheetBlockOut]


class SubmissionBodyOut(BaseModel):
    """제출물 본문 전체. 글은 `pages`, 코드는 질문이 짚은 파일만 `files`, 쪽 그림은 `sheets`."""

    title: str
    material: MaterialValue
    pages: list[PageOut]
    files: list[CodeFileOut]
    sheets: list[SheetOut] = []


class TapChoiceOut(BaseModel):
    id: str
    label: str
    text: str
    page: int | None = Field(default=None, description="region 보기일 때만: 쪽 번호")
    box: Box | None = Field(default=None, description="region 보기일 때만: 쪽 위 상자")


class RulesOut(BaseModel):
    main_time_limit_sec: int
    follow_up_time_limit_sec: int
    max_rerecords_per_question: int
    min_follow_ups: int
    max_follow_ups: int
    tap_time_limit_sec: int


class ProblemOut(BaseModel):
    type: str
    title: str
    status: int
    code: str
    message: str
    detail: str | None = None
    instance: str | None = None


# ── 상태 확인·샘플 ────────────────────────────────────────────────────────


class AiStatusOut(BaseModel):
    question_generator: Literal["live", "fake"]
    follow_up: Literal["live", "fake"]
    evaluator: Literal["live", "fake"]
    transcriber: Literal["live", "fake"]
    style_detector: Literal["llm", "rules"]
    speech: Literal["live", "off"] = Field(
        default="off", description="질문 읽어 주기(음성 합성). live면 턴마다 speech_url이 온다"
    )
    handover: Literal["live", "fake"] = Field(
        default="fake",
        description="넘겨줘 업무 뽑기·질문·꼬리질문·정리. live여도 실패·시간 초과면 그때만 대본 대역",
    )


class HealthAuthOut(BaseModel):
    professor_token_required: bool = Field(
        description="true면 교수용 API에 `Authorization: Bearer <토큰>`이 필요하다"
    )
    session_token_required: bool = Field(
        default=False, description="true면 학생 API에 `X-Session-Token`이 필요하다"
    )


class HealthOut(BaseModel):
    status: Literal["ok"] = "ok"
    ai: AiStatusOut
    auth: HealthAuthOut
    typed_answers_allowed: dict[Literal["live", "demo"], bool]
    demo_answers: AnswerHandlingValue = Field(
        default="scripted",
        description="시연(demo) 과제에 사람이 새로 응시하면 그 답을 어떻게 다루나. live: 실제로 받아쓰고·이어 "
        "묻고·평가한다(질문만 대본). scripted: 서버에 실제 AI가 없어 대본으로 돈다",
    )
    warnings: list[str] = Field(
        default_factory=list, description="운영자가 알아야 할 설정 문제(없으면 빈 배열)"
    )


class UsageTotalOut(BaseModel):
    key: str = Field(description="용도(질문 생성·꼬리질문·답변 평가 …) 또는 모델 id")
    calls: int
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    cost_usd: float
    failed_calls: int = Field(default=0, description="이 가운데 쓸 수 없었던 호출")
    audio_seconds: float = Field(default=0.0, description="음성 호출이면 소리 길이의 합(초)")


class SpeechUsageOut(BaseModel):
    """OpenAI 음성(받아쓰기·읽어 주기) 사용량. 위의 Anthropic 값·추정 잔액과 따로 센다."""

    calls: int = 0
    failed_calls: int = 0
    audio_seconds: float = 0.0
    estimated_spend_usd: float = 0.0
    by_purpose: list[UsageTotalOut] = []


class UsageOut(BaseModel):
    calls: int
    failed_calls: int = Field(
        default=0, description="실패·시간 초과·거절·잘림으로 쓸 수 없었던 호출 수(calls에 포함)"
    )
    estimated_spend_usd: float
    credit_start_usd: float
    estimated_remaining_usd: float
    by_purpose: list[UsageTotalOut]
    by_model: list[UsageTotalOut]
    first_at: datetime | None
    last_at: datetime | None
    note: str = Field(description="추정치의 범위 설명")
    speech: SpeechUsageOut = Field(
        default_factory=SpeechUsageOut, description="OpenAI 음성 인식·음성 합성 사용량(따로 셈)"
    )


class AssignmentTemplateOut(BaseModel):
    course: str
    title: str
    instructions: str
    goals: list[str]
    criteria: list[CriterionOut] = Field(
        default_factory=list,
        description="수준 문장·출제 틀까지 갖춘 루브릭(과제 만들기 미리 채우기)",
    )


class SampleOut(BaseModel):
    id: str
    title: str
    kind: MaterialValue
    description: str
    major: str | None = Field(default=None, description='전공, 예: "간호학"')
    assignment: AssignmentTemplateOut | None = Field(
        default=None, description="시연 과제에 딸린 과제 안내(과제 만들기 미리 채우기용)"
    )


# ── 세션 시작 ────────────────────────────────────────────────────────────


class SpeechLineOut(BaseModel):
    id: str
    text: str = Field(description="읽는 문장(화면의 문구와 글자까지 같다)")
    speech_url: str | None
    speech_duration_ms: int | None


class GithubSourceIn(BaseModel):
    kind: Literal["github"]
    url: str = Field(examples=["https://github.com/owner/repo"])


class SampleSourceIn(BaseModel):
    kind: Literal["sample"]
    sample_id: str = Field(examples=["word-count"])


SourceIn = Annotated[GithubSourceIn | SampleSourceIn, Field(discriminator="kind")]


class StartSessionIn(BaseModel):
    student_name: str = Field(min_length=1, max_length=40)
    source: SourceIn
    mode: Literal["live", "demo"] = "live"
    exam_mode: ExamModeValue = Field(
        default="voice_only", description="시험 방식: classroom / pc_side_camera / voice_only"
    )
    scenario: Literal["honest", "relayed"] | None = Field(
        default=None,
        description="demo 모드 전용 시연 시나리오. 비우면 이름에 '(시연-낭독)'이 있을 때 relayed",
    )


# ── 학생용 세션 상태 ──────────────────────────────────────────────────────


class TurnOut(BaseModel):
    id: str
    kind: TurnKindValue
    prompt: str
    time_limit_sec: int
    status: Literal["pending", "answered"]
    attempts_used: int
    transcript: str | None = Field(description="유효한(마지막) 시도의 전사본")
    speech_url: str | None = Field(
        default=None,
        description="이 턴의 문장을 읽어 주는 소리(audio/mpeg). 음성 합성이 꺼져 있으면 null",
    )
    speech_duration_ms: int | None = Field(
        default=None, description="그 소리의 길이. 아직 만들지 않았으면 null(소리의 ended로 안다)"
    )


class TapTaskOut(BaseModel):
    """학생용 탭 과제(정답 없음)."""

    prompt: str
    time_limit_sec: int
    choice_kind: ChoiceKindValue
    choices: list[TapChoiceOut]
    done: bool


class InterjectionOut(BaseModel):
    """학생이 trigger_terms 중 하나를 말하면 클라이언트가 바로 띄우는 끼어들기 질문."""

    id: str
    trigger_terms: list[str]
    prompt: str


class ChannelOut(BaseModel):
    status: Literal["connected", "missing"]
    required: bool
    last_seen_at: datetime | None


class ChannelsOut(BaseModel):
    screen: ChannelOut
    webcam: ChannelOut
    side_camera: ChannelOut
    screen_surface: Literal["monitor", "window", "browser"] | None
    last_seen_at: datetime | None


class QuestionReviewOut(BaseModel):
    flags: list[str] = Field(description="출제 틀과 맞지 않는 점(빈 배열이면 문제 없음)")
    approved: bool = Field(description="응시가 열렸나(검수 대기 중이면 false)")


class QuestionEditOut(BaseModel):
    kind: Literal["prompt", "regenerate"]
    original_prompt: str
    edited_at: datetime


class QuestionOut(BaseModel):
    edits: list[QuestionEditOut] = Field(default_factory=list)
    id: str
    order: int
    prompt: str
    topic: str
    intent: str | None = Field(
        default=None,
        description="이 질문으로 확인하려는 것(기대하는 답의 방향). 교수용 — 학생이 응시하는 "
        "세션에서는 null(답을 알려 주게 되므로 내려보내지 않는다)",
    )
    anchor: AnchorOut
    status: Literal["pending", "in_progress", "done"]
    turns: list[TurnOut]
    current_turn_id: str | None
    rerecords_left: int
    rerecordable_turn_id: str | None = Field(description="지금 재녹음할 수 있는 턴(없으면 null)")
    tap_task: TapTaskOut
    interjections: list[InterjectionOut]
    goal_index: int | None = Field(default=None, description="과제 goals 중 겨냥한 것(0부터)")
    goal: str | None = Field(default=None, description="겨냥한 goal 문장")
    lens: LensValue | None = None
    review: QuestionReviewOut = Field(description="검수 정보: 출제 틀과 맞지 않는 점·승인 여부")
    evidence: list[str] = Field(
        default_factory=list,
        description="질문이 기대는 제출물 속 원문 인용(짚은 곳에 그대로 있음이 확인된 것만)",
    )
    speech_url: str | None = Field(
        default=None, description="질문 문장(본 턴)을 읽어 주는 소리. 본 턴의 speech_url과 같다"
    )
    speech_duration_ms: int | None = None


class ProgressOut(BaseModel):
    done: int
    total: int


class GenerationErrorOut(BaseModel):
    status: int = Field(description="동기 시작이었다면 받았을 HTTP 상태(4xx면 다시 올려야 한다)")
    code: str
    message: str


class SessionOut(BaseModel):
    id: str
    assignment_id: str | None = None
    student_name: str
    status: StartStatusValue = Field(
        description="awaiting_review면 교수 검수 전: questions는 비고 progress.total만 채워진다. "
        "generating·generation_failed는 비동기 시작(`?async=1`)에서만 나온다"
    )
    generation_error: GenerationErrorOut | None = Field(
        default=None, description="status가 generation_failed일 때 왜 실패했나"
    )
    session_token: str | None = Field(
        default=None,
        description="이 응시의 토큰. 세션을 만든 요청(POST)의 응답에만 실린다 — 조회(GET)에서는 늘 null. "
        "학생 화면은 보관했다가 `X-Session-Token` 헤더로 보낸다",
    )
    preview: bool = Field(default=False, description="교수의 미리 보기 세션")
    mode: Literal["live", "demo"] = Field(
        description="질문의 출처. live: AI가 제출물을 읽고 만든다. demo: 시연 대본의 검수된 질문·규칙 기반"
        "(바로 나온다). 답을 어떻게 다루는지는 `answers`가 말한다"
    )
    answers: AnswerHandlingValue = Field(
        default="live",
        description="이 응시의 답을 어떻게 다루나. live: 서버에 붙은 AI로 녹음을 실제로 받아쓰고, 그 말로 "
        "이어 묻고, 평가한다(어느 어댑터인지는 `/api/health`의 `ai`). scripted: 시연 대본 — 녹음을 받아쓰지 "
        "않고 준비된 답·이어 묻기·판정을 쓴다. `mode: demo`라도 서버에 실제 AI가 있고 사람이 과제에 응시하면 live다",
    )
    exam_mode: ExamModeValue
    scenario: Literal["honest", "relayed"] | None = Field(
        description="대본으로 도는 세션(`answers: scripted`)의 시연 시나리오. 답을 실제로 다루면 null"
    )
    created_at: datetime
    submission: SubmissionOut
    rules: RulesOut
    channels: ChannelsOut
    typed_answers_allowed: bool
    progress: ProgressOut
    current_question_id: str | None
    current_turn_id: str | None
    can_complete: bool
    questions: list[QuestionOut]
    recording: RecordingSettingsIO = Field(
        default_factory=RecordingSettingsIO,
        description="이 응시의 녹화 방식(과제 설정). full이면 안내를 보여 주고 동의를 받은 뒤 녹화를 시작한다",
    )
    recording_consent_at: datetime | None = Field(
        default=None, description="학생이 녹화에 동의한 시각(아직이면 null)"
    )


# ── 답변·탭·완료 ─────────────────────────────────────────────────────────


class TurnAnswerOut(BaseModel):
    question_id: str
    turn_id: str
    transcript: str
    attempt: int
    rerecords_left: int
    next_turn: TurnOut | None
    question_done: bool
    next_question_id: str | None


class TapIn(BaseModel):
    selected: list[str | int] | str | int = Field(
        description="고른 줄 번호(코드) 또는 '쪽-문단' id(글)"
    )
    elapsed_ms: int = Field(ge=0, le=600_000)


class TapOut(BaseModel):
    question_id: str
    recorded: bool = True


class CompleteOut(BaseModel):
    session_id: str
    status: Literal["completed"] = "completed"
    report_ready: bool = True


# ── 교수용 ──────────────────────────────────────────────────────────────


class VerdictCountsOut(BaseModel):
    understood: int
    partial: int
    not_explained: int


class SignalOut(BaseModel):
    code: str
    label_ko: str
    detail_ko: str
    weight: float
    turn_id: str | None
    at_ms: int | None = Field(
        description="근거 시각(클라이언트 시계 epoch ms) — 증거 구간·타임라인 이동용"
    )


class TimelineOut(BaseModel):
    """질문이 보인 순간을 0으로 한 ms 단위 타임라인(값이 없으면 null)."""

    shown_at_ms: int | None
    record_started_ms: int | None
    speech_onset_ms: int | None
    speech_segments: list[tuple[int, int]]
    end_ms: int | None
    visibility_events: list[dict[str, int | str]]
    interjections_shown: list[dict[str, int | str]]


class ReportAttemptOut(BaseModel):
    number: int
    transcript: str
    duration_sec: float
    channel: Literal["voice", "typed"]
    recorded_at: datetime
    audio_url: str | None
    label: str | None = Field(
        description='표시: 재녹음이면 "질문을 이미 본 뒤 다시 녹음", 전사본이 브라우저 받아쓰기에서 '
        '왔으면 "기기 받아쓰기 사용"(둘 다면 " · "로 이음)'
    )
    transcript_source: Literal["server", "device", "typed"] = Field(
        default="server",
        description="전사본의 출처: server(서버 음성 인식) · device(브라우저 받아쓰기) · typed(타이핑)",
    )
    is_counted: bool = Field(description="평가에 쓰인 시도(마지막 시도)인지")
    timeline: TimelineOut


class ReportTurnOut(BaseModel):
    id: str
    kind: TurnKindValue
    prompt: str
    time_limit_sec: int
    reason: str | None = Field(default=None, description="꼬리질문이면 왜 이어 물었나(한 줄)")
    attempts: list[ReportAttemptOut]


class ReportTapOut(BaseModel):
    prompt: str
    time_limit_sec: int
    choice_kind: ChoiceKindValue
    choices: list[TapChoiceOut]
    correct: list[str]
    done: bool
    selected: list[str] | None
    elapsed_ms: int | None
    is_correct: bool | None
    timed_out: bool | None


class LevelsIO(BaseModel):
    understood: str = Field(default="", max_length=300)
    partial: str = Field(default="", max_length=300)
    not_explained: str = Field(default="", max_length=300)


class BlueprintIO(BaseModel):
    ask: str = Field(default="", max_length=300, description="무엇을 묻는지")
    lens: LensValue | None = Field(default=None, description="null이면 AI가 고름")
    focus: FocusValue = Field(default="any", description="어디를 짚을지")
    avoid: str = Field(default="", max_length=300, description="묻지 않을 것")
    fixed_question: str | None = Field(
        default=None, max_length=300, description="있으면 모든 학생에게 이 문장 그대로"
    )


class CriterionIn(BaseModel):
    index: int | None = Field(default=None, description="생략 가능(보낸 순서로 다시 매김)")
    title: str = Field(min_length=1, max_length=120)
    levels: LevelsIO = Field(default_factory=LevelsIO)
    blueprint: BlueprintIO = Field(default_factory=BlueprintIO)
    weight: int | None = Field(
        default=None,
        description="배점 1~100. 모든 기준에 적거나 모두 비운다(비우면 100을 고르게 나눔)",
    )


class CriterionOut(BaseModel):
    index: int
    title: str
    levels: LevelsIO
    blueprint: BlueprintIO
    weight: int = Field(description="배점(1~100)")


class CriterionBriefOut(BaseModel):
    index: int
    title: str
    levels: LevelsIO
    weight: int = Field(description="과제의 지금 기준 배점(배점을 고치면 따라 바뀐다)")


class ReportItemOut(BaseModel):
    edits: list[QuestionEditOut] = Field(default_factory=list)
    question_id: str
    order: int
    question: str
    topic: str
    intent: str
    anchor: AnchorOut
    verdict: VerdictValue = Field(description="AI가 제안한 판정(덮어쓰지 않음)")
    verdict_label_ko: str
    professor_verdict: VerdictValue | None
    professor_verdict_label_ko: str | None
    professor_adjust: AdjustValue = Field(
        default=0, description="같은 수준 안에서의 세부 조정(-1 조금 덜 · 0 · +1 조금 더)"
    )
    professor_comment: str = Field(default="", description="학생에게 보낼 교수의 한마디")
    summary: str
    summary_flags: list[str] = Field(
        default_factory=list, description='요약 사후 검사 표시(예: "요약 근거 확인 필요")'
    )
    evidence_quotes: list[str] = Field(description="학생 전사본에서 그대로 따온 구절")
    evidence: list[str] = Field(
        default_factory=list, description="질문이 기대는 제출물 속 원문 인용(확인된 것만)"
    )
    review_flags: list[str] = Field(
        default_factory=list,
        description='질문 검수 표시("근거 확인 필요", "지엽적일 수 있음", 출제 틀 위반)',
    )
    concepts_explained: list[str]
    concepts_missing: list[str] = Field(
        description="물었는데 설명하지 못한 것(본 질문·꼬리질문·끼어들기가 실제로 물은 것만)"
    )
    concepts_unasked: list[str] = Field(
        default_factory=list,
        description="기대 개념·원문에는 있지만 아무도 묻지 않은 것(참고 — 빠진 것으로 세지 않는다)",
    )
    main_coverage: float
    follow_up_coverage: float | None
    transcript: str = Field(description="본 질문에 대한 유효한 답변 전사본")
    answer_audio_url: str | None
    answer_duration_sec: float
    turns: list[ReportTurnOut]
    tap: ReportTapOut
    interjections: list[InterjectionOut]
    signals: list[SignalOut]
    goal_index: int | None = None
    goal: str | None = None
    lens: LensValue | None = None
    criterion: CriterionBriefOut | None = Field(
        default=None, description="겨냥한 루브릭 기준(수준 문장 포함). 과제 없는 세션은 null"
    )
    basis: BasisOut = Field(description="판단 근거: 말한 것의 인용·빠진 것을 물은 구절")


class IntegrityOut(BaseModel):
    needs_check: bool
    label: str | None = Field(description='needs_check일 때 "대면 확인 권장"')
    reasons: list[str]


class FaceCheckOut(BaseModel):
    status: Literal["scheduled", "done"]
    note: str
    updated_at: datetime


class ReportOut(BaseModel):
    session_id: str
    assignment_id: str | None = None
    student_name: str
    submission: SubmissionOut
    created_at: datetime
    completed_at: datetime
    overall: VerdictCountsOut
    reviewed_count: int
    integrity: IntegrityOut
    face_check: FaceCheckOut | None
    exam_mode: ExamModeValue
    session_signals: list[SignalOut] = Field(description="어느 답변 시간에도 속하지 않는 관찰")
    items: list[ReportItemOut]
    disclaimer: str
    recordings_available: bool = Field(
        default=False,
        description="이 응시의 녹화 영상이 있나(`GET /api/sessions/{id}/recordings`로 본다)",
    )


class SessionListQuestionOut(BaseModel):
    id: str
    order: int
    topic: str
    anchor_label: str
    ai_verdict: VerdictValue | None
    professor_verdict: VerdictValue | None
    professor_adjust: AdjustValue = 0
    goal_index: int | None = None
    lens: LensValue | None = None


class PaperOutlineMarkOut(BaseModel):
    question_id: str
    page: int  # pages(또는 sheets) 안의 순서(0부터)
    start: int  # 그 쪽 안에서 몇 번째 덩어리부터(0부터). 쪽 그림이면 상자 번호 - 1
    span: int  # 덩어리 몇 개
    box: Box | None = Field(default=None, description="쪽 그림(pages)일 때 상자")


class PaperSheetOut(BaseModel):
    page: int
    aspect: float = Field(description="세로 ÷ 가로(A4 세로 ≈ 1.414)")
    thumb_url: str


class PaperOutlineOut(BaseModel):
    """작은 종이 그림용 윤곽. 본문 글자는 없고 길이만 있다.

    글: 쪽마다 문단의 글자 수. 코드: 질문이 짚은 파일마다 줄의 [들여쓰기, 길이].
    쪽 그림(pages): `sheets`에 쪽마다 비율과 썸네일 주소, `marks[].box`에 상자.
    """

    material: MaterialValue
    pages: list[list[int]]
    indents: list[list[int]]
    marks: list[PaperOutlineMarkOut]
    sheets: list[PaperSheetOut] = []


class SessionListItemOut(BaseModel):
    id: str
    assignment_id: str | None = None
    student_name: str
    title: str
    source_kind: SourceKindValue
    status: SessionStatusValue
    mode: Literal["live", "demo"]
    answers: AnswerHandlingValue = Field(
        default="live",
        description="답 처리 방식(§4 `answers`). scripted면 시연 대본으로 만든 응시다",
    )
    exam_mode: ExamModeValue
    created_at: datetime
    completed_at: datetime | None
    progress: ProgressOut
    verdict_counts: VerdictCountsOut | None
    reviewed_count: int
    needs_check: bool | None
    face_check_status: Literal["scheduled", "done"] | None
    questions: list[SessionListQuestionOut]
    paper: PaperOutlineOut


class ReevaluateIn(BaseModel):
    question_id: str | None = Field(default=None, description="이 질문만(비우면 전부)")
    only_rule_based: bool = Field(
        default=False, description='true면 `summary_flags`에 "규칙 기반 평가"가 있는 질문만'
    )


class JudgmentIn(BaseModel):
    verdict: VerdictValue | None
    adjust: AdjustValue | None = Field(
        default=None,
        description="세부 조정(-1·0·1). 비우면 판정이 바뀔 때 0, 같으면 그대로",
    )
    comment: str | None = Field(
        default=None, max_length=1_000, description="학생에게 보낼 한마디(300자). 비우면 그대로"
    )


class JudgmentOut(BaseModel):
    question_id: str
    professor_verdict: VerdictValue | None
    professor_verdict_label_ko: str | None
    professor_adjust: AdjustValue = 0
    professor_comment: str = ""
    reviewed_count: int


class FaceCheckIn(BaseModel):
    status: Literal["scheduled", "done"]
    note: str = Field(default="", max_length=1000)


# ── 과제 ────────────────────────────────────────────────────────────────


class AssignmentIn(BaseModel):
    course: str = Field(default="", max_length=60)
    title: str = Field(min_length=1, max_length=120)
    instructions: str = Field(default="", max_length=8_000)
    goals: list[str] = Field(
        default_factory=list, max_length=4, description="예전 요청: criteria가 없을 때만"
    )
    criteria: list[CriterionIn] = Field(default_factory=list, max_length=4)
    exam_mode: ExamModeValue = "voice_only"
    mode: Literal["live", "demo"] = "live"
    sample_id: str | None = Field(default=None, description="시연 과제에서 만들었다면 그 id")
    review_mode: ReviewModeValue = "auto"
    recording: RecordingSettingsIO = Field(default_factory=RecordingSettingsIO)


class AssignmentUpdateIn(BaseModel):
    course: str = Field(default="", max_length=60)
    title: str = Field(min_length=1, max_length=120)
    instructions: str = Field(default="", max_length=8_000)
    criteria: list[CriterionIn] = Field(min_length=1, max_length=4)
    exam_mode: ExamModeValue = "voice_only"
    review_mode: ReviewModeValue = "auto"
    recording: RecordingSettingsIO | None = Field(
        default=None, description="비우면 지금 녹화 설정을 그대로 둔다"
    )


class AssignmentStatsOut(BaseModel):
    students: int
    completed: int
    reviewed: int = Field(description="교수가 한 질문이라도 판정한 학생 수")
    needs_check: int = Field(description="대면 확인 권장 학생 수")
    awaiting_review: int = Field(default=0, description="검수 대기 학생 수")


class AssignmentPublicOut(BaseModel):
    id: str
    course: str
    title: str
    instructions: str
    exam_mode: ExamModeValue
    mode: Literal["live", "demo"]
    accepts: list[str]
    join_path: str
    review_mode: ReviewModeValue
    sample_id: str | None = Field(
        description="시연 과제에서 만든 과제면 그 id(참여 화면의 시연 제출용)"
    )
    question_count: int = Field(
        description="학생이 받을 질문 수(루브릭 기준 수). 기준 내용은 싣지 않는다"
    )
    recording: RecordingSettingsIO = Field(
        default_factory=RecordingSettingsIO,
        description="녹화 방식. full이면 참여 화면에서 녹화한다는 것을 미리 알린다",
    )


class GradeCutsIO(BaseModel):
    A: int = Field(description="이 백분율 이상이면 A")
    B: int = Field(description="이 백분율 이상이면 B(그 밑은 C)")


class GradingOut(BaseModel):
    partial_percent: int = Field(description="부분 이해가 받는 배점 비율(%)")
    cuts: GradeCutsIO
    max_score: int = Field(description="기준 배점의 합")


class GradeCutsIn(BaseModel):
    A: int | None = None
    B: int | None = None


class GradingIn(BaseModel):
    partial_percent: int | None = Field(default=None, description="1~99. 비우면 그대로")
    cuts: GradeCutsIn | None = Field(default=None, description="0 < B < A ≤ 100. 뺀 것은 그대로")


class AssignmentOut(BaseModel):
    id: str
    course: str
    title: str
    instructions: str
    goals: list[str] = Field(description="criteria[].title (하위 호환)")
    criteria: list[CriterionOut]
    review_mode: ReviewModeValue
    exam_mode: ExamModeValue
    mode: Literal["live", "demo"]
    created_at: datetime
    sample_id: str | None
    join_path: str = Field(description="학생 입장 주소(QR) 경로")
    accepts: list[str]
    stats: AssignmentStatsOut
    recording: RecordingSettingsIO = Field(default_factory=RecordingSettingsIO)
    grading: GradingOut
    results: AssignmentResultsOut = Field(description="학생에게 결과 보내기(공개 설정)")


class GoalsIn(BaseModel):
    instructions: str = Field(min_length=1, max_length=8_000)
    mode: Literal["live", "demo"] = "live"


class GoalsOut(BaseModel):
    goals: list[str]


class RubricDraftIn(BaseModel):
    instructions: str = Field(default="", max_length=8_000)
    rubric_text: str | None = Field(
        default=None, max_length=8_000, description="교수가 붙여 넣은 루브릭(표·글)"
    )
    mode: Literal["live", "demo"] = "live"


class RubricDraftOut(BaseModel):
    criteria: list[CriterionOut]


class RegenerateIn(BaseModel):
    instruction: str | None = Field(
        default=None, max_length=200, description='예: "더 어렵게", "그래프 말고 표를 짚어 줘"'
    )


class QuestionPatchIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=200)


class ReviewItemOut(BaseModel):
    edits: list[QuestionEditOut] = Field(default_factory=list)
    session_id: str
    student_name: str
    question_id: str
    prompt: str
    anchor: AnchorOut
    lens: LensValue | None
    flags: list[str]
    evidence: list[str] = Field(default_factory=list, description="확인된 원문 인용")
    approved: bool


class ReviewGroupOut(BaseModel):
    criterion: int
    title: str
    ask: str
    items: list[ReviewItemOut]


class ReviewOut(BaseModel):
    assignment_id: str
    waiting: int = Field(description="검수 대기 세션 수")
    groups: list[ReviewGroupOut]


class ApproveIn(BaseModel):
    session_ids: list[str] | None = Field(default=None, description="비우면 검수 대기 전부")


class ApproveOut(BaseModel):
    opened: int


class MapCountsOut(BaseModel):
    understood: int
    partial: int
    not_explained: int
    pending: int


class MapEntryOut(BaseModel):
    session_id: str
    student_name: str
    question_id: str
    verdict: MapVerdictValue
    by_professor: bool
    label: str
    region_kind: BlockKindValue | None
    page: int | None
    box: Box | None


class MapGoalOut(BaseModel):
    index: int
    text: str
    asked: int
    counts: MapCountsOut
    entries: list[MapEntryOut]


class MapMarkOut(BaseModel):
    question_id: str
    goal_index: int | None
    page: int | None
    box: Box | None
    tone: MapVerdictValue


class MapStudentOut(BaseModel):
    session_id: str
    student_name: str
    status: SessionStatusValue
    needs_check: bool
    sheets: list[PaperSheetOut]
    marks: list[MapMarkOut]


class ClassMapOut(BaseModel):
    assignment_id: str
    goals: list[MapGoalOut]
    students: list[MapStudentOut]


class ProfileIn(BaseModel):
    school: str = Field(default="", max_length=60)
    department: str = Field(default="", max_length=60)
    professor_name: str = Field(default="", max_length=60)
    semester: str = Field(default="", max_length=60)


class ProfileOut(BaseModel):
    school: str = Field(description="학교 이름. 아직 정하지 않았으면 빈 문자열")
    department: str
    professor_name: str
    semester: str


class DemoSeedOut(BaseModel):
    assignments: list[AssignmentOut] = []
    sessions: list[SessionListItemOut]
    created: bool = Field(
        default=True, description="false면 이미 있던 시연 데이터를 그대로 돌려준 것(id가 같다)"
    )


# ── 원격 시험(페어링·프레임·관찰·증거) ─────────────────────────────────────


class PairingOut(BaseModel):
    pair_token: str
    pair_url: str = Field(description="휴대폰이 열 주소(QR로 보여 줌)")
    expires_at: datetime


class PairRedeemOut(BaseModel):
    session_id: str
    device_id: str
    upload_token: str = Field(description="side-frames 업로드 때 Authorization: Bearer <토큰>")
    frame_interval_ms: int = 2_000


class FrameOut(BaseModel):
    frame_id: str
    channel: ChannelValue
    captured_at_ms: int


class ScreenSurfaceIn(BaseModel):
    surface: Literal["monitor", "window", "browser"]


class ObservationIn(BaseModel):
    channel: ChannelValue
    at_ms: int = Field(ge=0, description="클라이언트 시계 epoch ms")
    kind: ObservationKindValue
    detail: str = Field(default="", max_length=200)


class ObservationsOut(BaseModel):
    accepted: int


class EvidenceFrameOut(BaseModel):
    id: str
    at_ms: int
    url: str


class EvidenceFramesOut(BaseModel):
    screen: list[EvidenceFrameOut]
    webcam: list[EvidenceFrameOut]
    side: list[EvidenceFrameOut]


class EvidenceWindowOut(BaseModel):
    start_ms: int
    end_ms: int
    reason_codes: list[str]
    reason_labels_ko: list[str]
    frames: EvidenceFramesOut


class EvidenceOut(BaseModel):
    session_id: str
    question_id: str | None
    windows: list[EvidenceWindowOut]
