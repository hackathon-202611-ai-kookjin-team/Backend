"""체험 모드 시연 대본(demo.json)을 따르는 AI 어댑터들.

- 질문: 대본의 질문을 제출물 상자에 고정한다(`find` 글자를 포함한 첫 상자). 하나라도 못 찾으면
  대본을 쓰지 않고 규칙 기반 생성기로 넘긴다(학생이 올린 다른 파일일 수 있다).
- 음성 인식: 질문·턴·학생 유형(프로필)별 대본 답을 돌려준다.
- 꼬리질문: 방금 답이 대본의 답과 같으면 대본의 이어 묻기를, 아니면 규칙 기반으로.
- 평가: 모든 답이 대본과 같으면 대본의 판정·요약을, 아니면 키워드 기반 판정을.
개념 설명 비율(main/follow_up coverage)은 어느 쪽이든 실제 답으로 계산한다(확인 신호의 근거).
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from typing import Protocol

from app.application.ports import (
    EvaluationContext,
    FollowUpContext,
    FollowUpDraft,
    QuestionBrief,
    TranscriptionRequest,
    TurnRecord,
)
from app.domain.answer import TurnKind
from app.domain.assessment import QuestionAssessment
from app.domain.demo_script import DemoProfile, ProfileScript, QuestionScript
from app.domain.errors import AnchorNotFoundError, InvalidTapSelectionError
from app.domain.glossary import Glossary
from app.domain.grounding import contains
from app.domain.question import Question, QuestionDraft
from app.domain.submission import PageBlock, SourceKind, Submission
from app.infrastructure.ai.fake import (
    FakeAnswerEvaluator,
    FakeFollowUpPolicy,
    FakeSpeechTranscriber,
)
from app.infrastructure.ai.heuristic_questions import HeuristicQuestionGenerator
from app.infrastructure.ai.interjections import MIN_INTERJECTIONS, build_interjections
from app.infrastructure.ai.korean import split_sentences
from app.infrastructure.ai.page_questions import (
    FOLLOW_UP_HINTS,
    LENS_CONCEPTS,
    block_evidence,
    region_tap_task,
    text_role,
)
from app.infrastructure.sources.sample_pack import BlockFinder, DemoPack, ScriptedQuestion

logger = logging.getLogger(__name__)


class DemoPackSource(Protocol):
    def demo_pack(self, sample_id: str) -> DemoPack | None: ...


def _squash(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.lower())


def answer_matches(transcript: str, scripted: str) -> bool:
    """전사본이 대본 답과 같은가(띄어쓰기·문장 부호 무시, 앞에 질문 낭독이 붙어도 된다)."""
    target = _squash(scripted)
    return bool(target) and target in _squash(transcript)


def _spaceless(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def find_block(submission: Submission, finder: BlockFinder) -> PageBlock:
    """`finder.page` 쪽에서 `find` 글자를 포함하는 첫 상자(종류 지정 시 그 종류만).

    띄어쓰기만 무시한다(수식의 "/ (x + 2y)"처럼 부호가 뜻을 가르는 경우가 있다)."""
    needle = _spaceless(finder.find)
    for block in submission.page_blocks:
        if block.page != finder.page or (finder.kind is not None and block.kind is not finder.kind):
            continue
        if needle and needle in _spaceless(f"{block.text} {block.label}"):
            return block
    raise AnchorNotFoundError(f"{finder.page}쪽에서 '{finder.find}'을(를) 찾지 못했습니다")


def resolve_script(submission: Submission, pack: DemoPack) -> list[QuestionDraft]:
    """대본 질문들을 이 제출물의 실제 상자에 고정한다. 못 찾으면 `AnchorNotFoundError`."""
    glossary = Glossary.from_submission(submission)
    drafts: list[QuestionDraft] = []
    for item in pack.questions:
        drafts.append(_draft(submission, item, glossary))
    return drafts


def _draft(submission: Submission, item: ScriptedQuestion, glossary: Glossary) -> QuestionDraft:
    block = find_block(submission, item.anchor)
    anchor = submission.resolve_region_anchor(block.page, block.block)
    if item.tap is not None:
        target = find_block(submission, item.tap.target)
        tap = region_tap_task(submission, block, target, item.tap.prompt)
    else:
        tap = region_tap_task(
            submission, block, block, "방금 질문이 가리킨 곳을 종이에서 다시 찾아 눌러 보세요"
        )
    concepts = item.concepts or ((LENS_CONCEPTS[item.lens],) if item.lens else ())
    if not concepts:
        raise AnchorNotFoundError("대본 질문에 개념이 없습니다")
    interjections = item.interjections
    if len(interjections) < MIN_INTERJECTIONS:
        interjections = (*interjections, *build_interjections(anchor, concepts, glossary))[:4]
    return QuestionDraft(
        prompt=item.prompt,
        topic=item.topic,
        intent=item.intent,
        anchor=anchor,
        concepts=concepts,
        tap_task=tap,
        follow_up_hint=FOLLOW_UP_HINTS[item.lens] if item.lens else None,
        interjections=interjections,
        goal_index=item.goal_index,
        lens=item.lens,
        script=item.script,
        # 대본에 적힌 인용을 쓰고, 없으면 짚은 상자 글에서 그대로 따 온다(근거 확인은 유스케이스가)
        evidence=_evidence(block, item.evidence),
    )


def _evidence(block: PageBlock, scripted: tuple[str, ...]) -> tuple[str, ...]:
    """대본의 인용 중 이 상자에 그대로 있는 것(사본마다 글이 조금씩 달라 다시 확인한다).
    하나도 없으면 상자 글에서 그대로 따 온다."""
    source = f"{block.text}\n{block.label}"
    kept = tuple(q for q in scripted if contains(source, q))
    return kept or block_evidence(block, text_role(block.text))


class ScriptedQuestionGenerator:
    """`QuestionGenerator` 구현: 시연 과제면 대본 질문, 아니면 규칙 기반."""

    def __init__(
        self, packs: DemoPackSource, fallback: HeuristicQuestionGenerator | None = None
    ) -> None:
        self._packs = packs
        self._fallback = fallback or HeuristicQuestionGenerator()

    async def generate(
        self, submission: Submission, count: int, brief: QuestionBrief | None = None
    ) -> list[QuestionDraft]:
        candidates: list[str] = []
        if brief is not None and brief.is_regeneration:  # 다시 만들기는 대본 밖(규칙 기반)
            return await self._fallback.generate(submission, count, brief)
        if submission.source.kind is SourceKind.SAMPLE:
            candidates.append(submission.source.label)
        if brief is not None and brief.sample_id:
            candidates.append(brief.sample_id)
        for sample_id in dict.fromkeys(candidates):
            pack = self._packs.demo_pack(sample_id)
            if pack is None or len(pack.questions) < count:
                continue
            try:
                return resolve_script(submission, pack)[:count]
            except (AnchorNotFoundError, InvalidTapSelectionError) as exc:
                logger.info(
                    "시연 대본 %s를 이 제출물에 맞추지 못함(%s) → 규칙 기반", sample_id, exc
                )
        return await self._fallback.generate(submission, count, brief)


def _profile_order(script: QuestionScript, preferred: DemoProfile | None) -> list[ProfileScript]:
    first = script.for_profile(preferred)
    rest = [p for name, p in script.profiles if name is not preferred]
    return [first, *rest] if first is not None else rest


def matching_profile(
    script: QuestionScript, turns: tuple[TurnRecord, ...], preferred: DemoProfile | None
) -> ProfileScript | None:
    """답한 턴들이 모두 대본과 같은 프로필의 말투(원형 또는 변형, 먼저 `preferred`를 본다)."""
    for profile in _profile_order(script, preferred):
        for form in profile.forms:  # 원형과 말투 변형
            if len(turns) > len(form.turns):
                continue
            if all(
                answer_matches(turn.transcript, scripted.answer)
                for turn, scripted in zip(turns, form.turns, strict=False)
            ):
                return form
    return None


class ScriptedSpeechTranscriber:
    """`SpeechTranscriber` 구현(체험 모드). 대본이 있으면 대본 답, 없으면 fake 전사."""

    def __init__(self, fallback: FakeSpeechTranscriber | None = None) -> None:
        self._fallback = fallback or FakeSpeechTranscriber()

    async def transcribe(self, request: TranscriptionRequest) -> str:
        script = request.question.script
        found = script.for_profile(request.profile) if script else None
        profile = found.form(request.script_variant) if found else None
        if profile is None or request.turn_index >= len(profile.turns):
            return await self._fallback.transcribe(request)
        answer = profile.turns[request.turn_index].answer
        first_main = request.turn_kind is TurnKind.MAIN and request.question.order == 1
        if request.profile is DemoProfile.RELAYED and first_main:
            return f"{request.question.prompt} {answer}"  # 음성 비서에게 묻듯 질문을 먼저 읽는다
        return answer


_QUOTED = re.compile(r"[‘'\"“]([^’'\"”]{1,20})[’'\"”]")


def scripted_reason(follow_up: str) -> str:
    """대본 이어 묻기의 짧은 기본 이유: 인용한 표현이 있으면 그것을 더 확인한다고 쓴다."""
    found = _QUOTED.search(follow_up)
    if found:
        return f"'{found.group(1)}'라고만 해서 근거를 더 확인"
    return "본 답을 같은 기준에서 더 구체적으로 확인"


class ScriptedFollowUpPolicy:
    """`FollowUpPolicy` 구현(체험 모드)."""

    def __init__(self, fallback: FakeFollowUpPolicy | None = None) -> None:
        self._fallback = fallback or FakeFollowUpPolicy()

    async def decide(self, context: FollowUpContext) -> FollowUpDraft | None:
        script = context.question.script
        if script is not None:
            profile = matching_profile(script, context.turns, context.profile)
            if profile is not None:
                following = len(context.turns)
                if following < len(profile.turns):
                    prompt = profile.turns[following].follow_up
                    assert prompt is not None  # 대본 형식이 보장
                    return FollowUpDraft(prompt=prompt, reason=scripted_reason(prompt))
                if not context.required:
                    return None
        return await self._fallback.decide(context)


class ScriptedAnswerEvaluator:
    """`AnswerEvaluator` 구현(체험 모드)."""

    def __init__(self, fallback: FakeAnswerEvaluator | None = None) -> None:
        self._fallback = fallback or FakeAnswerEvaluator()

    async def evaluate(self, context: EvaluationContext) -> QuestionAssessment:
        base = await self._fallback.evaluate(context)
        script = context.question.script
        if script is None:
            return base
        profile = matching_profile(script, context.turns, context.profile)
        if profile is None:
            return base
        quotes = base.evidence_quotes or _first_sentence(context.question, context.turns)
        return replace(
            base,
            verdict=profile.verdict,
            summary=profile.summary or base.summary,
            evidence_quotes=quotes,
        )


def _first_sentence(question: Question, turns: tuple[TurnRecord, ...]) -> tuple[str, ...]:
    main = next((t for t in turns if t.kind is TurnKind.MAIN), None)
    if main is None:
        return ()
    sentences = [s for s in split_sentences(main.transcript) if s not in question.prompt]
    return tuple(sentences[:1])
