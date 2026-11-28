"""체험용 시연 데이터: 과제 5개(간호·화학·경영·수학 손풀이·코드)와 반 학생들.

실제 유스케이스를 그대로 거쳐 만든다: 과제 만들기 → 학생마다 과제에 제출(세션 시작) →
(PC+측면 카메라 방식이면) 페어링·프레임·관찰 → 턴 답변 → 탭 → 완료 → (일부) 교수 판정.
답변 문장은 체험 모드 음성 인식기(시연 대본)가 내놓는 문장을 타이핑 답변으로 넣고, 각 턴은
가상의 시간축(질문 표시 시각)을 따라 차례로 배치한다.

간호 과제는 반 전체 이해도 지도가 또렷하도록 goal마다 분포를 다르게 짰다
(goal 0은 대부분 이해함, goal 1은 절반 넘게 부분·설명 못함, goal 2는 섞임, 낭독 시연 3명).
같은 수업(성인간호학실습 Ⅱ)에 같은 사례를 단계별로 낸 지난 과제 두 개(`PastRound`)도 만든다 —
수업 단위 보기(주차별 추이·눈여겨볼 학생)가 보이게. 지난 과제는 교수 판단이 모두 끝난 상태로 둔다.
수업 노트 예시(강조한 내용·자주 막힌 곳의 계획)도 깐다.

다시 불러와도 이미 있는 시연 데이터는 그대로 둔다(같은 과제 id·세션 id) — 수업 중에 누가 버튼을
다시 눌러도 나눠 준 QR 링크와 진행 중인 응시가 끊기지 않는다. `reset=True`일 때만 앞서 시드가 만든
과제와 그 시연 세션을 지우고 새로 만든다. 어느 쪽이든 교수가 손으로 만든 과제와 세션은 건드리지 않는다.
교수 프로필이 비어 있으면 가상의 시연 프로필(`DEMO_PROFILE`)을 채운다.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from app.application.ports import (
    AiToolkitProvider,
    AssignmentRepository,
    AssignmentTemplate,
    AudioClip,
    Clock,
    CourseNotesRepository,
    ExamFeedSimulator,
    ProfileStore,
    SampleCatalog,
    SessionRepository,
    TranscriptionRequest,
)
from app.application.sources import SampleSource
from app.application.use_cases.answer_capture import AnswerInput
from app.application.use_cases.assignments import (
    ApproveReview,
    CreateAssignment,
    CreateAssignmentCommand,
    SubmitToAssignment,
    SubmitToAssignmentCommand,
)
from app.application.use_cases.complete_session import CompleteSession
from app.application.use_cases.frames import IngestFrame, IngestFrameCommand
from app.application.use_cases.observations import RecordObservations
from app.application.use_cases.pairing import CreatePairing, RedeemPairing
from app.application.use_cases.question_editing import (
    EditQuestionPrompt,
    EditQuestionPromptCommand,
)
from app.application.use_cases.record_face_check import RecordFaceCheck, RecordFaceCheckCommand
from app.application.use_cases.record_judgment import RecordJudgment, RecordJudgmentCommand
from app.application.use_cases.record_tap import RecordTap, RecordTapCommand
from app.application.use_cases.submit_turn_answer import SubmitTurnAnswer, SubmitTurnAnswerCommand
from app.domain.answer import ClientTelemetry, Turn, TurnKind
from app.domain.assessment import Verdict
from app.domain.assignment import Assignment
from app.domain.course_notes import CourseNotes, EmphasisNote, StuckPlan
from app.domain.demo_script import DemoProfile
from app.domain.exam import ChannelKind, ExamMode
from app.domain.glossary import Glossary
from app.domain.integrity import FaceCheckStatus
from app.domain.profile import ProfessorProfile
from app.domain.rubric import Blueprint, Criterion, Focus, Lens, LevelDescriptors, ReviewMode
from app.domain.session import AnswerHandling, DemoScenario, Session, SessionMode

logger = logging.getLogger(__name__)

_SILENT = AudioClip(content=b"", filename="seed.webm", content_type="audio/webm")
MAIN_SEC = 30.0
FOLLOW_UP_SEC = 12.0
GAP_BETWEEN_TURNS_MS = 8_000
# 질문과 질문 사이: 손으로 답하기(20초)와 다음 질문으로 넘어가는 시간. 실제 응시처럼 벌려 두어야
# 증거 구간이 질문마다 따로 보인다.
GAP_BETWEEN_QUESTIONS_MS = 28_000

# 실존하지 않는 학교·교수. 시연 과목이 여러 학과에 걸쳐 있어 교수학습개발센터 계정으로 둔다.
DEMO_PROFILE = ProfessorProfile(
    school="한빛대학교",
    department="교수학습개발센터",
    professor_name="김지원 교수",
    semester="2026학년도 2학기",
)

S, P, W, R = DemoProfile.STRONG, DemoProfile.PARTIAL, DemoProfile.WEAK, DemoProfile.RELAYED
_CODES = {"S": S, "P": P, "W": W, "R": R}


def script_variants(students: Sequence[DemoStudent]) -> dict[tuple[str, int], int]:
    """(이름, 기준 번호) → 시연 대본의 말투 번호. 같은 기준에서 같은 원형을 받은 학생들에게 차례로 돌려
    나눈다(첫 학생은 원형) — 여러 학생이 같은 요약·인용 문장을 공유하지 않게. 낭독 대본은 나누지 않는다."""
    seen: Counter[tuple[int, DemoProfile]] = Counter()
    plan: dict[tuple[str, int], int] = {}
    for student in students:
        if student.scenario is DemoScenario.RELAYED:
            continue
        for index, profile in enumerate(student.profiles):
            plan[(student.name, index)] = seen[(index, profile)]
            seen[(index, profile)] += 1
    return plan


def _week(roster: str) -> dict[str, str]:
    """ "이름 원형 이름 원형 …" → {이름: 원형}. 원형은 기준 순서의 S·P·W·R(예 "SPW")."""
    words = roster.split()
    return dict(zip(words[::2], words[1::2], strict=True))


# 예전 시드가 낭독 학생 이름 끝에 붙이던 꼬리표. 저장된 시드 응시에서 떼어 낼 때만 쓴다
# (`strip_legacy_name_tags`). 이름으로 relayed를 고르는 API 규칙은 `start_session.RELAYED_NAME_MARKER`.
LEGACY_RELAYED_TAG = " (시연-낭독)"


@dataclass(frozen=True, slots=True)
class DemoStudent:
    """`profiles[i]`는 goal i를 겨냥한 질문(goal이 없으면 i번째 질문)에 쓸 학생 유형.

    `answered`는 답할 질문 수(3보다 작으면 응시 중으로 남는다). `judgments`는 goal별 교수 판정.
    낭독 대본으로 돌릴 학생은 `scenario`로 직접 정한다. 이름에는 꼬리표를 붙이지 않는다 — 교수 화면이
    이름을 그대로 보여 주므로, 이름이 "읽었다"는 결론을 먼저 말하게 된다(원칙 2).
    """

    name: str
    scenario: DemoScenario = DemoScenario.HONEST
    profiles: tuple[DemoProfile, ...] = ()
    answered: int = 3
    judgments: tuple[tuple[int, Verdict], ...] = ()
    face_check: str | None = None
    with_feed: bool = False
    awaiting: bool = False  # 검수 대기로 남긴다(검수 후 응시 과제에서 교수 승인 전)
    drift: tuple[tuple[int, str], ...] = ()  # (기준 번호, 틀에서 벗어난 질문 문장) — 검수 표시 시연
    judge_rest: bool = (
        False  # `judgments`에 없는 질문도 AI 제안대로 교수 판정을 넣는다(판단이 끝난 과제)
    )


@dataclass(frozen=True, slots=True)
class PastRound:
    """같은 수업에 앞서 낸 과제 한 번: 같은 시연 제출물·같은 기준·같은 학생 이름.

    지금 과제에서 응시를 끝낸 학생만 넣는다. `profiles`는 이름 → 그 주의 원형(기준 순서, 예 "SPW"),
    `relayed`는 그 주에 낭독 대본으로 돌릴 학생. 모든 질문에 교수 판정을 넣는다 — 대부분 AI 제안 그대로,
    `overrides`(이름, 기준 번호, 판정)만 다르게.
    """

    title: str
    weeks_ago: int
    profiles: Mapping[str, str]
    relayed: tuple[str, ...] = ()
    overrides: tuple[tuple[str, int, Verdict], ...] = ()

    def student(self, current: DemoStudent) -> DemoStudent | None:
        code = self.profiles.get(current.name)
        if code is None or current.awaiting or current.answered < len(code):
            return None
        relayed = current.name in self.relayed
        return DemoStudent(
            current.name,
            DemoScenario.RELAYED if relayed else DemoScenario.HONEST,
            (R,) * len(code) if relayed else tuple(_CODES[c] for c in code),
            judgments=tuple((g, v) for n, g, v in self.overrides if n == current.name),
            judge_rest=True,
        )


@dataclass(frozen=True, slots=True)
class DemoEmphasis:
    text: str
    keywords: tuple[str, ...]
    source: str


@dataclass(frozen=True, slots=True)
class DemoClass:
    sample_id: str
    students: tuple[DemoStudent, ...]
    exam_mode: ExamMode = ExamMode.VOICE_ONLY
    template: AssignmentTemplate | None = None  # 샘플에 과제 안내가 없을 때(코드 과제)
    review_mode: ReviewMode = ReviewMode.AUTO
    past: tuple[PastRound, ...] = ()  # 같은 수업의 지난 과제(오래된 순)
    emphasis: tuple[DemoEmphasis, ...] = ()  # 수업 노트 예시: 강조한 내용
    stuck_plans: tuple[tuple[str, StuckPlan], ...] = ()  # 수업 노트 예시: 자주 막힌 곳의 계획


def _relayed(name: str, *, feed: bool = True) -> DemoStudent:
    return DemoStudent(name, DemoScenario.RELAYED, (R, R, R), with_feed=feed)


CODE_TEMPLATE = AssignmentTemplate(
    course="파이썬 프로그래밍",
    title="과제 3. 단어 빈도 세기",
    instructions=(
        "텍스트 파일을 읽어 단어마다 몇 번 나오는지 세고, 가장 많이 나온 단어 N개를 출력하는 "
        "프로그램을 작성하시오. 대소문자와 문장 부호를 어떻게 처리했는지, 어떤 단어를 세지 않기로 "
        "했는지와 그 이유를 주석이나 보고서로 설명하시오."
    ),
    goals=(
        "단어를 정규화(대소문자·문장 부호)한 이유를 설명할 수 있다",
        "세지 않기로 한 단어를 정한 이유와 그 판단이 결과에 주는 영향을 설명할 수 있다",
        "정렬해 상위 N개를 고르는 과정을 설명할 수 있다",
    ),
    criteria=(
        Criterion.of(
            0,
            "단어를 정규화(대소문자·문장 부호)한 이유를 설명할 수 있다",
            LevelDescriptors.of(
                understood="정규화를 빼면 같은 단어가 따로 세어지는 결과를 예로 들어 말한다",
                partial="대소문자를 맞춘다고는 하지만 결과가 어떻게 달라지는지 말하지 못한다",
                not_explained="'깔끔하게 하려고'처럼 이유 없이 기능만 말한다",
            ),
            Blueprint.of(
                ask="정규화하는 줄을 짚어, 그 처리를 빼면 결과가 어떻게 달라지는지 묻는다",
                lens=Lens.WHAT_IF,
                focus=Focus.CODE,
            ),
        ),
        # 자료구조 하나의 선택("리스트 대신 딕셔너리")은 지엽적이라 묻지 않는다(원칙 4). 이 과제에서
        # 결과를 실제로 바꾸는 설계 결정 — 무엇을 세고 무엇을 세지 않을지 — 을 묻는다.
        Criterion.of(
            1,
            "세지 않기로 한 단어를 정한 이유와 그 판단이 결과에 주는 영향을 설명할 수 있다",
            LevelDescriptors.of(
                understood="세지 않는 단어를 빼지 않으면 상위 목록이 어떻게 채워지는지 예를 들고, "
                "지금 고른 기준의 한계도 말한다",
                partial="어떤 단어를 뺀다고는 하지만 결과가 어떻게 달라지는지, 왜 그 단어들인지 말하지 못한다",
                not_explained="무엇이 왜 세어지지 않는지 말하지 못한다",
            ),
            Blueprint.of(
                ask="단어를 세는 함수를 짚어, 어떤 단어를 세지 않기로 했는지와 그렇게 정한 이유를 묻는다",
                lens=Lens.EVIDENCE,
                focus=Focus.CODE,
                avoid="자료구조 하나의 선택(리스트·딕셔너리)만 따로 묻지 않는다",
            ),
        ),
        Criterion.of(
            2,
            "정렬해 상위 N개를 고르는 과정을 설명할 수 있다",
            LevelDescriptors.of(
                understood="정렬 기준(개수)과 자르는 단계를 순서대로 말한다",
                partial="정렬한다는 것은 말하지만 무엇을 기준으로 하는지 빠진다",
                not_explained="상위 N개가 어떻게 나오는지 말하지 못한다",
            ),
            Blueprint.of(
                ask="정렬·출력하는 줄을 짚어, 상위 N개가 골라지는 과정을 묻는다",
                lens=Lens.PROCESS,
                focus=Focus.CODE,
            ),
        ),
    ),
)

NURSING_DRIFT_DOSE = (
    "표 3에서 산소포화도가 91%일 때 쓴 항생제의 하루 용량을 체중으로 계산하면 몇 mg인지 "
    "계산 과정을 말해 주세요."
)
NURSING_DRIFT_DRUG = "표 4에 쓴 거담제의 약 이름과 1회 용량을 말해 주세요."

# 같은 사례 보고서를 단계별로 낸 지난 과제(지금 과제가 3차). 반 전체 이해함은 1차 < 2차 < 3차로 조금씩
# 오르고, 송민혁은 이어서 내려가고(83.5 → 50.5 → 16.5), 윤시우는 이어서 오른다(33.5 → 67 → 83.5).
# 최도윤은 1차에도 낭독 대본이라 대면 확인 권장이 두 번이 된다. 나머지는 한 번만 바뀌거나 오르내려서
# 눈여겨볼 학생에 우연히 끼지 않게 짰다(직전 과제보다 30점 넘게 내려가는 학생도 송민혁뿐).
NURSING_PAST = (
    PastRound(
        title="폐렴 환자 사례 1차 — 사정과 간호진단",
        weeks_ago=6,
        profiles=_week(
            "박서윤 SPS 김도현 SPS 이하은 SWP 정민재 SWW 최도윤 RRR 강지우 PPP "
            "조예린 SWW 윤시우 PWP 장서영 PWW 임준호 SWS 한유나 PPW 오세린 PWP "
            "서지호 SSP 신하린 PWW 권태윤 SPP 황보민 SWW 안채원 SPW 송민혁 SSP "
            "류다인 SPS 전우진 PWP 문지환 SWW 배수빈 SWP"
        ),
        relayed=("최도윤",),
        overrides=(
            ("최도윤", 1, Verdict.NOT_EXPLAINED),
            ("강지우", 0, Verdict.UNDERSTOOD),
            ("장서영", 2, Verdict.PARTIAL),
        ),
    ),
    PastRound(
        title="폐렴 환자 사례 2차 — 간호계획",
        weeks_ago=3,
        profiles=_week(
            "박서윤 SPS 김도현 SPS 이하은 SWP 정민재 SWS 최도윤 PWP 강지우 SPP "
            "조예린 SWW 윤시우 SPP 장서영 PWP 임준호 SPS 한유나 SPW 오세린 SWP "
            "서지호 SSP 신하린 PWW 권태윤 SPP 황보민 SWP 안채원 SPW 송민혁 SPW "
            "류다인 SPS 전우진 SWP 문지환 SPW 배수빈 SWP"
        ),
        overrides=(
            ("조예린", 1, Verdict.PARTIAL),
            ("전우진", 0, Verdict.PARTIAL),
        ),
    ),
)
# 낱말은 대본 전사본에 일부 학생만 말한 것으로 골랐다(모두 0명이거나 모두 전원이면 보여 줄 것이 없다 —
# "가래"·"분비물"은 거의 모든 학생이 말해 뺐다).
NURSING_EMPHASIS = (
    DemoEmphasis(
        "우선순위는 원칙이 아니라 이 환자의 자료로 정한다.",
        ("객담", "SpO2"),
        "4주차 강의",
    ),
    DemoEmphasis("수분을 늘리기 전에는 심장과 신장 기능부터 본다.", ("심장", "신장"), "8주차 강의"),
    DemoEmphasis(
        "평가 자료가 바뀌면 계획도 바뀐다. '계속 관찰'은 계획이 아니다.",
        ("체위배액", "우하엽"),
        "8주차 강의",
    ),
)
NURSING_STUCK_PLANS = (
    ("분비물이 저산소의 원인", StuckPlan.DONE),  # 1차 뒤 수업에서 다뤄 2·3차에 줄었다
    ("수분을 늘리기 전 확인", StuckPlan.NEXT),
)

NURSING = DemoClass(
    sample_id="nursing-care",
    exam_mode=ExamMode.PC_SIDE_CAMERA,
    review_mode=ReviewMode.REVIEW,
    past=NURSING_PAST,
    emphasis=NURSING_EMPHASIS,
    stuck_plans=NURSING_STUCK_PLANS,
    students=(
        DemoStudent("박서윤", profiles=(S, S, S), with_feed=True),
        DemoStudent("김도현", profiles=(S, P, S), judgments=((1, Verdict.UNDERSTOOD),)),
        DemoStudent("이하은", profiles=(S, W, P)),
        DemoStudent("정민재", profiles=(S, W, S)),
        DemoStudent(
            "최도윤",
            DemoScenario.RELAYED,
            (R, R, R),
            judgments=((0, Verdict.NOT_EXPLAINED),),
            face_check="금요일 3시 연구실",
            with_feed=True,
        ),
        DemoStudent("강지우", profiles=(S, P, P)),
        DemoStudent("조예린", profiles=(S, W, W), judgments=((2, Verdict.PARTIAL),)),
        DemoStudent("윤시우", profiles=(S, S, P)),
        DemoStudent("장서영", profiles=(P, W, P)),
        DemoStudent("임준호", profiles=(S, W, S)),
        DemoStudent("한유나", profiles=(S, P, W)),
        _relayed("오세린"),
        DemoStudent("서지호", profiles=(S, S, S)),
        DemoStudent("신하린", profiles=(P, W, W)),
        DemoStudent("권태윤", profiles=(S, P, S)),
        DemoStudent("황보민", profiles=(S, W, P)),
        DemoStudent("안채원", profiles=(S, S, W)),
        DemoStudent("송민혁", profiles=(W, W, P)),
        DemoStudent("류다인", profiles=(S, P, S)),
        DemoStudent("전우진", profiles=(S, W, P)),
        DemoStudent("홍서아", profiles=(P, P, S), answered=1),
        DemoStudent("고은재", profiles=(S, S, W), answered=2),
        _relayed("문지환", feed=False),
        DemoStudent("배수빈", profiles=(S, W, S)),
        # 검수 대기(교수 승인 전): 그중 둘은 출제 틀에서 벗어난 질문이 섞여 있다.
        DemoStudent("남윤서", profiles=(S, P, S), awaiting=True),
        DemoStudent("오지후", profiles=(S, W, P), awaiting=True, drift=((0, NURSING_DRIFT_DOSE),)),
        DemoStudent("유하준", profiles=(P, P, S), awaiting=True),
        DemoStudent("차서진", profiles=(S, S, W), awaiting=True, drift=((1, NURSING_DRIFT_DRUG),)),
        DemoStudent("표민아", profiles=(S, P, P), awaiting=True),
    ),
)
CHEM = DemoClass(
    sample_id="chem-lab",
    students=(
        DemoStudent("남궁현", profiles=(S, S, P)),
        DemoStudent("유채은", profiles=(S, P, W)),
        DemoStudent("백승호", profiles=(P, S, S), judgments=((0, Verdict.UNDERSTOOD),)),
        DemoStudent("노지안", profiles=(W, P, P)),
        _relayed("차윤서", feed=False),
        DemoStudent("구민성", profiles=(S, W, S)),
        DemoStudent("탁예나", profiles=(P, P, W), answered=2),
        DemoStudent("명재원", profiles=(S, S, S)),
    ),
)
BIZ = DemoClass(
    sample_id="biz-case",
    students=(
        DemoStudent("손하율", profiles=(S, P, S)),
        DemoStudent("마준영", profiles=(P, W, P)),
        DemoStudent("석다은", profiles=(S, S, W)),
        DemoStudent("양지훈", profiles=(W, P, S)),
        DemoStudent("편소율", profiles=(S, S, S)),
        DemoStudent("진우석", profiles=(P, P, P), answered=1),
    ),
)
CALC = DemoClass(
    sample_id="calc-handwriting",
    students=(
        DemoStudent("방서진", profiles=(S, S, P)),
        DemoStudent("염도윤", profiles=(S, W, W)),
        DemoStudent("채하람", profiles=(P, S, S)),
        DemoStudent("피민준", profiles=(W, W, P)),
        DemoStudent("도은비", profiles=(S, P, S)),
        _relayed("길태오", feed=False),
    ),
)
CODE = DemoClass(
    sample_id="word-count",
    exam_mode=ExamMode.PC_SIDE_CAMERA,
    template=CODE_TEMPLATE,
    students=(
        DemoStudent("김민준", with_feed=True),
        DemoStudent("이서연", DemoScenario.RELAYED, with_feed=True),
        DemoStudent("정하준"),
        DemoStudent("윤지아", answered=2),
    ),
)
DEFAULT_CLASSES = (CODE, NURSING, CHEM, BIZ, CALC)


@dataclass(frozen=True, slots=True)
class SeedDependencies:
    submit_to_assignment: SubmitToAssignment
    create_assignment: CreateAssignment
    submit: SubmitTurnAnswer
    tap: RecordTap
    complete: CompleteSession
    create_pairing: CreatePairing
    redeem_pairing: RedeemPairing
    ingest_frame: IngestFrame
    record_observations: RecordObservations
    record_judgment: RecordJudgment
    record_face_check: RecordFaceCheck
    approve_review: ApproveReview
    edit_question: EditQuestionPrompt


@dataclass(slots=True)
class SeedResult:
    assignments: list[Assignment] = field(default_factory=list)
    sessions: list[Session] = field(default_factory=list)  # 과제 순서, 그 안에서 학생 순서
    created: bool = True  # False면 이미 있던 시연 데이터를 그대로 돌려준 것


class SeedDemoSessions:
    def __init__(
        self,
        deps: SeedDependencies,
        *,
        ai: AiToolkitProvider,
        catalog: SampleCatalog,
        repository: SessionRepository,
        assignments: AssignmentRepository,
        profile: ProfileStore,
        feed: ExamFeedSimulator | None,
        clock: Clock,
        course_notes: CourseNotesRepository | None = None,
    ) -> None:
        self._course_notes = course_notes
        self._deps = deps
        self._repository = repository
        self._assignments = assignments
        self._profile = profile
        self._ai = ai
        self._catalog = catalog
        self._feed = feed
        self._clock = clock

    async def execute(
        self, classes: tuple[DemoClass, ...] = DEFAULT_CLASSES, *, reset: bool = False
    ) -> SeedResult:
        if self._profile.get() is None:
            self._profile.save(DEMO_PROFILE)
        if not reset:
            existing = self._existing(classes)
            if existing is not None:
                return existing
        self._clear_previous()
        samples = {s.id: s for s in self._catalog.list_samples()}
        result = SeedResult()
        for class_no, demo_class in enumerate(classes):
            sample = samples.get(demo_class.sample_id)
            template = demo_class.template or (sample.assignment if sample else None)
            if sample is None or template is None:
                logger.warning("시연 과제 %s가 아직 없어 건너뜁니다", demo_class.sample_id)
                continue
            for past in demo_class.past:
                created = self._clock.now() - timedelta(weeks=past.weeks_ago)
                assignment = self._create(demo_class, template, past.title, created)
                result.assignments.append(assignment)
                pupils = [(i, past.student(s)) for i, s in enumerate(demo_class.students)]
                kept = [(i, p) for i, p in pupils if p is not None]
                styles = script_variants([p for _, p in kept])
                for index, pupil in kept:
                    variant = index % sample.variants + 1 if sample.variants else None
                    played = await self._play(assignment, pupil, variant, styles)
                    result.sessions.append(self._backdate_past(played, assignment, index))
            assignment = self._create(demo_class, template, template.title, None)
            result.assignments.append(assignment)
            styles = script_variants(demo_class.students)
            for index, student in enumerate(demo_class.students):
                variant = index % sample.variants + 1 if sample.variants else None
                played = await self._play(assignment, student, variant, styles)
                result.sessions.append(self._backdate(played, class_no, index))
            self._seed_notes(template.course, demo_class)
        return result

    def _create(
        self,
        demo_class: DemoClass,
        template: AssignmentTemplate,
        title: str,
        created_at: datetime | None,
    ) -> Assignment:
        assignment = self._deps.create_assignment.execute(
            CreateAssignmentCommand(
                course=template.course,
                title=title,
                instructions=template.instructions,
                goals=template.goals,
                criteria=template.criteria,
                exam_mode=demo_class.exam_mode,
                mode=SessionMode.DEMO,
                sample_id=demo_class.sample_id,
                review_mode=demo_class.review_mode,
            )
        )
        assignment = replace(  # demo_seed: 다시 불러올 때 지울 표시
            assignment, demo_seed=True, created_at=created_at or assignment.created_at
        )
        self._assignments.save(assignment)
        return assignment

    def _seed_notes(self, course: str, demo_class: DemoClass) -> None:
        """수업 노트 예시를 깐다. 앞서 시드가 깐 강조한 내용만 바꿔 끼우고, 교수가 더한 노트는 둔다."""
        if self._course_notes is None or not (demo_class.emphasis or demo_class.stuck_plans):
            return
        now = self._clock.now()
        demo = CourseNotes(
            course=course,
            emphasis=tuple(
                EmphasisNote.create(
                    note_id=f"demo-emphasis-{n}",
                    text=item.text,
                    keywords=item.keywords,
                    source=item.source,
                    created_at=now - timedelta(minutes=len(demo_class.emphasis) - n),
                    demo_seed=True,
                )
                for n, item in enumerate(demo_class.emphasis, start=1)
            ),
            stuck_plans={concept: plan.value for concept, plan in demo_class.stuck_plans},
        )
        self._course_notes.save(self._course_notes.get(course).reseeded(demo))

    def _existing(self, classes: tuple[DemoClass, ...]) -> SeedResult | None:
        """앞서 시드가 만든 과제와 그 과제의 세션(미리 보기 제외). 없으면 None."""
        class_order = {c.sample_id: i for i, c in enumerate(classes)}
        seeded = sorted(
            (a for a in self._assignments.list_all() if a.demo_seed),
            key=lambda a: (class_order.get(a.sample_id or "", len(class_order)), a.created_at),
        )
        if not seeded:
            return None
        by_assignment: dict[str, list[Session]] = {a.id: [] for a in seeded}
        for session in self._repository.list_all():
            if session.assignment_id in by_assignment and not session.preview:
                by_assignment[session.assignment_id].append(session)
        students = {c.sample_id: [s.name for s in c.students] for c in classes}
        result = SeedResult(assignments=seeded, created=False)
        for assignment in seeded:
            names = students.get(assignment.sample_id or "", [])

            def order(session: Session, names: list[str] = names) -> tuple[int, float]:
                known = session.student_name in names
                position = names.index(session.student_name) if known else len(names)
                return position, session.created_at.timestamp()

            result.sessions.extend(sorted(by_assignment[assignment.id], key=order))
        return result

    def strip_legacy_name_tags(self, classes: tuple[DemoClass, ...] = DEFAULT_CLASSES) -> int:
        """예전 시드가 낭독 학생 이름 끝에 붙인 " (시연-낭독)"을 저장된 시드 응시에서 떼어 낸다(이슈 #17).

        서버를 켤 때 한 번 돈다. `?reset=true`로 다시 채우지 않고 이름만 고친다 — 같은 저장소에 사람이 만든
        응시가 섞여 있어서다. 시드가 만든 응시만 고른다: 시드 과제(`demo_seed`)에 속하고, 그 과제의 시드 정의에
        낭독 학생으로 있는 이름 + 꼬리표와 정확히 같고, 낭독 대본(`relayed`·`scripted`)으로 돌았고, 만든 시각이
        과제보다 앞선다(시드는 제출 시각을 과제를 만든 뒤 과거로 돌려 놓는다 — `_backdate`. 사람은 과제가 생긴
        뒤에야 낼 수 있다). 그래서 사람이 그 이름을 직접 적어 낸 응시는 건드리지 않는다. 이름만 바꾸고
        시나리오·답 처리 방식·신호·판정은 그대로 둔다. 고친 응시 수를 돌려준다(다시 돌면 0 — 멱등).
        """
        legacy: dict[str, dict[str, str]] = {
            c.sample_id: {
                f"{s.name}{LEGACY_RELAYED_TAG}": s.name
                for s in c.students
                if s.scenario is DemoScenario.RELAYED
            }
            for c in classes
        }
        renamed = 0
        for assignment in self._assignments.list_all():
            names = legacy.get(assignment.sample_id or "", {}) if assignment.demo_seed else {}
            if not names:
                continue
            for session in self._repository.list_for_assignment(assignment.id):
                clean = names.get(session.student_name)
                if clean is None:
                    continue
                seeded = (
                    not session.preview
                    and session.mode is SessionMode.DEMO
                    and session.scenario is DemoScenario.RELAYED
                    and session.answer_handling is AnswerHandling.SCRIPTED
                    and session.created_at < assignment.created_at
                )
                if not seeded:
                    continue
                session.student_name = clean
                self._repository.save(session)
                renamed += 1
        if renamed:
            logger.info(
                "시드 응시 %d개의 이름에서 '%s' 꼬리표를 뗐습니다", renamed, LEGACY_RELAYED_TAG
            )
        return renamed

    def _backdate(self, session: Session, class_no: int, student_no: int) -> Session:
        """제출 시각을 지난 며칠에 흩어 둔다(최근 제출 목록이 모두 "방금"으로 보이지 않게).

        응시 중·검수 대기는 지금 막 들어온 것처럼 몇 분 전으로, 끝낸 응시는 과제마다 반나절씩 앞으로.
        """
        now = self._clock.now()
        if session.completed_at is None:
            started = now - timedelta(minutes=2 + (student_no * 3) % 11)
        else:
            started = now - timedelta(minutes=35 + class_no * 310 + student_no * 23)
        session.created_at = started
        if session.completed_at is not None:
            session.completed_at = started + timedelta(minutes=7 + student_no % 5)
        self._repository.save(session)
        return self._repository.get(session.id)

    def _backdate_past(self, session: Session, assignment: Assignment, student_no: int) -> Session:
        """지난 과제의 응시는 그 과제를 낸 이틀 뒤 수업 시간에 차례로 본 것으로 둔다."""
        started = assignment.created_at + timedelta(days=2, minutes=student_no * 23)
        session.created_at = started
        session.completed_at = started + timedelta(minutes=7 + student_no % 5)
        self._repository.save(session)
        return self._repository.get(session.id)

    def _clear_previous(self) -> None:
        """앞서 시드가 만든 과제와 그 과제의 시연 세션만 지운다. 실제(live) 세션은 남긴다.

        표시(`demo_seed`)가 과제에 남아 있어 서버를 다시 켠 뒤(디스크 저장소)에도 중복되지 않는다.
        """
        seeded = {a.id for a in self._assignments.list_all() if a.demo_seed}
        if not seeded:
            return
        for session in self._repository.list_all():
            if session.assignment_id in seeded and session.mode is SessionMode.DEMO:
                self._repository.remove(session.id)
        for assignment_id in seeded:
            self._assignments.remove(assignment_id)

    async def _play(
        self,
        assignment: Assignment,
        student: DemoStudent,
        variant: int | None,
        styles: Mapping[tuple[str, int], int] | None = None,
    ) -> Session:
        deps = self._deps
        session = await deps.submit_to_assignment.execute(
            SubmitToAssignmentCommand(
                assignment_id=assignment.id,
                student_name=student.name,
                source=SampleSource(sample_id=assignment.sample_id or "", variant=variant),
                scenario=student.scenario,
                demo_profiles=student.profiles,
                simulated=True,  # 반 학생은 대본으로 재생한다(서버에 실제 AI가 있어도)
            )
        )
        for criterion_index, prompt in student.drift:
            item = next(q for q in session.questions if q.question.goal_index == criterion_index)
            deps.edit_question.execute(
                EditQuestionPromptCommand(
                    session_id=session.id,
                    question_id=item.question.id,
                    prompt=prompt,
                    record_edit=False,  # 틀에서 벗어난 질문을 흉내 낸 것이지 교수가 고친 것이 아니다
                )
            )
        if session.is_awaiting_review:
            if student.awaiting:
                return self._repository.get(session.id)
            deps.approve_review.execute(assignment.id, (session.id,))  # 교수가 앞서 승인함
            session = self._repository.get(session.id)
        feed = self._feed if student.with_feed else None
        upload_token: str | None = None
        if feed is not None and session.exam_mode is ExamMode.PC_SIDE_CAMERA:
            pair = deps.create_pairing.execute(session.id)
            upload_token = deps.redeem_pairing.execute(pair.token).upload_token

        transcriber = self._ai.for_answers(AnswerHandling.SCRIPTED).transcriber
        glossary = Glossary.from_submission(session.submission)
        # 가상 시간축: 10분 전부터 차례로 질문이 보였다고 친다.
        cursor_ms = int(self._clock.now().timestamp() * 1000) - 10 * 60 * 1000
        for item in session.questions[: student.answered]:
            question = item.question
            profile = session.profile_for(question.id)
            criterion = (
                question.goal_index if question.goal_index is not None else question.order - 1
            )
            style = (styles or {}).get((student.name, criterion), 0)
            turn: Turn | None = item.main_turn
            turn_index = 0
            while turn is not None:
                duration = MAIN_SEC if turn.kind is TurnKind.MAIN else FOLLOW_UP_SEC
                script = await transcriber.transcribe(
                    TranscriptionRequest(
                        audio=_SILENT,
                        glossary=glossary,
                        question=question,
                        turn_kind=turn.kind,
                        turn_prompt=turn.prompt,
                        attempt_number=1,
                        scenario=student.scenario,
                        turn_index=turn_index,
                        profile=profile,
                        script_variant=style,
                    )
                )
                result = await deps.submit.execute(
                    SubmitTurnAnswerCommand(
                        session_id=session.id,
                        question_id=question.id,
                        turn_id=turn.id,
                        answer=AnswerInput(
                            duration_sec=duration,
                            typed_transcript=script,
                            telemetry=ClientTelemetry(shown_at_ms=cursor_ms),
                        ),
                    )
                )
                if feed is not None:
                    simulated = feed.simulate(
                        student.scenario, question, turn.kind, result.attempt.telemetry, duration
                    )
                    for frame in simulated.frames:
                        deps.ingest_frame.execute(
                            IngestFrameCommand(
                                session_id=session.id,
                                channel=frame.channel,
                                captured_at_ms=frame.at_ms,
                                content=frame.content,
                                content_type=frame.content_type,
                                upload_token=upload_token
                                if frame.channel is ChannelKind.SIDE_CAMERA
                                else None,
                            )
                        )
                    if simulated.observations:
                        deps.record_observations.execute(session.id, list(simulated.observations))
                cursor_ms += int(duration * 1000) + GAP_BETWEEN_TURNS_MS
                turn = result.next_turn
                turn_index += 1
            self._tap(session, item.question.id, profile, student.scenario)
            cursor_ms += GAP_BETWEEN_QUESTIONS_MS
        if student.answered < len(session.questions):
            return self._repository.get(session.id)
        completed = await deps.complete.execute(session.id)
        return self._judge(completed, student)

    def _tap(
        self,
        session: Session,
        question_id: str,
        profile: DemoProfile | None,
        scenario: DemoScenario,
    ) -> None:
        task = session.progress(question_id).question.tap_task
        steady = scenario is DemoScenario.HONEST and profile is not DemoProfile.WEAK
        wrong = next((c.id for c in task.choices if c.id not in task.correct), None)
        selected = sorted(task.correct) if steady or wrong is None else [wrong]
        self._deps.tap.execute(
            RecordTapCommand(
                session_id=session.id,
                question_id=question_id,
                selected=tuple(selected),
                elapsed_ms=2_800 if scenario is DemoScenario.HONEST else 9_600,
            )
        )

    def _judge(self, session: Session, student: DemoStudent) -> Session:
        deps = self._deps
        for goal, verdict in student.judgments:
            item = next(
                (q for q in session.questions if q.question.goal_index == goal),
                session.questions[min(goal, len(session.questions) - 1)],
            )
            deps.record_judgment.execute(
                RecordJudgmentCommand(
                    session_id=session.id, question_id=item.question.id, verdict=verdict
                )
            )
        if student.judge_rest:  # 판단이 끝난 과제: 나머지는 교수가 AI 제안을 그대로 받아들였다
            judged = self._repository.get(session.id)
            report = judged.require_report()
            for item in judged.questions:
                assessment = report.assessment_for(item.question.id)
                if item.professor_verdict is None and assessment is not None:
                    deps.record_judgment.execute(
                        RecordJudgmentCommand(
                            session_id=session.id,
                            question_id=item.question.id,
                            verdict=assessment.verdict,
                        )
                    )
        if student.face_check:
            deps.record_face_check.execute(
                RecordFaceCheckCommand(
                    session_id=session.id,
                    status=FaceCheckStatus.SCHEDULED,
                    note=student.face_check,
                )
            )
        return self._repository.get(session.id)
