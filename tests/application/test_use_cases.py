"""유스케이스를 fake 어댑터와 메모리 저장소로 조합해 검증한다."""

from __future__ import annotations

from dataclasses import dataclass, replace

import pytest

from app.application.errors import (
    AudioNotFoundError,
    ConcurrentUpdateError,
    InvalidAnswerInputError,
    SessionNotFoundError,
    TypedAnswerNotAllowedError,
)
from app.application.ports import AudioClip
from app.application.sources import SampleSource, SourceLoaderRegistry
from app.application.use_cases.answer_capture import AnswerInput
from app.application.use_cases.assignments import (
    ApproveReview,
    CreateAssignment,
    SubmitToAssignment,
)
from app.application.use_cases.complete_session import CompleteSession
from app.application.use_cases.frames import IngestFrame
from app.application.use_cases.get_answer_audio import GetAnswerAudio, GetAnswerAudioQuery
from app.application.use_cases.observations import RecordObservations
from app.application.use_cases.pairing import CreatePairing, RedeemPairing
from app.application.use_cases.queries import GetReport, ListSessions
from app.application.use_cases.question_editing import EditQuestionPrompt
from app.application.use_cases.record_face_check import RecordFaceCheck
from app.application.use_cases.record_judgment import RecordJudgment, RecordJudgmentCommand
from app.application.use_cases.record_tap import RecordTap, RecordTapCommand
from app.application.use_cases.seed_demo import (
    CODE,
    CODE_TEMPLATE,
    DEFAULT_CLASSES,
    SeedDemoSessions,
    SeedDependencies,
)
from app.application.use_cases.start_session import StartSession, StartSessionCommand
from app.application.use_cases.submit_turn_answer import (
    SubmitTurnAnswer,
    SubmitTurnAnswerCommand,
    TurnAnswerResult,
    fallback_follow_up,
)
from app.domain.answer import AnswerChannel, AnswerRules, TurnKind
from app.domain.assessment import Verdict
from app.domain.errors import ReportNotReadyError, SessionNotReadyError
from app.domain.question_quality import trivia_reasons
from app.domain.session import DemoScenario, Session, SessionMode, SessionStatus
from app.infrastructure.exam_stores import (
    InMemoryFrameStore,
    InMemoryObservationLog,
    InMemoryPairingStore,
    InMemoryPresenceTracker,
)
from app.infrastructure.fake_feed import FakeExamFeedSimulator
from app.infrastructure.persistence import (
    InMemoryAssignmentRepository,
    InMemoryAudioStore,
    InMemoryProfileStore,
    InMemorySessionRepository,
)
from app.infrastructure.sources.samples import SampleLibrary
from app.infrastructure.system import SecureTokenGenerator
from tests.conftest import (
    FixedClock,
    SequentialIds,
    StaticToolkitProvider,
    fake_toolkit,
    make_session,
)

AUDIO = AudioClip(content=b"\x1aE\xdf\xa3webm", filename="a.webm", content_type="audio/webm")


@dataclass
class App:
    repo: InMemorySessionRepository
    audio: InMemoryAudioStore
    start: StartSession
    submit: SubmitTurnAnswer
    tap: RecordTap
    complete: CompleteSession
    seed: SeedDemoSessions
    frames: InMemoryFrameStore
    deps: SeedDependencies

    async def begin(self, mode: SessionMode = SessionMode.LIVE, name: str = "홍길동") -> Session:
        return await self.start.execute(
            StartSessionCommand(
                student_name=name, source=SampleSource(sample_id="word-count"), mode=mode
            )
        )

    async def say(
        self, session: Session, qid: str, turn_id: str, *, text: str | None = None
    ) -> TurnAnswerResult:
        answer = (
            AnswerInput(duration_sec=20, typed_transcript=text)
            if text is not None
            else AnswerInput(duration_sec=20, audio=AUDIO)
        )
        return await self.submit.execute(
            SubmitTurnAnswerCommand(
                session_id=session.id, question_id=qid, turn_id=turn_id, answer=answer
            )
        )

    async def finish_all(self, session: Session, *, typed: bool = False) -> None:
        for item in self.repo.get(session.id).questions:
            turn_id: str | None = item.main_turn.id
            while turn_id is not None:
                text = "해시로 바로 찾아요. 리스트는 하나씩 봐야 해요." if typed else None
                result = await self.say(session, item.question.id, turn_id, text=text)
                turn_id = result.next_turn.id if result.next_turn else None


