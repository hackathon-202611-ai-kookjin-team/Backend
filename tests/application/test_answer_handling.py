"""질문의 출처(세션 모드)와 답 처리 방식(`AnswerHandling`)은 따로 정해진다.

시연(demo) 과제는 검수된 대본 질문을 그대로 쓰되(생성 없이 바로), 서버에 실제 AI가 있으면 사람이 한
답은 실제로 받아쓰고·그 말로 이어 묻고·평가한다. 실제 AI가 없거나 일부러 고른 흉내(시드의 반 학생·
낭독 시연)는 지금까지처럼 대본으로 돈다.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest

from app.application.errors import TypedAnswerNotAllowedError
from app.application.ports import (
    AiToolkit,
    AudioClip,
    EvaluationContext,
    FollowUpContext,
    FollowUpDraft,
    QuestionBrief,
    TranscriptionRequest,
)
from app.application.sources import SampleSource, SourceLoaderRegistry
from app.application.use_cases.answer_capture import AnswerInput
from app.application.use_cases.assignments import (
    ApproveReview,
    CreateAssignment,
    CreatePreview,
    SubmitToAssignment,
    SubmitToAssignmentCommand,
)
from app.application.use_cases.complete_session import CompleteSession
from app.application.use_cases.frames import IngestFrame
from app.application.use_cases.observations import RecordObservations
from app.application.use_cases.pairing import CreatePairing, RedeemPairing
from app.application.use_cases.question_editing import EditQuestionPrompt
from app.application.use_cases.record_face_check import RecordFaceCheck
from app.application.use_cases.record_judgment import RecordJudgment
from app.application.use_cases.record_tap import RecordTap, RecordTapCommand
from app.application.use_cases.seed_demo import (
    NURSING_PAST,
    SeedDemoSessions,
    SeedDependencies,
    SeedResult,
)
from app.application.use_cases.start_session import (
    StartSession,
    StartSessionCommand,
    plan_answers,
)
from app.application.use_cases.submit_turn_answer import SubmitTurnAnswer, SubmitTurnAnswerCommand
from app.config import AiMode, Settings
from app.container import AiStatus, _demo_toolkit, build_container, live_answers_available
from app.domain.answer import AnswerChannel, AnswerRules
from app.domain.assessment import QuestionAssessment, Verdict
from app.domain.assignment import Assignment
from app.domain.demo_script import DemoProfile
from app.domain.errors import InvalidSessionError
from app.domain.question import Question, QuestionDraft
from app.domain.session import AnswerHandling, DemoScenario, Session, SessionMode
from app.domain.submission import Submission
from app.infrastructure.exam_stores import (
    InMemoryFrameStore,
    InMemoryObservationLog,
    InMemoryPairingStore,
    InMemoryPresenceTracker,
)
from app.infrastructure.fake_feed import FakeExamFeedSimulator
from app.infrastructure.integrity.rules import RuleBasedIntegrityAnalyzer
from app.infrastructure.integrity.style import RuleBasedStyleDetector
from app.infrastructure.persistence import (
    InMemoryAssignmentRepository,
    InMemoryAudioStore,
    InMemoryProfileStore,
    InMemorySessionRepository,
)
from app.infrastructure.sources.samples import SampleLibrary
from app.infrastructure.system import SecureTokenGenerator
from tests.conftest import FixedClock, SequentialIds, StaticToolkitProvider, make_session

SPOKEN = "pH가 갑자기 확 뛰는 구간의 가운데를 잡았어요."


def spoken(text: str) -> AudioClip:
    """시험용 녹음: 받아쓰기 스텁이 이 바이트를 그대로 글로 돌려준다(= 사람이 실제로 한 말)."""
    return AudioClip(content=text.encode(), filename="a.webm", content_type="audio/webm")


@dataclass
class LiveSpies:
    """실제 AI 자리에 끼운 스텁들. 무엇이 불렸는지 남긴다."""

    generated: int = 0
    heard: list[str] = field(default_factory=list)
    follow_ups: list[FollowUpContext] = field(default_factory=list)
    evaluations: list[EvaluationContext] = field(default_factory=list)

    async def generate(
        self, submission: Submission, count: int, brief: QuestionBrief | None = None
    ) -> list[QuestionDraft]:
        self.generated += 1
        raise AssertionError("시연 과제의 질문은 대본에서 온다 — 생성기를 부르지 않는다")

    async def transcribe(self, request: TranscriptionRequest) -> str:
        text = request.audio.content.decode()
        self.heard.append(text)
        return text

    async def decide(self, context: FollowUpContext) -> FollowUpDraft | None:
        self.follow_ups.append(context)
        if not context.required:
            return None
        return FollowUpDraft(prompt="(실제 꼬리질문) 그 구간을 어떻게 찾으셨나요?", reason="실제")

    async def evaluate(self, context: EvaluationContext) -> QuestionAssessment:
        self.evaluations.append(context)
        return QuestionAssessment(
            verdict=Verdict.PARTIAL,
            summary="(실제 평가)",
            evidence_quotes=(),
            concepts_explained=(),
            concepts_missing=(),
            main_coverage=0.5,
            follow_up_coverage=0.5,
        )


class _Port:
    """스파이의 메서드 하나를 포트 하나로 내놓는다."""

    def __init__(self, spies: LiveSpies) -> None:
        self.generate = spies.generate
        self.transcribe = spies.transcribe
        self.decide = spies.decide
        self.evaluate = spies.evaluate


@dataclass
class Bench:
    spies: LiveSpies
    repo: InMemorySessionRepository
    assignments: InMemoryAssignmentRepository
    start: StartSession
    join: SubmitToAssignment
    preview: CreatePreview
    submit: SubmitTurnAnswer
    tap: RecordTap
    complete: CompleteSession
    seed: SeedDemoSessions
    library: SampleLibrary

    async def seeded(self) -> SeedResult:
        return await self.seed.execute()

    async def assignment(self, sample_id: str) -> Assignment:
        result = await self.seeded()
        return next(a for a in result.assignments if a.sample_id == sample_id)

    async def answer(self, session: Session, question: Question, turn_id: str, text: str) -> str:
        """녹음으로 답하고, 기록된 전사본을 돌려준다."""
        result = await self.submit.execute(
            SubmitTurnAnswerCommand(
                session_id=session.id,
                question_id=question.id,
                turn_id=turn_id,
                answer=AnswerInput(duration_sec=20, audio=spoken(text)),
            )
        )
        return result.attempt.transcript


def bench(*, live_available: bool) -> Bench:
    spies = LiveSpies()
    port = _Port(spies)
    library = SampleLibrary()
    live = AiToolkit(
        question_generator=port,
        follow_up_policy=port,
        evaluator=port,
        transcriber=port,
        integrity_analyzer=RuleBasedIntegrityAnalyzer(RuleBasedStyleDetector()),
        typed_answers_allowed=False,  # 실제 시험: 타이핑을 막는다
    )
    demo = _demo_toolkit(RuleBasedIntegrityAnalyzer(RuleBasedStyleDetector()), library)
    ai = StaticToolkitProvider(live=live, demo=demo, live_answers_available=live_available)
    clock, ids = FixedClock(), SequentialIds()
    repo = InMemorySessionRepository()
    assignments = InMemoryAssignmentRepository()
    start = StartSession(
        loader=SourceLoaderRegistry().register("sample", library),
        ai=ai,
        repository=repo,
        ids=ids,
        clock=clock,
        rules=AnswerRules(),
    )
    submit = SubmitTurnAnswer(repository=repo, ai=ai, audio_store=InMemoryAudioStore(), clock=clock)
    tap = RecordTap(repository=repo)
    observations = InMemoryObservationLog()
    complete = CompleteSession(repository=repo, ai=ai, observations=observations, clock=clock)
    frames, presence, pairing = (
        InMemoryFrameStore(),
        InMemoryPresenceTracker(),
        InMemoryPairingStore(),
    )
    join = SubmitToAssignment(assignments=assignments, start=start)
    tokens = SecureTokenGenerator()
    deps = SeedDependencies(
        submit_to_assignment=join,
        create_assignment=CreateAssignment(assignments=assignments, ids=ids, clock=clock),
        approve_review=ApproveReview(assignments=assignments, sessions=repo),
        edit_question=EditQuestionPrompt(sessions=repo, clock=clock),
        submit=submit,
        tap=tap,
        complete=complete,
        create_pairing=CreatePairing(repository=repo, pairing=pairing, tokens=tokens, clock=clock),
        redeem_pairing=RedeemPairing(
            pairing=pairing, presence=presence, ids=ids, tokens=tokens, clock=clock
        ),
        ingest_frame=IngestFrame(
            repository=repo, frames=frames, presence=presence, pairing=pairing, ids=ids, clock=clock
        ),
        record_observations=RecordObservations(repository=repo, log=observations),
        record_judgment=RecordJudgment(repository=repo),
        record_face_check=RecordFaceCheck(repository=repo, clock=clock),
    )
    seed = SeedDemoSessions(
        deps,
        ai=ai,
        catalog=library,
        repository=repo,
        assignments=assignments,
        profile=InMemoryProfileStore(),
        feed=FakeExamFeedSimulator(),
        clock=clock,
    )
    return Bench(
        spies=spies,
        repo=repo,
        assignments=assignments,
        start=start,
        join=join,
        preview=CreatePreview(assignments=assignments, start=start),
        submit=submit,
        tap=tap,
        complete=complete,
        seed=seed,
        library=library,
    )


def curated_prompts(library: SampleLibrary, sample_id: str) -> list[str]:
    pack = library.demo_pack(sample_id)
    assert pack is not None
    return [q.prompt for q in pack.questions]


def scripted_answer(question: Question, profile: DemoProfile = DemoProfile.STRONG) -> str:
    assert question.script is not None
    script = question.script.for_profile(profile)
    assert script is not None
    return script.turns[0].answer


async def join_as_person(
    b: Bench, sample_id: str = "chem-lab", scenario: DemoScenario | None = DemoScenario.HONEST
) -> Session:
    """화면이 보내는 그대로: 시연 과제 링크에서 이름을 적고 예시 과제로 시작("직접 설명"이 기본값)."""
    assignment = await b.assignment(sample_id)
    return await b.join.execute(
        SubmitToAssignmentCommand(
            assignment_id=assignment.id,
            student_name="심사위원",
            source=SampleSource(sample_id=sample_id),
            scenario=scenario,
        )
    )


# ── 대본 질문 + 실제 답 처리 ────────────────────────────────────────────────


async def test_seeded_assignment_keeps_curated_questions_and_handles_answers_live() -> None:
    b = bench(live_available=True)
    session = await join_as_person(b)

    # 질문은 대본의 검수된 질문 그대로이고, 생성기는 불리지 않았다(기다림·생성 비용 없음)
    assert session.mode is SessionMode.DEMO
    assert [i.question.prompt for i in session.questions] == curated_prompts(b.library, "chem-lab")
    assert b.spies.generated == 0
    # 답은 실제로 다룬다: 흉내 낼 학생(시나리오·프로필)이 없다
    assert session.answer_handling is AnswerHandling.LIVE
    assert session.scenario is None
    assert all(session.profile_for(i.question.id) is None for i in session.questions)

    item = session.questions[0]
    heard = await b.answer(session, item.question, item.main_turn.id, SPOKEN)
    assert heard == SPOKEN  # 사람이 한 말 그대로 — 대본의 답으로 바뀌지 않는다
    assert heard != scripted_answer(item.question)
    stored = b.repo.get(session.id).questions[0]
    attempt = stored.main_turn.latest
    assert attempt is not None and attempt.channel is AnswerChannel.VOICE
    assert not attempt.telemetry.has_speech_timing  # 흉내 낸 발화 타이밍을 채우지 않는다
    assert stored.turns[1].prompt.startswith("(실제 꼬리질문)")


async def test_live_follow_up_and_evaluation_get_the_curated_context() -> None:
    b = bench(live_available=True)
    session = await join_as_person(b, "nursing-care")
    assert session.is_awaiting_review  # 간호 과제는 검수 후 응시
    b.seed._deps.approve_review.execute(session.assignment_id or "", (session.id,))
    session = b.repo.get(session.id)
    for item in session.questions:
        turn_id: str | None = item.main_turn.id
        while turn_id is not None:
            result = await b.submit.execute(
                SubmitTurnAnswerCommand(
                    session_id=session.id,
                    question_id=item.question.id,
                    turn_id=turn_id,
                    answer=AnswerInput(duration_sec=20, audio=spoken("가래가 막고 있어서요.")),
                )
            )
            turn_id = result.next_turn.id if result.next_turn else None
        b.tap.execute(
            RecordTapCommand(
                session_id=session.id,
                question_id=item.question.id,
                selected=tuple(sorted(item.question.tap_task.correct)),
                elapsed_ms=2_000,
            )
        )
    done = await b.complete.execute(session.id)

    first = b.spies.follow_ups[0]
    pack = b.library.demo_pack("nursing-care")
    assert pack is not None
    question = first.question
    # 대본 질문의 기대 개념·의도와, 시연 과제 루브릭의 수준 문장·출제 틀이 실제 꼬리질문·평가에 그대로 간다
    assert question.concepts == pack.questions[0].concepts
    assert question.intent == pack.questions[0].intent
    assert question.criterion is not None
    assert question.criterion.levels.understood and question.criterion.blueprint.ask
    assert "비효과적 기도청결" in first.submission.anchor_text(question.anchor)
    assert first.profile is None and first.turns[-1].transcript == "가래가 막고 있어서요."
    assert len(b.spies.evaluations) == len(session.questions)
    assert all(e.profile is None and e.question.criterion for e in b.spies.evaluations)
    assert done.report is not None
    assert {e.assessment.summary for e in done.report.evaluations} == {"(실제 평가)"}


async def test_typed_answers_follow_the_live_rule_when_answers_are_live() -> None:
    b = bench(live_available=True)
    session = await join_as_person(b)
    item = session.questions[0]
    with pytest.raises(TypedAnswerNotAllowedError):
        await b.submit.execute(
            SubmitTurnAnswerCommand(
                session_id=session.id,
                question_id=item.question.id,
                turn_id=item.main_turn.id,
                answer=AnswerInput(duration_sec=20, typed_transcript="붙여 넣은 답"),
            )
        )


async def test_professor_preview_on_a_seeded_assignment_also_hears_the_real_answer() -> None:
    b = bench(live_available=True)
    assignment = await b.assignment("chem-lab")
    preview = await b.preview.execute(assignment.id, SampleSource(sample_id="chem-lab"))
    assert preview.answer_handling is AnswerHandling.LIVE and b.spies.generated == 0


# ── 대본으로 남는 경우 ─────────────────────────────────────────────────────


async def test_without_live_adapters_the_scripted_path_is_unchanged() -> None:
    b = bench(live_available=False)
    session = await join_as_person(b)
    assert session.answer_handling is AnswerHandling.SCRIPTED
    assert session.scenario is DemoScenario.HONEST
    item = session.questions[0]
    heard = await b.answer(session, item.question, item.main_turn.id, SPOKEN)
    assert heard == scripted_answer(item.question)  # 지금까지처럼 대본의 답
    script = item.question.script
    assert script is not None
    strong = script.for_profile(DemoProfile.STRONG)
    assert strong is not None
    assert b.repo.get(session.id).questions[0].turns[1].prompt == strong.turns[1].follow_up
    assert not b.spies.heard and not b.spies.follow_ups
    # 타이핑도 지금까지처럼 된다
    follow = b.repo.get(session.id).questions[0].turns[1]
    await b.submit.execute(
        SubmitTurnAnswerCommand(
            session_id=session.id,
            question_id=item.question.id,
            turn_id=follow.id,
            answer=AnswerInput(duration_sec=10, typed_transcript="타이핑한 답이에요."),
        )
    )


@pytest.mark.parametrize("name", ["심사위원", "심사위원 (시연-낭독)"])
async def test_a_chosen_relayed_simulation_stays_scripted(name: str) -> None:
    b = bench(live_available=True)
    assignment = await b.assignment("chem-lab")
    explicit = None if "시연-낭독" in name else DemoScenario.RELAYED
    session = await b.join.execute(
        SubmitToAssignmentCommand(
            assignment_id=assignment.id,
            student_name=name,
            source=SampleSource(sample_id="chem-lab"),
            scenario=explicit,
        )
    )
    assert session.answer_handling is AnswerHandling.SCRIPTED
    assert session.scenario is DemoScenario.RELAYED
    item = session.questions[0]
    heard = await b.answer(session, item.question, item.main_turn.id, SPOKEN)
    assert scripted_answer(item.question, DemoProfile.RELAYED) in heard
    assert not b.spies.heard


async def test_a_session_started_in_demo_mode_without_an_assignment_stays_offline() -> None:
    """과제 없이 `mode: demo`로 여는 것은 "네트워크 없이"를 고른 것이다 — 실제 AI를 부르지 않는다."""
    b = bench(live_available=True)
    session = await b.start.execute(
        StartSessionCommand(
            student_name="홍길동",
            source=SampleSource(sample_id="chem-lab"),
            mode=SessionMode.DEMO,
            scenario=DemoScenario.HONEST,
        )
    )
    assert session.answer_handling is AnswerHandling.SCRIPTED
    assert session.scenario is DemoScenario.HONEST


def test_plan_answers_truth_table() -> None:
    def plan(live_available: bool = True, **kw: object) -> tuple[AnswerHandling, object]:
        command = StartSessionCommand(
            student_name=str(kw.pop("name", "홍길동")),
            source=SampleSource(sample_id="chem-lab"),
            **kw,  # type: ignore[arg-type]
        )
        return plan_answers(command, live_available=live_available)

    demo = SessionMode.DEMO
    assert plan(mode=SessionMode.LIVE) == (AnswerHandling.LIVE, None)
    assert plan(mode=demo, live_answers=True) == (AnswerHandling.LIVE, None)
    assert plan(mode=demo, live_answers=True, scenario=DemoScenario.HONEST) == (
        AnswerHandling.LIVE,
        None,
    )
    assert plan(mode=demo) == (AnswerHandling.SCRIPTED, DemoScenario.HONEST)
    assert plan(mode=demo, live_answers=True, live_available=False) == (
        AnswerHandling.SCRIPTED,
        DemoScenario.HONEST,
    )
    assert plan(mode=demo, live_answers=True, scenario=DemoScenario.RELAYED) == (
        AnswerHandling.SCRIPTED,
        DemoScenario.RELAYED,
    )
    assert plan(mode=demo, live_answers=True, demo_profiles=(DemoProfile.WEAK,) * 3) == (
        AnswerHandling.SCRIPTED,
        DemoScenario.HONEST,
    )


# ── 시드가 만든 반 학생은 그대로 ────────────────────────────────────────────

# 시드 결과의 판정·확인 신호 분포(대본이 바뀌지 않는 한 그대로여야 한다).
SEEDED_VERDICTS = {
    "word-count": (0, 7, 2),
    "nursing-care": (28, 20, 18),
    "chem-lab": (10, 8, 3),
    "biz-case": (8, 4, 3),
    "calc-handwriting": (7, 6, 5),
    # 같은 수업의 지난 과제(AI 제안 — 교수 판정은 따로 모두 들어 있다): 이해함이 1차 < 2차 < 3차
    "폐렴 환자 사례 1차 — 사정과 간호진단": (20, 25, 21),
    "폐렴 환자 사례 2차 — 간호계획": (25, 25, 16),
}
SEEDED_NEEDS_CHECK = {
    "word-count": 1,
    "nursing-care": 3,
    "chem-lab": 1,
    "biz-case": 0,
    "calc-handwriting": 1,
    "폐렴 환자 사례 1차 — 사정과 간호진단": 1,  # 최도윤(1차에도 낭독 대본)
    "폐렴 환자 사례 2차 — 간호계획": 0,
}
# 지난 과제가 더한 것: 1차의 낭독 응시 하나(측면 카메라 없음 — second·gaze 신호는 그대로)와 탭 3개
SEEDED_SIGNALS = {
    "fluent_after_silence": 7,
    "followup_drop": 9,
    "gaze_off_while_speaking": 6,
    "left_app": 8,
    "question_echo": 7,
    "second_device": 6,
    "slow_onset": 7,
    "stall_after_interjection": 7,
    "tap_miss": 19,
    "written_style": 14,
}


def seed_digest(result: SeedResult) -> tuple[dict[str, tuple[int, int, int]], dict[str, int]]:
    # 지난 과제(같은 수업의 1·2차)는 제목으로 따로 센다 — 지금 과제의 분포가 그대로인지 보이게
    past = {r.title for r in NURSING_PAST}
    samples = {a.id: a.title if a.title in past else a.sample_id or "" for a in result.assignments}
    verdicts: dict[str, tuple[int, int, int]] = {}
    needs_check: Counter[str] = Counter({name: 0 for name in samples.values()})
    for session in result.sessions:
        if session.report is None:
            continue
        sample = samples[session.assignment_id or ""]
        overall = session.report.overall
        u, p, n = verdicts.get(sample, (0, 0, 0))
        verdicts[sample] = (
            u + overall.understood,
            p + overall.partial,
            n + overall.not_explained,
        )
        needs_check[sample] += int(session.report.integrity.needs_check)
    return verdicts, dict(needs_check)


@pytest.mark.parametrize("live_available", [False, True])
async def test_seeded_class_is_replayed_from_the_script_either_way(live_available: bool) -> None:
    b = bench(live_available=live_available)
    result = await b.seeded()
    assert len(result.sessions) == 53 + 22 * len(NURSING_PAST)  # 지난 과제에는 응시를 끝낸 22명
    assert all(s.answer_handling is AnswerHandling.SCRIPTED for s in result.sessions)
    assert all(s.mode is SessionMode.DEMO for s in result.sessions)
    # 실제 AI가 붙어 있어도 시드는 그것을 한 번도 부르지 않는다
    assert b.spies.generated == 0
    assert not (b.spies.heard or b.spies.follow_ups or b.spies.evaluations)
    verdicts, needs_check = seed_digest(result)
    assert verdicts == SEEDED_VERDICTS
    assert needs_check == SEEDED_NEEDS_CHECK
    signals = Counter(
        signal.code.value
        for session in result.sessions
        if session.report is not None
        for signal in session.report.integrity.all_signals
    )
    assert dict(signals) == SEEDED_SIGNALS


# ── 도메인·조립 ────────────────────────────────────────────────────────────


def test_sessions_saved_before_the_field_existed_follow_their_mode() -> None:
    live = make_session(mode=SessionMode.LIVE)
    demo = make_session(mode=SessionMode.DEMO)
    assert (live.answers, demo.answers) == (AnswerHandling.LIVE, AnswerHandling.SCRIPTED)
    live.answers = demo.answers = None  # 옛 파일에서 읽은 세션
    assert live.answer_handling is AnswerHandling.LIVE
    assert demo.answer_handling is AnswerHandling.SCRIPTED


def test_a_live_handled_session_cannot_carry_a_simulated_student() -> None:
    session = make_session(mode=SessionMode.DEMO)
    questions = [i.question for i in session.questions]
    common = {
        "session_id": "s2",
        "student_name": "홍길동",
        "submission": session.submission,
        "questions": questions,
        "rules": AnswerRules(),
        "created_at": datetime(2026, 11, 24, tzinfo=UTC),
    }
    with pytest.raises(InvalidSessionError):
        Session.start(
            **common,  # type: ignore[arg-type]
            mode=SessionMode.DEMO,
            answers=AnswerHandling.LIVE,
            scenario=DemoScenario.RELAYED,
        )
    with pytest.raises(InvalidSessionError):
        Session.start(**common, mode=SessionMode.LIVE, answers=AnswerHandling.SCRIPTED)  # type: ignore[arg-type]
    real = Session.start(**common, mode=SessionMode.DEMO, answers=AnswerHandling.LIVE)  # type: ignore[arg-type]
    assert real.answer_handling is AnswerHandling.LIVE and real.scenario is None


def test_live_answers_are_available_when_any_answer_adapter_is_real() -> None:
    def status(follow_up: str, transcriber: str) -> AiStatus:
        return AiStatus(
            question_generator=follow_up,  # type: ignore[arg-type]
            follow_up=follow_up,  # type: ignore[arg-type]
            evaluator=follow_up,  # type: ignore[arg-type]
            transcriber=transcriber,  # type: ignore[arg-type]
            style_detector="rules",
        )

    assert live_answers_available(status("live", "live"))
    assert live_answers_available(status("live", "fake"))
    assert live_answers_available(status("fake", "live"))
    assert not live_answers_available(status("fake", "fake"))


async def test_container_offers_live_answers_only_with_real_adapters() -> None:
    base = {"_env_file": None, "store": "memory", "usage_ledger_path": "", "tts_enabled": False}
    fake = build_container(Settings(ai_mode=AiMode.FAKE, **base))  # type: ignore[arg-type]
    keyless = build_container(
        Settings(ai_mode=AiMode.LIVE, anthropic_api_key=None, openai_api_key=None, **base)  # type: ignore[arg-type]
    )
    keyed = build_container(
        Settings(ai_mode=AiMode.LIVE, anthropic_api_key="k", openai_api_key="k", **base)  # type: ignore[arg-type]
    )
    try:
        assert not fake.ai.live_answers_available
        assert not keyless.ai.live_answers_available
        assert keyed.ai.live_answers_available
        live = keyed.ai.for_answers(AnswerHandling.LIVE)
        assert live is keyed.ai.for_mode(SessionMode.LIVE)
        assert keyed.ai.for_answers(AnswerHandling.SCRIPTED) is keyed.ai.for_mode(SessionMode.DEMO)
        assert not live.typed_answers_allowed
        assert keyed.ai.for_answers(AnswerHandling.SCRIPTED).typed_answers_allowed
    finally:
        for container in (fake, keyless, keyed):
            await container.aclose()
