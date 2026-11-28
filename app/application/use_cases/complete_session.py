from __future__ import annotations

import asyncio
import logging

from app.application.ports import (
    AiToolkit,
    AiToolkitProvider,
    AnswerEvaluator,
    Clock,
    EvaluationContext,
    IntegrityContext,
    ObservationLog,
    SessionRepository,
)
from app.application.use_cases.answer_capture import answered_turns
from app.domain.assessment import QuestionEvaluation, Report
from app.domain.session import QuestionProgress, Session

logger = logging.getLogger(__name__)


class CompleteSession:
    """모든 질문이 끝난 세션을 평가하고 확인 신호를 계산해 리포트를 고정한다.

    이미 완료됐다면 다시 평가하지 않고 그대로 돌려준다(멱등).
    """

    def __init__(
        self,
        *,
        repository: SessionRepository,
        ai: AiToolkitProvider,
        observations: ObservationLog,
        clock: Clock,
    ) -> None:
        self._repository = repository
        self._ai = ai
        self._observations = observations
        self._clock = clock

    async def execute(self, session_id: str) -> Session:
        session = self._repository.get(session_id)
        if session.report is not None:
            return session
        session.ensure_can_complete()
        toolkit = self._ai.for_answers(session.answer_handling)

        evaluations = await asyncio.gather(
            *(self._evaluate(toolkit.evaluator, session, item) for item in session.questions)
        )
        report = await self._report(toolkit, session, tuple(evaluations))
        session.complete(report, completed_at=report.created_at)
        self._repository.save(session)
        logger.info(
            "세션 완료 id=%s overall=%s needs_check=%s",
            session.id,
            report.overall,
            report.integrity.needs_check,
        )
        return session

    async def reevaluate(
        self, session_id: str, question_id: str | None = None, *, only_rule_based: bool = False
    ) -> Session:
        """완료된 세션의 AI 평가를 다시 돌린다(교수용). 답·녹음·교수 판정은 건드리지 않는다.

        `question_id`를 주면 그 질문만, `only_rule_based`면 AI 호출이 실패해 규칙으로 대신한
        평가("규칙 기반 평가")만 다시 한다. 확인 신호도 새 평가로 다시 계산한다.
        """
        session = self._repository.get(session_id)
        current = session.require_report()
        if question_id is not None:
            session.progress(question_id)  # 없는 질문이면 QuestionNotFoundError
        targets = [
            item
            for item in session.questions
            if (question_id is None or item.question.id == question_id)
            and (not only_rule_based or item.question.id in current.rule_based_question_ids)
        ]
        if not targets:
            return session
        toolkit = self._ai.for_answers(session.answer_handling)
        fresh = await asyncio.gather(
            *(self._evaluate(toolkit.evaluator, session, item) for item in targets)
        )
        by_id = {e.question_id: e for e in fresh}
        evaluations = tuple(by_id.get(e.question_id, e) for e in current.evaluations)
        session.replace_report(await self._report(toolkit, session, evaluations))
        self._repository.save(session)
        logger.info("다시 평가 id=%s 질문 %d개", session.id, len(targets))
        return session

    async def _report(
        self, toolkit: AiToolkit, session: Session, evaluations: tuple[QuestionEvaluation, ...]
    ) -> Report:
        integrity = await toolkit.integrity_analyzer.analyze(
            IntegrityContext(
                session=session,
                assessments={e.question_id: e.assessment for e in evaluations},
                observations=tuple(self._observations.list(session.id)),
            )
        )
        return Report(created_at=self._clock.now(), evaluations=evaluations, integrity=integrity)

    @staticmethod
    async def _evaluate(
        evaluator: AnswerEvaluator, session: Session, item: QuestionProgress
    ) -> QuestionEvaluation:
        assessment = await evaluator.evaluate(
            EvaluationContext(
                submission=session.submission,
                question=item.question,
                turns=answered_turns(item),
                profile=session.profile_for(item.question.id),
            )
        )
        return QuestionEvaluation(question_id=item.question.id, assessment=assessment)