@pytest.fixture
def app(clock: FixedClock, ids: SequentialIds) -> App:
    repo = InMemorySessionRepository()
    audio = InMemoryAudioStore()
    ai = StaticToolkitProvider(
        live=fake_toolkit(typed=False), demo=fake_toolkit(typed=True, simulator=True)
    )
    library = SampleLibrary()
    registry = SourceLoaderRegistry().register("sample", library)
    start = StartSession(
        loader=registry, ai=ai, repository=repo, ids=ids, clock=clock, rules=AnswerRules()
    )
    submit = SubmitTurnAnswer(repository=repo, ai=ai, audio_store=audio, clock=clock)
    tap = RecordTap(repository=repo)
    observations = InMemoryObservationLog()
    frames = InMemoryFrameStore()
    presence = InMemoryPresenceTracker()
    pairing = InMemoryPairingStore()
    complete = CompleteSession(repository=repo, ai=ai, observations=observations, clock=clock)
    assignments = InMemoryAssignmentRepository()
    deps = SeedDependencies(
        submit_to_assignment=SubmitToAssignment(assignments=assignments, start=start),
        create_assignment=CreateAssignment(assignments=assignments, ids=ids, clock=clock),
        approve_review=ApproveReview(assignments=assignments, sessions=repo),
        edit_question=EditQuestionPrompt(sessions=repo, clock=clock),
        submit=submit,
        tap=tap,
        complete=complete,
        create_pairing=CreatePairing(
            repository=repo, pairing=pairing, tokens=SecureTokenGenerator(), clock=clock
        ),
        redeem_pairing=RedeemPairing(
            pairing=pairing, presence=presence, ids=ids, tokens=SecureTokenGenerator(), clock=clock
        ),
        ingest_frame=IngestFrame(
            repository=repo,
            frames=frames,
            presence=presence,
            pairing=pairing,
            ids=ids,
            clock=clock,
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
    return App(repo, audio, start, submit, tap, complete, seed, frames, deps)


async def test_start_session_creates_three_anchored_questions(app: App) -> None:
    session = await app.begin()
    stored = app.repo.get(session.id)
    assert len(stored.questions) == 3
    assert stored.scenario is None
    assert all(q.main_turn.time_limit_sec == 90 for q in stored.questions)


async def test_demo_mode_picks_relayed_scenario_from_name_marker(app: App) -> None:
    session = await app.begin(SessionMode.DEMO, name="이서연 (시연-낭독)")
    assert session.scenario is DemoScenario.RELAYED
    honest = await app.begin(SessionMode.DEMO)
    assert honest.scenario is DemoScenario.HONEST


async def test_main_answer_always_yields_a_follow_up_built_from_the_answer(app: App) -> None:
    session = await app.begin()
    item = session.questions[0]
    result = await app.say(session, item.question.id, item.main_turn.id)
    assert result.next_turn is not None
    assert result.next_turn.kind is TurnKind.FOLLOW_UP
    assert result.next_turn.time_limit_sec == 60
    assert not result.question_done
    assert result.attempt.channel is AnswerChannel.VOICE
    stored = app.repo.get(session.id).progress(item.question.id)
    assert stored.main_turn.latest is not None
    assert stored.main_turn.latest.audio_id is not None


async def test_typed_answers_are_blocked_in_live_mode(app: App) -> None:
    session = await app.begin()
    item = session.questions[0]
    with pytest.raises(TypedAnswerNotAllowedError):
        await app.say(session, item.question.id, item.main_turn.id, text="붙여넣은 답")
    with pytest.raises(InvalidAnswerInputError):
        await app.submit.execute(
            SubmitTurnAnswerCommand(
                session_id=session.id,
                question_id=item.question.id,
                turn_id=item.main_turn.id,
                answer=AnswerInput(duration_sec=10),
            )
        )


async def test_full_flow_report_and_professor_judgment(app: App, ids: SequentialIds) -> None:
    session = await app.begin()
    with pytest.raises(SessionNotReadyError):
        await app.complete.execute(session.id)
    with pytest.raises(ReportNotReadyError):
        GetReport(repository=app.repo).execute(session.id)

    await app.finish_all(session)
    first = app.repo.get(session.id).questions[0]
    app.tap.execute(
        RecordTapCommand(
            session_id=session.id,
            question_id=first.question.id,
            selected=tuple(first.question.tap_task.correct),
            elapsed_ms=2_000,
        )
    )
    completed = await app.complete.execute(session.id)
    assert completed.status is SessionStatus.COMPLETED
    report = completed.require_report()
    assert len(report.evaluations) == 3
    overall = report.overall
    assert overall.understood + overall.partial + overall.not_explained == 3
    again = await app.complete.execute(session.id)
    assert again.require_report().created_at == report.created_at  # 멱등

    judged = RecordJudgment(repository=app.repo).execute(
        RecordJudgmentCommand(session.id, first.question.id, Verdict.NOT_EXPLAINED)
    )
    assert judged.professor_verdict is Verdict.NOT_EXPLAINED
    stored = app.repo.get(session.id)
    assert stored.reviewed_count == 1
    ai_assessment = stored.require_report().assessment_for(first.question.id)
    original = report.assessment_for(first.question.id)
    assert ai_assessment is not None and original is not None
    assert ai_assessment.verdict is original.verdict  # 교수 판정은 AI 판정을 덮어쓰지 않는다

    listed = ListSessions(repository=app.repo).execute()
    assert listed[0].id == session.id


async def test_audio_is_kept_for_playback(app: App) -> None:
    session = await app.begin()
    item = session.questions[0]
    await app.say(session, item.question.id, item.main_turn.id)
    audio = GetAnswerAudio(repository=app.repo, audio_store=app.audio)
    clip = audio.execute(GetAnswerAudioQuery(session.id, item.question.id, item.main_turn.id))
    assert clip.content == AUDIO.content
    assert clip.content_type == "audio/webm"
    with pytest.raises(AudioNotFoundError):
        audio.execute(GetAnswerAudioQuery(session.id, item.question.id, item.main_turn.id, 2))


async def test_relayed_demo_session_is_flagged_and_honest_is_not(app: App) -> None:
    result = await app.seed.execute((CODE,))
    assert len(result.assignments) == 1
    honest, relayed, *_ = result.sessions
    assert {s.assignment_id for s in result.sessions} == {result.assignments[0].id}
    assert not honest.require_report().integrity.needs_check
    integrity = relayed.require_report().integrity
    assert integrity.needs_check
    codes = {s.code.value for s in integrity.all_signals}
    assert {"slow_onset", "written_style", "followup_drop"} <= codes


async def test_repository_detects_concurrent_updates(app: App) -> None:
    session = await app.begin()
    a = app.repo.get(session.id)
    b = app.repo.get(session.id)
    app.repo.save(a)
    with pytest.raises(ConcurrentUpdateError):
        app.repo.save(b)
    with pytest.raises(SessionNotFoundError):
        app.repo.get("missing")


def test_seeded_criteria_ask_about_decisions_that_matter_not_trivia() -> None:
    for demo_class in DEFAULT_CLASSES:
        if demo_class.template is None:
            continue
        for criterion in demo_class.template.criteria:
            texts = (
                criterion.title,
                criterion.blueprint.ask,
                *(t for _, t in criterion.levels.items()),
            )
            assert not any(trivia_reasons(text) for text in texts), criterion.title
    assert not any("딕셔너리" in goal or "자료구조" in goal for goal in CODE_TEMPLATE.goals)
    assert CODE_TEMPLATE.goals == tuple(c.title for c in CODE_TEMPLATE.criteria)


def test_last_resort_follow_up_never_names_a_position() -> None:
    session = make_session("nursing-care")
    question = replace(session.questions[0].question, follow_up_hint=None)
    assert "쪽" not in fallback_follow_up(question) and "표시한 부분" in fallback_follow_up(
        question
    )
