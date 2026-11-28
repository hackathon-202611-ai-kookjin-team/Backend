"""구술 확인 세션과 그 상태 머신.

세션 상태
    in_progress ──complete()──▶ completed

질문 상태 (질문마다 독립)
    pending ──본 답변──▶ in_progress       (꼬리질문 1 은 항상 생긴다)
    in_progress ──꼬리 답변──▶ in_progress (꼬리 답이 모호·불일치 → 꼬리질문 2)
    in_progress ──꼬리 답변──▶ done        (더 물을 것 없음, 또는 꼬리질문 2개 소진)
    done ──마지막 턴 재녹음──▶ in_progress | done

턴 규칙
- 각 질문 = 본 턴(90초) + 꼬리 턴 1~2개(각 60초). 꼬리질문은 학생이 방금 한 말로 만든다.
- 답할 수 있는 턴은 '아직 답하지 않은 마지막 턴' 하나뿐이다.
- 재녹음은 질문당 1번, 가장 최근에 답한 턴에 대해서만 가능하다. 두 시도 모두 남는다.
  재녹음하면 그 답을 근거로 만든 (아직 답하지 않은) 다음 턴은 버리고 새로 만든다.
- 첫 답변은 질문 순서대로만 가능하고, 다음 질문을 시작하면 앞 질문은 재녹음할 수 없다.

완료·판정
- 세션 완료는 모든 질문이 done일 때만 가능하고, 완료된 세션의 답변은 바꿀 수 없다.
- 교수 판정·대면 확인 기록은 완료된 세션에만 남길 수 있으며 AI 판정과 따로 저장된다.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from app.domain.answer import (
    AnswerChannel,
    AnswerRules,
    Attempt,
    ClientTelemetry,
    Turn,
    TurnKind,
)
from app.domain.assessment import Report, Verdict
from app.domain.demo_script import DemoProfile
from app.domain.errors import (
    AttemptLimitExceededError,
    AwaitingReviewError,
    InvalidJudgmentError,
    InvalidSessionError,
    InvalidTransitionError,
    QuestionLockedError,
    QuestionNotFoundError,
    QuestionOutOfOrderError,
    ReportNotReadyError,
    SessionCompletedError,
    SessionNotReadyError,
    TapAlreadyRecordedError,
    TurnNotAnswerableError,
    TurnNotFoundError,
)
from app.domain.exam import ExamMode
from app.domain.integrity import FaceCheck, FaceCheckStatus
from app.domain.question import Question, QuestionEdit, QuestionEditKind
from app.domain.submission import Submission
from app.domain.tap import TapResult

QUESTIONS_PER_SESSION = 3  # 과제 없이 연 세션의 질문 수. 과제 세션은 루브릭 기준 수(1~4)
MIN_QUESTIONS_PER_SESSION = 1
MAX_QUESTIONS_PER_SESSION = 4
JUDGMENT_ADJUSTS = (-1, 0, 1)  # 교수 판정의 세부 조정: 조금 덜 · 그대로 · 조금 더
JUDGMENT_COMMENT_MAX_CHARS = 300


class SessionStatus(StrEnum):
    AWAITING_REVIEW = "awaiting_review"  # 검수 후 응시 과제: 교수 승인 전
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"


class SessionMode(StrEnum):
    """질문을 어디서 가져오나. live: 설정된 AI가 제출물을 읽고 만든다. demo: 시연 대본의 검수된
    질문(시연 과제) 또는 규칙 기반 — 네트워크 없이 바로 나온다.

    답을 어떻게 다루는지는 따로 정한다(`AnswerHandling`)."""

    LIVE = "live"
    DEMO = "demo"


class AnswerHandling(StrEnum):
    """학생의 답을 어떻게 다루나(받아쓰기·꼬리질문·평가). 질문의 출처(`SessionMode`)와 다른 축이다.

    live: 서버에 붙은 AI로 실제 녹음을 받아쓰고, 그 말로 이어 묻고, 평가한다.
    scripted: 시연 대본 — 녹음을 받아쓰지 않고 준비된 답·이어 묻기·판정을 쓴다(시드가 만든 반 학생,
    일부러 고른 낭독 시연, 서버에 실제 AI가 없을 때).
    """

    LIVE = "live"
    SCRIPTED = "scripted"


class DemoScenario(StrEnum):
    """체험 모드 시연용 시나리오. relayed는 '다른 화면의 답을 읽는' 모습을 흉내 낸다."""

    HONEST = "honest"
    RELAYED = "relayed"


class QuestionStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    DONE = "done"


class FollowUpNeed(StrEnum):
    """방금 답한 턴 뒤에 꼬리질문이 필요한가."""

    REQUIRED = "required"  # 본 답변 뒤: 반드시 1개
    OPTIONAL = "optional"  # 첫 꼬리 답변 뒤: 모호·불일치이거나 질문의 핵심이 아직 안 나왔을 때만
    NONE = "none"  # 꼬리질문 상한 도달


def default_answer_handling(mode: SessionMode) -> AnswerHandling:
    """따로 정하지 않았을 때: 실제 모드는 실제로, 체험 모드는 대본으로."""
    return AnswerHandling.LIVE if mode is SessionMode.LIVE else AnswerHandling.SCRIPTED


SESSION_TRANSITIONS: dict[SessionStatus, frozenset[SessionStatus]] = {
    SessionStatus.AWAITING_REVIEW: frozenset({SessionStatus.IN_PROGRESS}),
    SessionStatus.IN_PROGRESS: frozenset({SessionStatus.COMPLETED}),
    SessionStatus.COMPLETED: frozenset(),
}

QUESTION_TRANSITIONS: dict[QuestionStatus, frozenset[QuestionStatus]] = {
    QuestionStatus.PENDING: frozenset({QuestionStatus.IN_PROGRESS}),
    QuestionStatus.IN_PROGRESS: frozenset({QuestionStatus.IN_PROGRESS, QuestionStatus.DONE}),
    QuestionStatus.DONE: frozenset({QuestionStatus.IN_PROGRESS, QuestionStatus.DONE}),
}


@dataclass(frozen=True, slots=True)
class TurnSlot:
    """답할 수 있는 턴과, 그 답이 재녹음인지 여부."""

    turn: Turn
    is_rerecord: bool
    follow_up_need: FollowUpNeed


@dataclass(slots=True)
class QuestionProgress:
    """질문 하나의 진행 상황(턴 목록 + 탭 과제 결과 + 교수 판정)."""

    question: Question
    turns: list[Turn]
    status: QuestionStatus = QuestionStatus.PENDING
    tap_result: TapResult | None = None
    professor_verdict: Verdict | None = None
    turn_seq: int = 1
    demo_profile: DemoProfile | None = None  # 시연 대본에서 쓸 학생 유형(시드가 질문마다 정함)
    # 같은 수준 안에서의 세부 조정(-1 조금 덜 · 0 그대로 · +1 조금 더). 판정이 없으면 0
    professor_adjust: int = 0
    professor_comment: str = ""  # 학생에게 보낼 교수의 한마디(한 줄)

    @classmethod
    def open(cls, question: Question, rules: AnswerRules, now: datetime) -> QuestionProgress:
        main = Turn(
            id=f"{question.id}-t1",
            kind=TurnKind.MAIN,
            prompt=question.prompt,
            time_limit_sec=rules.time_limit(TurnKind.MAIN),
            created_at=now,
        )
        return cls(question=question, turns=[main])

    # ── 조회 ─────────────────────────────────────────────────────────────
    @property
    def main_turn(self) -> Turn:
        return self.turns[0]

    @property
    def follow_up_turns(self) -> list[Turn]:
        return self.turns[1:]

    @property
    def is_done(self) -> bool:
        return self.status is QuestionStatus.DONE

    @property
    def has_started(self) -> bool:
        return self.main_turn.is_answered

    @property
    def pending_turn(self) -> Turn | None:
        last = self.turns[-1]
        return None if last.is_answered else last

    @property
    def rerecords_used(self) -> int:
        return sum(max(0, len(turn.attempts) - 1) for turn in self.turns)

    def rerecords_left(self, rules: AnswerRules) -> int:
        return max(0, rules.max_rerecords_per_question - self.rerecords_used)

    def turn(self, turn_id: str) -> Turn:
        for turn in self.turns:
            if turn.id == turn_id:
                return turn
        raise TurnNotFoundError(f"턴 {turn_id}을(를) 찾을 수 없습니다")

    def _latest_answered_index(self) -> int | None:
        answered = [i for i, turn in enumerate(self.turns) if turn.is_answered]
        return answered[-1] if answered else None

    @staticmethod
    def _follow_up_need_after(index: int, rules: AnswerRules) -> FollowUpNeed:
        """index번째 턴(0 = 본 턴) 뒤에 꼬리질문이 필요한가."""
        if index < rules.min_follow_ups:
            return FollowUpNeed.REQUIRED
        if index < rules.max_follow_ups:
            return FollowUpNeed.OPTIONAL
        return FollowUpNeed.NONE

    # ── 규칙 ─────────────────────────────────────────────────────────────
    def slot_for(self, turn_id: str, rules: AnswerRules) -> TurnSlot:
        turn = self.turn(turn_id)
        index = self.turns.index(turn)
        need = self._follow_up_need_after(index, rules)
        if not turn.is_answered:
            return TurnSlot(turn=turn, is_rerecord=False, follow_up_need=need)
        if index != self._latest_answered_index():
            raise TurnNotAnswerableError("이미 다음 턴으로 넘어가 다시 녹음할 수 없습니다")
        if self.rerecords_left(rules) <= 0:
            raise AttemptLimitExceededError(
                f"재녹음은 질문당 {rules.max_rerecords_per_question}번만 할 수 있습니다"
            )
        return TurnSlot(turn=turn, is_rerecord=True, follow_up_need=need)

    def record(
        self,
        slot: TurnSlot,
        attempt: Attempt,
        next_follow_up_prompt: str | None,
        rules: AnswerRules,
        now: datetime,
        *,
        reason: str | None = None,
    ) -> Turn | None:
        """답을 기록하고, 필요하면 다음 꼬리 턴을 붙인다. 새로 생긴 턴을 돌려준다."""
        need = slot.follow_up_need
        if need is FollowUpNeed.REQUIRED and next_follow_up_prompt is None:
            raise InvalidTransitionError("본 답변 뒤에는 꼬리질문이 최소 1개 필요합니다")
        if need is FollowUpNeed.NONE and next_follow_up_prompt is not None:
            raise InvalidTransitionError(f"꼬리질문은 최대 {rules.max_follow_ups}개입니다")

        index = self.turns.index(slot.turn)
        if slot.is_rerecord:
            # 재녹음한 답을 근거로 다음 턴을 다시 만든다(뒤의 턴은 아직 답하지 않은 상태).
            del self.turns[index + 1 :]
        slot.turn.attempts.append(attempt)

        new_turn: Turn | None = None
        if next_follow_up_prompt is not None:
            self.turn_seq += 1
            new_turn = Turn(
                id=f"{self.question.id}-t{self.turn_seq}",
                kind=TurnKind.FOLLOW_UP,
                prompt=next_follow_up_prompt,
                time_limit_sec=rules.time_limit(TurnKind.FOLLOW_UP),
                created_at=now,
                reason=(reason or "").strip() or None,
            )
            self.turns.append(new_turn)
            self._move_to(QuestionStatus.IN_PROGRESS)
        else:
            self._move_to(QuestionStatus.DONE)
        return new_turn

    def _move_to(self, target: QuestionStatus) -> None:
        if target not in QUESTION_TRANSITIONS[self.status]:
            raise InvalidTransitionError(f"질문 상태 {self.status} → {target} 전이 불가")
        self.status = target


@dataclass(slots=True)
class Session:
    """학생 한 명이 제출물 하나에 대해 받는 구술 확인 세션(집합 루트)."""

    id: str
    student_name: str
    submission: Submission
    questions: list[QuestionProgress]
    rules: AnswerRules
    mode: SessionMode
    created_at: datetime
    exam_mode: ExamMode = ExamMode.VOICE_ONLY
    scenario: DemoScenario | None = None
    status: SessionStatus = SessionStatus.IN_PROGRESS
    report: Report | None = None
    completed_at: datetime | None = None
    face_check: FaceCheck | None = None
    assignment_id: str | None = None
    preview: bool = False  # 교수의 미리 보기 세션(목록·지도·통계에서 빠진다)
    version: int = 0
    # 이 응시를 만든 사람(학생)에게 한 번 내려 준 토큰. 학생 API가 이 값을 확인한다(설정으로 켠다).
    access_token: str | None = None
    # 답을 다루는 방식. None은 이 칸이 생기기 전에 저장된 세션 — 모드를 따른다(`answer_handling`).
    answers: AnswerHandling | None = None

    @classmethod
    def start(
        cls,
        *,
        session_id: str,
        student_name: str,
        submission: Submission,
        questions: list[Question],
        rules: AnswerRules,
        mode: SessionMode,
        created_at: datetime,
        exam_mode: ExamMode = ExamMode.VOICE_ONLY,
        scenario: DemoScenario | None = None,
        assignment_id: str | None = None,
        demo_profiles: tuple[DemoProfile, ...] = (),
        awaiting_review: bool = False,
        preview: bool = False,
        access_token: str | None = None,
        answers: AnswerHandling | None = None,
    ) -> Session:
        """`answers`를 비우면 모드를 따른다(live → live, demo → scripted)."""
        handling = answers or default_answer_handling(mode)
        name = student_name.strip()
        if not name:
            raise InvalidSessionError("학생 이름이 비어 있습니다")
        if not MIN_QUESTIONS_PER_SESSION <= len(questions) <= MAX_QUESTIONS_PER_SESSION:
            raise InvalidSessionError(
                f"질문은 {MIN_QUESTIONS_PER_SESSION}~{MAX_QUESTIONS_PER_SESSION}개여야 합니다"
            )
        ordered = sorted(questions, key=lambda q: q.order)
        if [q.order for q in ordered] != list(range(1, len(ordered) + 1)):
            raise InvalidSessionError("질문 순서는 1부터 연속이어야 합니다")
        if scenario is not None and mode is not SessionMode.DEMO:
            raise InvalidSessionError("시연 시나리오는 체험(demo) 모드에서만 쓸 수 있습니다")
        if demo_profiles and (mode is not SessionMode.DEMO or len(demo_profiles) != len(ordered)):
            raise InvalidSessionError("시연 프로필은 체험 모드에서 질문마다 하나씩 정합니다")
        if handling is AnswerHandling.SCRIPTED and mode is not SessionMode.DEMO:
            raise InvalidSessionError("대본으로 답을 다루는 것은 체험(demo) 모드에서만 됩니다")
        if handling is AnswerHandling.LIVE and (scenario is not None or demo_profiles):
            # 실제로 받아쓰는 응시에 흉내 낸 학생(시나리오·프로필)을 섞지 않는다
            raise InvalidSessionError(
                "시연 시나리오·프로필은 대본으로 답을 다루는 세션에서만 씁니다"
            )
        progresses = [QuestionProgress.open(q, rules, created_at) for q in ordered]
        for item, profile in zip(progresses, demo_profiles, strict=False):
            item.demo_profile = profile
        return cls(
            id=session_id,
            student_name=name,
            submission=submission,
            questions=progresses,
            rules=rules,
            mode=mode,
            created_at=created_at,
            exam_mode=exam_mode,
            scenario=scenario,
            assignment_id=assignment_id,
            preview=preview,
            status=SessionStatus.AWAITING_REVIEW if awaiting_review else SessionStatus.IN_PROGRESS,
            access_token=access_token,
            answers=handling,
        )

    # ── 조회 ─────────────────────────────────────────────────────────────
    def progress(self, question_id: str) -> QuestionProgress:
        for item in self.questions:
            if item.question.id == question_id:
                return item
        raise QuestionNotFoundError(f"질문 {question_id}을(를) 찾을 수 없습니다")

    @property
    def current_question(self) -> QuestionProgress | None:
        """아직 끝나지 않은 첫 질문. 모두 끝났으면 None."""
        return next((item for item in self.questions if not item.is_done), None)

    @property
    def done_count(self) -> int:
        return sum(1 for item in self.questions if item.is_done)

    @property
    def is_ready_to_complete(self) -> bool:
        return self.status is SessionStatus.IN_PROGRESS and all(
            item.is_done for item in self.questions
        )

    @property
    def reviewed_count(self) -> int:
        """교수가 판정을 남긴 질문 수."""
        return sum(1 for item in self.questions if item.professor_verdict is not None)

    @property
    def answer_handling(self) -> AnswerHandling:
        return self.answers or default_answer_handling(self.mode)

    def profile_for(self, question_id: str) -> DemoProfile | None:
        """시연 대본의 학생 유형: 시드가 정한 값, 없으면 시나리오(honest → strong, relayed → relayed)."""
        item = self.progress(question_id)
        if item.demo_profile is not None:
            return item.demo_profile
        if self.scenario is DemoScenario.RELAYED:
            return DemoProfile.RELAYED
        if self.scenario is DemoScenario.HONEST:
            return DemoProfile.STRONG
        return None

    @property
    def is_awaiting_review(self) -> bool:
        return self.status is SessionStatus.AWAITING_REVIEW

    @property
    def questions_locked(self) -> bool:
        """응시가 시작됐나(첫 답·탭이 있거나 완료). 그 뒤로는 질문을 바꿀 수 없다."""
        return self.status is SessionStatus.COMPLETED or any(
            item.has_started or item.tap_result is not None for item in self.questions
        )

    @property
    def questions_editable(self) -> bool:
        """학생에게 공개되기 전이거나 미리 보기에서 아직 응시하지 않았는가.

        바로 응시(auto) 세션은 만들어지는 순간 학생에게 공개된다 — 첫 답 전이라도 고칠 수 없다
        (출제는 교수가 한다. 손보려면 검수 후 응시로 받는다).
        """
        if self.preview:
            return not self.questions_locked
        return self.status is SessionStatus.AWAITING_REVIEW

    def ensure_questions_editable(self) -> None:
        if not self.questions_editable:
            raise QuestionLockedError("학생에게 공개된 질문은 바꿀 수 없습니다")

    def require_report(self) -> Report:
        if self.report is None:
            raise ReportNotReadyError("세션이 아직 완료되지 않았습니다")
        return self.report

    # ── 답변 ─────────────────────────────────────────────────────────────
    def slot_for(self, question_id: str, turn_id: str, duration_sec: float) -> TurnSlot:
        """비싼 음성 인식을 하기 전에 규칙 위반을 먼저 걸러 낸다."""
        self._ensure_in_progress()
        item = self.progress(question_id)
        self._ensure_order(item)
        slot = item.slot_for(turn_id, self.rules)
        if slot.is_rerecord and self._later_started(item):
            raise TurnNotAnswerableError("다음 질문을 시작한 뒤에는 재녹음할 수 없습니다")
        self.rules.check_duration(slot.turn.kind, duration_sec)
        return slot

    def record_turn_answer(
        self,
        question_id: str,
        turn_id: str,
        *,
        transcript: str,
        duration_sec: float,
        channel: AnswerChannel,
        recorded_at: datetime,
        telemetry: ClientTelemetry | None = None,
        audio_id: str | None = None,
        next_follow_up_prompt: str | None = None,
        next_follow_up_reason: str | None = None,
        from_device_transcript: bool = False,
        client_attempt_id: str | None = None,
    ) -> tuple[Attempt, Turn | None]:
        slot = self.slot_for(question_id, turn_id, duration_sec)
        attempt = Attempt(
            number=len(slot.turn.attempts) + 1,
            transcript=transcript,
            duration_sec=duration_sec,
            channel=channel,
            recorded_at=recorded_at,
            telemetry=telemetry or ClientTelemetry(),
            audio_id=audio_id,
            from_device_transcript=from_device_transcript,
            client_attempt_id=client_attempt_id,
        )
        new_turn = self.progress(question_id).record(
            slot,
            attempt,
            next_follow_up_prompt,
            self.rules,
            recorded_at,
            reason=next_follow_up_reason,
        )
        return attempt, new_turn

    def record_tap(self, question_id: str, selected: tuple[str, ...], elapsed_ms: int) -> TapResult:
        self._ensure_in_progress()
        item = self.progress(question_id)
        self._ensure_order(item)
        if item.tap_result is not None:
            raise TapAlreadyRecordedError("탭 과제는 한 번만 할 수 있습니다")
        item.tap_result = item.question.tap_task.grade(selected, elapsed_ms)
        return item.tap_result

    # ── 검수 ─────────────────────────────────────────────────────────────
    def open_for_answers(self) -> None:
        """교수가 질문을 승인했다 → 응시를 연다."""
        if self.status is not SessionStatus.AWAITING_REVIEW:
            raise InvalidTransitionError("검수 대기 중인 세션만 열 수 있습니다")
        self._move_to(SessionStatus.IN_PROGRESS)

    def replace_question(
        self, question_id: str, question: Question, now: datetime, kind: QuestionEditKind | None
    ) -> None:
        """학생에게 공개되기 전에만 같은 id·순서의 질문으로 바꾼다.

        `kind`가 있으면 고치기 전 문장을 `edits`에 남긴다. `None`은 교수가 고친 것이 아닌
        내부 교체(시연 데이터가 틀에서 벗어난 질문을 흉내 낼 때)라 기록하지 않는다.
        """
        self.ensure_questions_editable()
        item = self.progress(question_id)
        if question.id != question_id or question.order != item.question.order:
            raise InvalidSessionError("바꾸는 질문은 같은 id·순서여야 합니다")
        edits = item.question.edits
        if kind is not None:
            edits = (
                *edits,
                QuestionEdit(kind=kind, original_prompt=item.question.prompt, edited_at=now),
            )
        question = replace(question, edits=edits)
        fresh = QuestionProgress.open(question, self.rules, now)
        fresh.demo_profile = item.demo_profile
        self.questions[self.questions.index(item)] = fresh

    # ── 완료 ─────────────────────────────────────────────────────────────
    def ensure_can_complete(self) -> None:
        self._ensure_in_progress()
        if not self.is_ready_to_complete:
            raise SessionNotReadyError("아직 끝나지 않은 질문이 있습니다")

    def complete(self, report: Report, completed_at: datetime) -> None:
        self.ensure_can_complete()
        self._move_to(SessionStatus.COMPLETED)
        self.report = report
        self.completed_at = completed_at

    def replace_report(self, report: Report) -> None:
        """완료된 세션의 AI 평가를 다시 돌린 결과로 바꾼다. 교수 판정·대면 확인 기록은 그대로다."""
        self.require_report()
        self.report = report

    # ── 교수 기록 ──────────────────────────────────────────────────────────
    def record_judgment(
        self,
        question_id: str,
        verdict: Verdict | None,
        adjust: int | None = None,
        comment: str | None = None,
    ) -> QuestionProgress:
        """교수의 최종 판정을 기록한다. AI 판정은 건드리지 않는다.

        - `verdict`가 None이면 판정·조정·한마디를 모두 지운다.
        - `adjust`가 None이면 판정이 바뀔 때 0으로, 같으면 그대로 둔다(-1·0·1만).
        - `comment`가 None이면 그대로 둔다(앞뒤 공백 정리, 300자 이내).
        """
        self.require_report()
        item = self.progress(question_id)
        if verdict is None:
            item.professor_verdict = None
            item.professor_adjust = 0
            item.professor_comment = ""
            return item
        if adjust is not None and adjust not in JUDGMENT_ADJUSTS:
            raise InvalidJudgmentError("세부 조정은 -1, 0, 1 중 하나예요.")
        cleaned = comment.strip() if comment is not None else None
        if cleaned is not None and len(cleaned) > JUDGMENT_COMMENT_MAX_CHARS:
            raise InvalidJudgmentError(f"한마디는 {JUDGMENT_COMMENT_MAX_CHARS}자 이내로 써 주세요.")
        if adjust is not None:
            item.professor_adjust = adjust
        elif verdict is not item.professor_verdict:
            item.professor_adjust = 0
        if cleaned is not None:
            item.professor_comment = cleaned
        item.professor_verdict = verdict
        return item

    def record_face_check(self, status: FaceCheckStatus, note: str, at: datetime) -> FaceCheck:
        self.require_report()
        self.face_check = FaceCheck(status=status, note=note.strip(), updated_at=at)
        return self.face_check

    # ── 내부 ─────────────────────────────────────────────────────────────
    def _ensure_order(self, item: QuestionProgress) -> None:
        if item.has_started:
            return
        earlier = [q for q in self.questions if q.question.order < item.question.order]
        if not all(q.is_done for q in earlier):
            raise QuestionOutOfOrderError("앞 질문을 먼저 끝내야 합니다")

    def _later_started(self, item: QuestionProgress) -> bool:
        return any(
            q.has_started or q.tap_result is not None
            for q in self.questions
            if q.question.order > item.question.order
        )

    def _ensure_in_progress(self) -> None:
        if self.status is SessionStatus.COMPLETED:
            raise SessionCompletedError("이미 완료된 세션입니다")
        if self.status is SessionStatus.AWAITING_REVIEW:
            raise AwaitingReviewError("교수가 질문을 검수하기 전입니다")

    def _move_to(self, target: SessionStatus) -> None:
        if target not in SESSION_TRANSITIONS[self.status]:
            raise InvalidTransitionError(f"세션 상태 {self.status} → {target} 전이 불가")
        self.status = target
