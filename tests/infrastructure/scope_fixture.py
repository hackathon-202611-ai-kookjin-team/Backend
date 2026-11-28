"""평가 범위·꼬리질문·탭 과제 테스트가 함께 쓰는 작은 코드 제출물.

단어장을 미리 모아 두고(`collect`), 퀴즈에서 그 목록으로 답을 정하는(`answer_for`) 두 파일이다.
`collect`에는 질문이 묻지 않는 내용(뜻과 예문을 따로 적는 줄)이 함께 있다 — 짚은 곳에 있다고 해서
물은 것은 아니라는 경우를 만들기 위해서다.
"""

from __future__ import annotations

from app.domain.question import Concept, Interjection, Question
from app.domain.submission import CodeChunk, MaterialKind, SourceKind, SourceRef, Submission
from app.infrastructure.ai.heuristic_questions import code_tap_task

WORDBOOK = """\
def collect(cards):
    english = []
    korean = []
    notes = []
    for card in cards:
        english.append(card.front)
        meaning, _, example = card.back.partition("\\n")
        korean.append(meaning)  # 뜻만 저장
        notes.append(f"{meaning} {example}")  # 뜻과 예문 저장
    return english, korean, notes
"""

QUIZ = """\
def answer_for(shown, english, korean):
    try:
        if shown.upper() != shown.lower():
            try:
                return korean[english.index(shown)]
            except ValueError:
                return english[korean.index(shown)]
        return english[korean.index(shown)]
    except ValueError:
        print("모르는 단어 감지됨")
        return "모름"
"""

SUBMISSION = Submission(
    title="단어 퀴즈 자동 풀이",
    source=SourceRef(SourceKind.SAMPLE, "scope-fixture"),
    material=MaterialKind.CODE,
    chunks=(
        CodeChunk("wordbook.py", tuple(WORDBOOK.splitlines())),
        CodeChunk("quiz.py", tuple(QUIZ.splitlines())),
    ),
)

WORDBOOK_PROMPT = (
    "collect로 단어표를 미리 모아 두는 방식이 이후 퀴즈에서 어떻게 쓰이는지 설명해 주세요."
)
BRANCH_PROMPT = (
    "answer_for에서 화면 단어를 보고 답을 정하는 분기가 어떻게 동작하고, "
    "어떤 단어에서 틀릴 수 있나요?"
)


def question(
    prompt: str = WORDBOOK_PROMPT,
    *,
    path: str = "wordbook.py",
    start: int = 1,
    end: int = 10,
    concepts: tuple[Concept, ...] | None = None,
) -> Question:
    chunk = next(c for c in SUBMISSION.code_chunks if c.path == path)
    anchor = SUBMISSION.resolve_code_anchor(path, start, end, start)
    return Question(
        id="q1",
        order=1,
        prompt=prompt,
        topic="단어표 쓰임",
        intent="미리 모은 단어표가 퀴즈 풀이에서 어떻게 쓰이는지 설명할 수 있는지",
        anchor=anchor,
        concepts=concepts
        or (
            Concept("짝 목록으로 답 찾기", ("인덱스", "index", "같은 자리", "짝")),
            Concept("뜻과 예문 분리", ("예문", "notes", "나눠")),
        ),
        tap_task=code_tap_task(chunk, start, end, "결과를 돌려주는 줄을 눌러 보세요"),
        interjections=(
            Interjection(
                "q1-i1", ("인덱스", "index"), "방금 말한 인덱스가 두 목록을 어떻게 잇나요?"
            ),
        ),
    )


def branch_question() -> Question:
    return question(
        BRANCH_PROMPT,
        path="quiz.py",
        start=1,
        end=11,
        concepts=(
            Concept("문자 종류로 가르기", ("대소문자", "영어인지", "한글인지", "알파벳")),
            Concept("못 찾을 때의 처리", ("ValueError", "모름", "예외")),
            Concept("틀리는 단어", ("숫자", "기호", "섞인")),
        ),
    )
