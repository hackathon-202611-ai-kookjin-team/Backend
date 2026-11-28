"""리포트 항목의 판단 근거(basis, #27): 인용은 원문 그대로, 못 찾으면 null(지어내지 않는다)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from app.domain.answer import AnswerChannel, Attempt, Turn, TurnKind
from app.domain.assessment import QuestionAssessment, Verdict
from app.domain.basis import build_basis, overlap, split_sentences
from app.domain.question import Interjection
from app.domain.rubric import Criterion, LevelDescriptors
from app.domain.session import QuestionProgress
from tests.infrastructure.scope_fixture import WORDBOOK_PROMPT, question

NOW = datetime(2026, 11, 26, tzinfo=UTC)
FOLLOW_UP = "방금 '짝'이라고 하셨는데, 두 목록에서 같은 단어임은 무엇으로 보장되나요?"
MAIN_ANSWER = "음, 단어표를 먼저 모아 두고요. 퀴즈에서는 영어 목록과 한글 목록을 짝지어 써요."
FOLLOW_ANSWER = "같은 인덱스로 넣으니까 짝이 맞아요. 그래서 index로 찾으면 돼요."


def turn(turn_id: str, kind: TurnKind, prompt: str, *answers: str) -> Turn:
    return Turn(
        id=turn_id,
        kind=kind,
        prompt=prompt,
        time_limit_sec=90,
        created_at=NOW,
        attempts=[
            Attempt(
                number=n,
                transcript=text,
                duration_sec=10,
                channel=AnswerChannel.TYPED,
                recorded_at=NOW,
            )
            for n, text in enumerate(answers, start=1)
        ],
    )


def progress(**question_changes: object) -> QuestionProgress:
    q = replace(question(), **question_changes)  # type: ignore[arg-type]
    return QuestionProgress(
        question=q,
        turns=[
            turn("q1-t1", TurnKind.MAIN, q.prompt, "처음 답이에요 짝은 몰라요.", MAIN_ANSWER),
            turn("q1-t2", TurnKind.FOLLOW_UP, FOLLOW_UP, FOLLOW_ANSWER),
        ],
    )


def assessment(**changes: object) -> QuestionAssessment:
    base = QuestionAssessment(
        verdict=Verdict.PARTIAL,
        summary="요약",
        evidence_quotes=(),
        concepts_explained=(),
        concepts_missing=(),
        main_coverage=0.5,
        follow_up_coverage=0.5,
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def test_said_quote_is_the_most_overlapping_sentence_verbatim() -> None:
    item = progress()
    basis = build_basis(item, assessment(concepts_explained=("같은 인덱스의 짝", "양자역학")))
    said, nothing = basis.said
    assert said.quote == "같은 인덱스로 넣으니까 짝이 맞아요."  # 조사가 달라도(인덱스의/인덱스로)
    assert said.turn_id == "q1-t2"
    assert (nothing.quote, nothing.turn_id) == (None, None)  # 겹치는 낱말이 없으면 지어내지 않는다
    # 평가에 쓰이지 않은 시도(재녹음 전 답)는 후보가 아니다
    old = build_basis(item, assessment(concepts_explained=("처음 몰라요",)))
    assert old.said[0].quote is None


def test_evidence_quote_wins_a_tie_but_only_if_it_is_in_the_transcript() -> None:
    item = progress()
    quote = "영어 목록과 한글 목록을 짝지어"
    basis = build_basis(
        item,
        assessment(
            evidence_quotes=(
                "영어목록과 한글목록을",
                quote,
            ),  # 앞의 것은 띄어쓰기가 달라 원문에 없다
            concepts_explained=("영어 목록 짝",),
        ),
    )
    assert basis.said[0].quote == quote and basis.said[0].turn_id == "q1-t1"


def test_missing_points_at_the_question_that_asked_it() -> None:
    interjection = Interjection(id="q1-i1", trigger_terms=("예문",), prompt="예문은 어디에 쓰나요?")
    item = progress(interjections=(interjection,))
    basis = build_basis(
        item,
        assessment(
            concepts_missing=("퀴즈에서의 쓰임", "같은 단어 보장", "예문 쓰임", "구절 없음"),
            missing_asked=(
                ("퀴즈에서의 쓰임", "이후  퀴즈에서 어떻게 쓰이는지."),  # 띄어쓰기·끝 부호는 무시
                ("같은 단어 보장", "같은 단어임은 무엇으로 보장되나요"),
                ("예문 쓰임", "예문은 어디에 쓰나요"),
            ),
        ),
    )
    main, follow, inter, none = basis.missing
    assert (main.asked_quote, main.asked_turn_id) == ("이후 퀴즈에서 어떻게 쓰이는지", "q1-t1")
    assert main.asked_quote in WORDBOOK_PROMPT  # 질문 문장에 글자 그대로
    assert (follow.asked_quote, follow.asked_turn_id) == (
        "같은 단어임은 무엇으로 보장되나요",
        "q1-t2",
    )
    assert (inter.asked_quote, inter.asked_turn_id) == ("예문은 어디에 쓰나요", None)
    assert (none.asked_quote, none.asked_turn_id) == (None, None)


def test_an_assessment_saved_before_missing_asked_reads_as_null() -> None:
    basis = build_basis(progress(), assessment(concepts_missing=("퀴즈에서의 쓰임",)))
    assert [(m.concept, m.asked_quote, m.asked_turn_id) for m in basis.missing] == [
        ("퀴즈에서의 쓰임", None, None)
    ]


def test_level_sentence_comes_from_the_questions_criterion_copy() -> None:
    levels = LevelDescriptors.of(understood="짝과 쓰임을 함께 말한다", partial="", not_explained="")
    criterion = Criterion.of(0, "단어표 쓰임", levels=levels)
    with_rubric = progress(criterion=criterion)
    assert build_basis(with_rubric, assessment(verdict=Verdict.UNDERSTOOD)).level_sentence == (
        "짝과 쓰임을 함께 말한다"
    )
    assert build_basis(with_rubric, assessment()).level_sentence is None  # 빈 수준 문장
    plain = build_basis(progress(), assessment(concepts_unasked=("예문",)))
    assert (plain.level, plain.level_sentence, plain.unasked) == (Verdict.PARTIAL, None, ("예문",))


def test_sentence_split_and_overlap_are_loose_but_literal() -> None:
    text = "첫째 문장이에요.  둘째 문장?\n셋째"
    assert split_sentences(text) == ["첫째 문장이에요.", "둘째 문장?", "셋째"]
    assert all(s in text for s in split_sentences(text))
    assert overlap("분비물 점도", "분비물이 묽어져요") == 1
    assert overlap("가 나", "가나다") == 0  # 한 글자 낱말은 세지 않는다
