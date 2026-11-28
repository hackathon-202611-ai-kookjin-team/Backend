"""규칙 기반 꼬리질문(실제 생성이 실패했을 때·실제 AI가 없을 때의 대체 경로)이 말이 되는지.

받은 피드백: 적정 그래프 질문에 "표를 보고 판단했는데 가래가 원인이라고 생각해서 그렇게 했습니다."라고
답하자 "방금 말씀하신 '가래'가 표시한 그래프에서는 구체적으로 무엇을 가리키나요?"가 나왔고, 이어
"음 그냥 수치가 낮아서요. 잘 모르겠습니다."에는 "방금 '수치'라고 하셨는데 …"가 나왔다.

시연 과제 5개 × 질문 3개 × 답 유형(충실·모호·딴 얘기·모르겠다)으로 돌려, 꼬리질문이
- 이 질문과 상관없는 낱말이나 어디에나 붙는 말을 인용하지 않고,
- 질문·제출물·학생 답에 있는 말만 쓰며(틀 문장의 낱말 제외),
- 근거 검사·답 미리 말하기 검사·위치 번호 금지를 모두 통과하는지 본다.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from functools import cache

import pytest

from app.application.ports import FollowUpContext, FollowUpDraft, TranscriptionRequest, TurnRecord
from app.application.sources import SampleSource
from app.domain.answer import TurnKind
from app.domain.demo_script import DemoProfile
from app.domain.glossary import Glossary
from app.domain.grounding import (
    check_follow_up,
    contains,
    extract_claims,
    submission_text,
)
from app.domain.question import Question
from app.domain.submission import CodeAnchor, Submission, has_position_number
from app.infrastructure.ai import fake
from app.infrastructure.ai.claude_follow_up import hint_problems
from app.infrastructure.ai.fake import (
    FILLER_TERMS,
    SAFE_FOLLOW_UP,
    FakeFollowUpPolicy,
    FakeSpeechTranscriber,
    ask_clauses,
    ask_topic,
    is_dunno,
)
from app.infrastructure.ai.korean import compact
from app.infrastructure.ai.scripted import ScriptedQuestionGenerator
from app.infrastructure.ai.terms import noun_like_terms
from app.infrastructure.sources.samples import SampleLibrary

SAMPLES = ("nursing-care", "chem-lab", "biz-case", "calc-handwriting", "word-count")
VAGUE = "음 그냥 수치가 낮아서요. 잘 모르겠습니다."
OFF_TOPIC = "표를 보고 판단했는데 가래가 원인이라고 생각해서 그렇게 했습니다."
UNRELATED = "어제 친구랑 점심 먹으면서 축구 경기 얘기를 했는데 그게 제일 재미있었어요."
DUNNO = "잘 모르겠습니다."
STYLES = ("good", "vague", "off_topic", "unrelated", "dunno")
_PARTICLE = re.compile(r"(?:에서|으로|을|를|이|가|은|는|의|에|로|와|과|도)$")


@dataclass(frozen=True)
class Case:
    sample: str
    submission: Submission
    question: Question
    good: str

    def answer(self, style: str) -> str:
        return {
            "good": self.good,
            "vague": VAGUE,
            "off_topic": OFF_TOPIC,
            "unrelated": UNRELATED,
            "dunno": DUNNO,
        }[style]


@cache
def cases() -> tuple[Case, ...]:
    """시연 과제의 질문들: 네 과제는 검수된 대본 질문, 코드 과제는 규칙 기반 질문."""
    library = SampleLibrary()
    generator = ScriptedQuestionGenerator(library)
    found: list[Case] = []
    for sample in SAMPLES:
        submission = asyncio.run(library.load(SampleSource(sample_id=sample)))
        drafts = asyncio.run(generator.generate(submission, 3, None))
        assert len(drafts) == 3
        for order, draft in enumerate(drafts, start=1):
            question = Question.from_draft(draft, question_id=f"q{order}", order=order)
            strong = question.script.for_profile(DemoProfile.STRONG) if question.script else None
            # 대본이 없는 코드 과제: 기대 개념의 단서를 모두 말하는 답
            cues = ", ".join(c.keywords[0] for c in question.concepts)
            good = strong.turns[0].answer if strong else f"제 생각에는 {cues} 이런 점을 봤어요."
            found.append(Case(sample, submission, question, good))
    return tuple(found)


def template_words() -> set[str]:
    """꼬리질문 틀 문장 자체의 낱말(자리 표시를 뺀 것)."""
    words: set[str] = set()
    for name, value in vars(fake).items():
        if name.endswith("FOLLOW_UP") and isinstance(value, str):
            words.update(noun_like_terms(re.sub(r"\{\w+\}", " ", value)))
    return words


def decide(case: Case, *answers: str, final: bool = False) -> FollowUpDraft | None:
    """본 답(과 앞선 꼬리 답들) 뒤의 다음 꼬리질문. 앞선 꼬리질문은 정책이 만든 것을 그대로 쓴다."""
    policy = FakeFollowUpPolicy()
    turns: list[TurnRecord] = []
    prompt, kind = case.question.prompt, TurnKind.MAIN
    draft: FollowUpDraft | None = None
    for number, answer in enumerate(answers, start=1):
        turns.append(TurnRecord(kind, prompt, answer))
        draft = asyncio.run(
            policy.decide(
                FollowUpContext(
                    submission=case.submission,
                    question=case.question,
                    turns=tuple(turns),
                    required=number == 1,
                    follow_up_number=number,
                    is_final=final or number == 2,
                )
            )
        )
        if draft is None:
            return None
        prompt, kind = draft.prompt, TurnKind.FOLLOW_UP
    return draft


def assert_sound(case: Case, draft: FollowUpDraft, answer: str, context: str) -> None:
    question, submission = case.question, case.submission
    whole = submission_text(submission)
    prompt = draft.prompt
    assert prompt != SAFE_FOLLOW_UP, context  # 틀이 통하지 않아 일반 문장으로 물러난 것이 아니다
    assert draft.reason.strip(), context
    # 1) 인용은 학생이 방금 한 말 그대로이고, 이 질문과 이어진 낱말이다
    cues = [kw for c in question.concepts for kw in c.keywords]
    for quoted in extract_claims(prompt).quoted:
        assert contains(answer, quoted), (context, prompt)
        assert compact(quoted) not in FILLER_TERMS, (context, prompt)
        tied = contains(whole, quoted) or any(compact(kw) in compact(quoted) for kw in cues)
        assert tied, (context, prompt)
    # 2) 근거 검사, 답 미리 말하기 검사, 위치 번호
    assert not check_follow_up(submission, question.anchor, prompt, answer), (context, prompt)
    leak_context = FollowUpContext(
        submission=submission,
        question=question,
        turns=(TurnRecord(TurnKind.MAIN, question.prompt, answer),),
        required=True,
        follow_up_number=1,
    )
    assert hint_problems(leak_context, prompt) == [], (context, prompt)
    if not isinstance(question.anchor, CodeAnchor):
        assert not has_position_number(prompt), (context, prompt)
        assert not re.search(r"\d+\s*(?:행|번째\s*줄)", prompt), (context, prompt)
    # 3) 질문·제출물·학생 답에 없는 낱말을 새로 꺼내지 않는다(틀 문장의 낱말은 제외)
    known = f"{question.prompt}\n{whole}\n{answer}\n{question.anchor.short_label()}"
    frame = template_words()
    for word in noun_like_terms(prompt):
        bare = _PARTICLE.sub("", word)  # 한 글자 낱말 뒤의 조사("표의", "줄을")
        assert word in frame or contains(known, word) or contains(known, bare), (
            context,
            prompt,
            word,
        )
    # 4) 전에 나오던 뜻 없는 물음 꼴
    assert "구체적으로 무엇을 가리키나요" not in prompt, (context, prompt)
    assert "빼고 생각하면" not in prompt, (context, prompt)


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("sample", SAMPLES)
def test_first_follow_up_is_sound_for_every_seeded_question(sample: str, style: str) -> None:
    for case in (c for c in cases() if c.sample == sample):
        answer = case.answer(style)
        draft = decide(case, answer)
        assert draft is not None  # 본 답 뒤에는 반드시 하나
        assert_sound(case, draft, answer, f"{sample} q{case.question.order} {style}")


@pytest.mark.parametrize("second", ["vague", "unrelated", "dunno"])
@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("sample", SAMPLES)
def test_second_follow_up_is_sound_and_never_repeats(sample: str, style: str, second: str) -> None:
    for case in (c for c in cases() if c.sample == sample):
        first = decide(case, case.answer(style))
        assert first is not None
        answer = case.answer(second)
        draft = decide(case, case.answer(style), answer)
        assert draft is not None  # 얼버무리거나 딴 얘기면 한 번 더 묻는다
        where = f"{sample} q{case.question.order} {style}→{second}"
        assert_sound(case, draft, answer, where)
        assert compact(draft.prompt) != compact(first.prompt), where


@pytest.mark.parametrize("style", ["vague", "off_topic", "unrelated", "dunno"])
@pytest.mark.parametrize("sample", SAMPLES)
def test_fillers_and_unrelated_words_are_never_quoted(sample: str, style: str) -> None:
    for case in (c for c in cases() if c.sample == sample):
        answer = case.answer(style)
        draft = decide(case, answer)
        assert draft is not None
        quoted = extract_claims(draft.prompt).quoted
        assert "수치" not in quoted and "원인" not in quoted and "친구랑" not in quoted
        if sample != "nursing-care":  # '가래'는 간호 과제의 말이다 — 다른 과제에서는 상관없는 낱말
            assert quoted == (), (sample, case.question.order, draft.prompt)


def chem_first_question() -> Case:
    return next(c for c in cases() if c.sample == "chem-lab" and c.question.order == 1)


def test_reported_chem_lab_exchange_now_steers_to_what_the_question_asked() -> None:
    case = chem_first_question()
    assert case.question.prompt.startswith("표시한 그래프에서 당량점을 정하셨는데")
    first = decide(case, OFF_TOPIC)
    assert first is not None
    assert first.prompt == (
        "방금 답만으로는 곡선의 어떤 모양을 보고 거기라고 정했는지가 잘 드러나지 않았어요. "
        "그 부분을 표시한 그래프에서 짚어 가며 말해 주세요."
    )
    second = decide(case, OFF_TOPIC, VAGUE)
    assert second is not None
    assert second.prompt == (
        "괜찮아요. 한 번에 다 말하지 않아도 돼요. 표시한 그래프를 다시 보면서, "
        "곡선의 어떤 모양을 보고 거기라고 정했는지부터 하나만 말해 볼까요?"
    )
    assert second.reason == "모르겠다고 해서 범위를 좁혀 다시 물음"


def test_a_good_answer_is_followed_up_with_the_students_own_tied_word() -> None:
    case = chem_first_question()
    draft = decide(case, case.good)
    assert draft is not None
    (quoted,) = extract_claims(draft.prompt).quoted
    assert contains(case.good, quoted)
    assert any(kw in quoted for c in case.question.concepts for kw in c.keywords)
    assert "표시한 그래프" in draft.prompt


def test_follow_up_moves_on_to_the_part_of_the_question_not_yet_touched() -> None:
    """물음이 둘인 질문: 첫 물음의 단서만 나왔으면 둘째 물음으로 돌린다(무엇이 답인지는 말하지 않는다)."""
    case = chem_first_question()
    answer = "곡선이 가파르게 확 뛰는 곳 한가운데를 잡았어요."
    draft = decide(case, answer)
    assert draft is not None
    assert "그 점의 pH가 7이 아니라 더 높게 나온 이유" in draft.prompt
    assert "가파르'" not in draft.prompt  # 단서의 어간 조각("가파르")을 낱말처럼 인용하지 않는다
    for cue in ("짝염기", "가수분해", "아세트산 이온", "약산", "강염기"):
        assert cue not in draft.prompt
    assert_sound(case, draft, answer, "chem-lab q1 partial")


def test_dunno_and_near_empty_answers_get_an_encouraging_narrower_prompt() -> None:
    for text in ("잘 모르겠습니다.", "음…", "기억이 안 나요", "네"):
        assert is_dunno(text)
    for text in ("그냥 빨라서요", "가래 때문에 그렇게 했어요"):
        assert not is_dunno(text)
    for case in cases():
        draft = decide(case, DUNNO)
        assert draft is not None and draft.prompt.startswith("괜찮아요"), case.question.prompt
        assert extract_claims(draft.prompt).quoted == ()
        again = decide(case, DUNNO, DUNNO)
        assert again is not None and again.prompt != draft.prompt
        assert again.prompt.startswith(("괜찮아요", "천천히"))


def test_a_tied_word_is_still_quoted_even_when_the_student_adds_i_dont_know() -> None:
    nursing = next(c for c in cases() if c.sample == "nursing-care" and c.question.order == 1)
    draft = decide(nursing, "수포음이 들려서요. 나머지는 잘 모르겠어요.")
    assert draft is not None and "'수포음'" in draft.prompt


def test_a_cue_is_never_quoted_with_its_particle_still_attached() -> None:
    calc = next(c for c in cases() if c.sample == "calc-handwriting" and c.question.order == 1)
    assert any("겉" in c.keywords for c in calc.question.concepts)
    draft = decide(
        calc, "겉을 먼저 미분해서 2y가 나오고, 속에 있는 y를 다시 미분해서 곱해 줘야 해요."
    )
    assert draft is not None
    assert "'겉을'" not in draft.prompt and "'속에'" not in draft.prompt
    nursing = next(c for c in cases() if c.sample == "nursing-care" and c.question.order == 3)
    told = decide(nursing, "그대로면 의사한테 알려야 할 것 같아요.")
    assert told is not None and "'의사한테'" not in told.prompt


def test_english_words_are_quoted_only_when_they_are_terms_of_the_submission() -> None:
    case = next(c for c in cases() if c.sample == "word-count" and c.question.order == 1)
    glossary = Glossary.from_submission(case.submission)
    assert "the" not in glossary.terms
    draft = decide(case, "The랑 the가 따로 세어져서 그냥 그렇게 했어요.")
    assert draft is not None and "'the'" not in draft.prompt.lower()


# ── 질문 문장에서 물음을 떼어 내기 ─────────────────────────────────────────


def test_ask_clauses_keep_the_asks_and_drop_the_preamble() -> None:
    prompt = (
        "표시한 그래프에서 당량점을 정하셨는데, 곡선의 어떤 모양을 보고 거기라고 정했나요? "
        "그 점의 pH가 7이 아니라 더 높게 나온 이유도 같이 말해 주세요."
    )
    assert ask_clauses(prompt) == [
        "곡선의 어떤 모양을 보고 거기라고 정했나요",
        "그 점의 pH가 7이 아니라 더 높게 나온 이유도 같이 말해 주세요",
    ]
    # 평서문(상황 설명)은 물음이 아니다
    nursing = (
        "표시한 표에서 SpO2가 91%까지 떨어져 있었는데도 가스교환장애가 아니라 비효과적 기도청결을 "
        "1순위로 두셨어요. 어떤 사정 자료를 보고 그렇게 판단했는지 설명해 주세요."
    )
    assert ask_clauses(nursing) == ["어떤 사정 자료를 보고 그렇게 판단했는지 설명해 주세요"]
    assert ask_clauses("이 부분은 중요합니다.") == []


@pytest.mark.parametrize(
    ("clause", "topic"),
    [
        ("곡선의 어떤 모양을 보고 거기라고 정했나요", "곡선의 어떤 모양을 보고 거기라고 정했는지"),
        ("그 점에서는 접선이 어떻게 될까요", "그 점에서는 접선이 어떻게 될지"),
        (
            "그랬다면 계산한 산도는 실제보다 높게 나올까요, 낮게 나올까요",
            "그랬다면 계산한 산도는 실제보다 높게 나올지, 낮게 나올지",
        ),
        ("이 결과에서 가장 약한 근거는 무엇인가요", "이 결과에서 가장 약한 근거는 무엇인지"),
        ("지금 방식은 어떤가요", "지금 방식은 어떤지"),
        ("간호계획에서 무엇을 바꾸시겠어요", "간호계획에서 무엇을 바꾸실지"),
        ("이 두 개가 반대로 움직이는 게 왜 문제인지 설명해 주세요", "이 두 개가 반대로 움직이는 게 왜 문제인지"),
        (
            "어떤 순서로 되돌려 계산했는지 말로 따라가 주세요",
            "어떤 순서로 되돌려 계산했는지",
        ),
        ("그게 이 프로그램의 목적에 괜찮은지도 말해 주세요", "그게 이 프로그램의 목적에 괜찮은지"),
        (
            "그 점의 pH가 7이 아니라 더 높게 나온 이유도 같이 말해 주세요",
            "그 점의 pH가 7이 아니라 더 높게 나온 이유",
        ),
        ("얻는 것과 잃는 것을 함께 말해 주세요", "얻는 것과 잃는 것"),
        # 제출물을 인용해 자리를 가리킨 말은 "그 …"로 — 꼬리질문의 따옴표는 학생의 말에만 쓴다
        (
            "표시한 문단에서 '학생 120명을 대상으로…'라고 한 방법을 고른 이유는 무엇인지 설명해 주세요",
            "그 방법을 고른 이유는 무엇인지",
        ),
        ("count_words 함수가 결과를 'counts'에 쌓아 가는 방식을 말해 주세요", "count_words 함수가 결과를 counts에 쌓아 가는 방식"),
    ],
)  # fmt: skip
def test_ask_topic_only_changes_the_ending(clause: str, topic: str) -> None:
    assert ask_topic(clause) == topic


def test_ask_topic_gives_up_on_shapes_it_does_not_know() -> None:
    assert ask_topic("이건 그냥 해 보죠") is None
    assert ask_topic("여러 가지 말해 주세요") is None  # "가지"는 "…는지"가 아니다
    assert ask_topic("'이 문장' 과 '저 문장' 을 견주어 말해 주세요") is None  # 인용이 남는다


# ── 시연용 받아쓰기: 몇 번째 꼬리질문인지는 문장 머리가 아니라 턴 순서로 안다 ──


async def test_fake_transcriber_tells_follow_ups_apart_by_turn_index() -> None:
    case = next(c for c in cases() if c.sample == "word-count" and c.question.order == 2)
    transcriber = FakeSpeechTranscriber()

    async def heard(turn_index: int) -> str:
        return await transcriber.transcribe(
            TranscriptionRequest(
                audio=None,  # type: ignore[arg-type]
                glossary=Glossary.empty(),
                question=case.question,
                turn_kind=TurnKind.FOLLOW_UP,
                turn_prompt="괜찮아요. 한 번에 다 말하지 않아도 돼요.",
                attempt_number=1,
                turn_index=turn_index,
            )
        )

    assert await heard(1) == "아마 그냥 찾는 게 빨라서요."
    assert await heard(2) != await heard(1)
