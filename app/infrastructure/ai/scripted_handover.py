"""넘겨줘 대본 대역: 실제 AI 없이(네트워크 없이) 같은 흐름을 낸다.

`demo.json`(형식: 시연 데이터 작업의 demo_schema)에 있는 것은 대본을 그대로 쓰고, 없는 것은 단순하지만
안전한 규칙으로 낸다. 노하우를 지어내지 않는다 — 문장은 답 원문이거나 대본 문장이고, 후임자 답은
인수인계서 문장 그대로다.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from pathlib import Path, PurePath
from typing import Any

from app.application.handover_ports import (
    AnchorDraft,
    BasisDraft,
    DemoAnchor,
    DemoAnswer,
    DemoBasis,
    DemoDocument,
    DemoLive,
    DemoQuestion,
    DemoSentence,
    DemoSuccessor,
    DemoTask,
    DemoTurn,
    DocumentSentence,
    HandoverAi,
    HandoverDemoPack,
    HandoverDemoSource,
    HandoverFollowUpDraft,
    HandoverQuestionDraft,
    InterviewRequest,
    SentenceDraft,
    SuccessorReply,
    UploadedDocument,
)
from app.domain.handover import (
    INTERVIEW_KINDS,
    DocumentKind,
    HandoverDocument,
    HandoverTask,
    QuestionKind,
    Section,
    is_closing_answer,
    is_none_answer,
    section_for,
)
from app.infrastructure.ai.handover_fallback import ScriptedVoiceEditor

logger = logging.getLogger(__name__)

DEFAULT_DEMO_DIR = Path(__file__).resolve().parents[1] / "sources" / "sample_data" / "handover_demo"

# ── demo.json 읽기 ────────────────────────────────────────────────────────


class HandoverDemoLoader:
    """`HandoverDemoSource` 구현. 파일이 바뀌면 다시 읽는다. 없거나 깨졌으면 None."""

    def __init__(self, demo_dir: Path | None = None) -> None:
        self._dir = demo_dir or DEFAULT_DEMO_DIR
        self._cache: tuple[float, HandoverDemoPack] | None = None

    def load(self) -> HandoverDemoPack | None:
        path = self._dir / "demo.json"
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return None
        if self._cache is not None and self._cache[0] == mtime:
            return self._cache[1]
        try:
            pack = parse_pack(json.loads(path.read_text(encoding="utf-8")), self._dir)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("넘겨줘 시연 데이터를 읽지 못했어요(%s): %s", path, exc)
            return None
        self._cache = (mtime, pack)
        return pack


def _turns(raw: list[dict[str, Any]]) -> tuple[DemoTurn, ...]:
    return tuple(
        DemoTurn(transcript=str(t["transcript"]), prompt=t.get("prompt"), quote=t.get("quote"))
        for t in raw
    )


def _sentences(raw: list[dict[str, Any]]) -> tuple[DemoSentence, ...]:
    return tuple(
        DemoSentence(
            key=str(s["key"]),
            task=str(s["task"]),
            section=Section(s["section"]),
            text=str(s["text"]),
            basis=tuple(
                DemoBasis(question=str(b["question"]), turn=int(b["turn"]), quote=str(b["quote"]))
                for b in s.get("basis", [])
            ),
        )
        for s in raw
    )


def _read(folder: Path, name: str) -> bytes:
    path = folder / PurePath(name).name  # 이 폴더 밖은 읽지 않는다
    try:
        return path.read_bytes()
    except OSError:
        return b""


def parse_pack(raw: dict[str, Any], folder: Path) -> HandoverDemoPack:
    questions = []
    for q in raw.get("questions", []):
        anchor = q.get("anchor")
        questions.append(
            DemoQuestion(
                key=str(q["key"]),
                task=str(q["task"]),
                kind=QuestionKind(q["kind"]),
                day=int(q.get("day", 1)),
                prompt=str(q["prompt"]),
                anchor=DemoAnchor(
                    document=str(anchor["document"]),
                    page=int(anchor.get("page", 1)),
                    excerpt=str(anchor.get("excerpt", "")),
                )
                if anchor
                else None,
            )
        )
    return HandoverDemoPack(
        title=str(raw["title"]),
        owner_name=str(raw["owner_name"]),
        departure_in_days=int(raw["departure_in_days"]),
        questions_per_day=int(raw.get("questions_per_day", 4)),
        documents=tuple(
            DemoDocument(
                key=str(d["key"]),
                file=str(d["file"]),
                name=str(d.get("name") or d["file"]),
                kind=DocumentKind(d.get("kind", "other")),
                content=_read(folder, str(d["file"])),
            )
            for d in raw.get("documents", [])
        ),
        tasks=tuple(DemoTask(key=str(t["key"]), name=str(t["name"])) for t in raw.get("tasks", [])),
        questions=tuple(questions),
        answers=tuple(
            DemoAnswer(question=str(a["question"]), turns=_turns(a.get("turns", [])))
            for a in raw.get("answers", [])
        ),
        sentences=_sentences(raw.get("sentences", [])),
        live=tuple(
            DemoLive(
                question=str(x["question"]),
                turns=_turns(x.get("turns", [])),
                sentences=_sentences(x.get("sentences", [])),
            )
            for x in raw.get("live", [])
        ),
        successor=tuple(
            DemoSuccessor(
                ask=str(x.get("ask", "")),
                match=tuple(str(w) for w in x.get("match", [])),
                answer=str(x["answer"]),
                sentences=tuple(str(k) for k in x.get("sentences", [])),
            )
            for x in raw.get("successor", [])
        ),
        successor_forward_example=str(raw.get("successor_forward_example", "")),
    )


# ── 업무 뽑기 ─────────────────────────────────────────────────────────────


class ScriptedTaskExtractor:
    """올린 파일이 demo.json의 문서와 같으면(이름 또는 내용) 그 업무. 아니면 빈 목록."""

    def __init__(self, demo: HandoverDemoSource) -> None:
        self._demo = demo

    async def extract(self, documents: Sequence[UploadedDocument]) -> list[str]:
        pack = self._demo.load()
        if pack is None:
            return []
        for doc in documents:
            for known in pack.documents:
                same_name = doc.name in (known.name, known.file)
                same_bytes = bool(doc.content) and doc.content == known.content
                if same_name or same_bytes:
                    return [t.name for t in pack.tasks]
        return []


# ── 질문 만들기 ───────────────────────────────────────────────────────────

TEMPLATE_PROMPTS: dict[QuestionKind, str] = {
    QuestionKind.EXCEPTION: "{task} 업무에서 절차대로 하기 애매했던 경우가 있었나요?",
    QuestionKind.PEOPLE: "{task} 업무를 하면서 주로 어느 부서의 누구와 협의하세요?",
    QuestionKind.SCHEDULE: "{task} 업무에서 해마다 정해진 시기나 기한이 있는 일이 있나요?",
    QuestionKind.MISTAKE: "{task} 업무를 처음 맡은 사람이 자주 하는 실수는 무엇인가요?",
    QuestionKind.PRACTICE: "{task} 업무에서 지침과 실제로 하는 방식이 다른 부분이 있나요?",
}


class ScriptedQuestionWriter:
    """업무가 demo.json의 업무와 같으면 그 질문(day 그대로). 아니면 업무마다 다섯 유형의 틀 질문."""

    def __init__(self, demo: HandoverDemoSource) -> None:
        self._demo = demo

    async def write(
        self, tasks: Sequence[HandoverTask], documents: Sequence[HandoverDocument]
    ) -> list[HandoverQuestionDraft]:
        pack = self._demo.load()
        demo_tasks = {t.name: t.key for t in pack.tasks} if pack else {}
        matched = {demo_tasks[t.name]: t.id for t in tasks if t.name in demo_tasks}
        drafts: list[HandoverQuestionDraft] = []
        if pack is not None:
            drafts.extend(
                HandoverQuestionDraft(
                    task_id=matched[q.task],
                    kind=q.kind,
                    prompt=q.prompt,
                    anchor=_demo_anchor(pack, q, documents),
                    day=q.day,
                )
                for q in pack.questions
                if q.task in matched
            )
        for task in tasks:
            if task.name in demo_tasks:
                continue
            drafts.extend(
                HandoverQuestionDraft(
                    task_id=task.id, kind=kind, prompt=TEMPLATE_PROMPTS[kind].format(task=task.name)
                )
                for kind in INTERVIEW_KINDS
            )
        return drafts


def _demo_anchor(
    pack: HandoverDemoPack, question: DemoQuestion, documents: Sequence[HandoverDocument]
) -> AnchorDraft | None:
    if question.anchor is None:
        return None
    known = next((d for d in pack.documents if d.key == question.anchor.document), None)
    if known is None:
        return None
    doc = next((d for d in documents if d.name in (known.name, known.file)), None)
    if doc is None:
        return None
    return AnchorDraft(
        document_id=doc.id, page=question.anchor.page, excerpt=question.anchor.excerpt
    )


# ── 꼬리질문 ──────────────────────────────────────────────────────────────

# SPEC 6-2 표: 답에서 나오면 → 다시 묻는 것. 인용은 그 말 그대로.
FOLLOW_UP_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("보통은", "대체로", "그때그때"),
        "'{quote}'라고 하셨는데, 그렇지 않았던 때는 어떤 경우였고 그때는 무엇을 보고 판단하셨어요?",
    ),
    (("거기", "그분", "담당자한테"), "'{quote}'라고 하셨는데, 어느 부서의 어떤 직책인가요?"),
    (
        ("조심해야",),
        "'{quote}'라고 하셨는데, 그걸 놓쳐서 실제로 문제가 된 적이 있었나요?",
    ),
)
_TRIGGERS = tuple(word for words, _ in FOLLOW_UP_RULES for word in words)


class ScriptedInterviewFollowUp:
    """방금 한 답의 애매한 표현을 인용해 묻는다. 질문당 최대 2개, "없어요"류·트리거 없음이면 묻지 않는다.

    demo.json에 그 질문의 대본 꼬리질문이 있고, 트리거가 있고, 대본의 인용이 방금 답에 글자 그대로 있으면
    대본 문장을 쓴다.
    """

    def __init__(self, demo: HandoverDemoSource) -> None:
        self._demo = demo

    async def follow_up(self, request: InterviewRequest) -> HandoverFollowUpDraft | None:
        if not request.turns or len(request.turns) - 1 >= 2:
            return None
        last = request.turns[-1].transcript
        if is_none_answer(last):
            return None
        used = {t.quote for t in request.turns if t.quote}
        found = [(last.find(w), w) for w in _TRIGGERS if w in last and w not in used]
        if not found:
            return None
        scripted = self._scripted(request, last, used)
        if scripted is not None:
            return scripted
        _, quote = min(found)
        template = next(t for words, t in FOLLOW_UP_RULES if quote in words)
        return HandoverFollowUpDraft(prompt=template.format(quote=quote), quote=quote)

    def _scripted(
        self, request: InterviewRequest, last: str, used: set[str]
    ) -> HandoverFollowUpDraft | None:
        pack = self._demo.load()
        question = pack.question_by_prompt(request.question_prompt) if pack else None
        if pack is None or question is None:
            return None
        script = pack.scripted_turns(question.key)
        index = len(request.turns)  # 다음 턴의 순번
        if index >= len(script):
            return None
        turn = script[index]
        if not turn.prompt or not turn.quote or turn.quote not in last or turn.quote in used:
            return None
        return HandoverFollowUpDraft(prompt=turn.prompt, quote=turn.quote)


# ── 정리 ──────────────────────────────────────────────────────────────────


class ScriptedHandoverSummarizer:
    """대본 문장의 근거 인용이 방금 답에 있으면 그 문장. 아니면 답 원문을 그 유형의 칸에 그대로(`raw`).
    "없어요"류·내용 없이 맺는 답("그 정도예요")이면 빈 목록."""

    def __init__(self, demo: HandoverDemoSource) -> None:
        self._demo = demo

    async def summarize(self, request: InterviewRequest) -> list[SentenceDraft]:
        if not request.turns:
            return []
        index = len(request.turns) - 1
        text = request.turns[-1].transcript
        pack = self._demo.load()
        question = pack.question_by_prompt(request.question_prompt) if pack else None
        if pack is not None and question is not None:
            found = []
            for sentence in pack.all_sentences():
                mine = [b for b in sentence.basis if b.question == question.key]
                if not any(b.turn == index and b.quote in text for b in mine):
                    continue
                basis = tuple(BasisDraft(b.turn, b.quote) for b in mine if b.turn <= index)
                found.append(SentenceDraft(sentence.section, sentence.text, basis))
            if found:
                return found
        if is_none_answer(text) or is_closing_answer(text):
            return []  # "없어요"·"그 정도예요"류는 원문으로도 남기지 않는다
        return [
            SentenceDraft(section_for(request.kind), text, (BasisDraft(index, text),), raw=True)
        ]


# ── 후임자 답 ─────────────────────────────────────────────────────────────

_WORD = re.compile(r"[가-힣A-Za-z0-9]+")
_PARTICLES = tuple(
    sorted(
        (
            "에서는", "으로는", "에게서", "에서", "으로", "에게", "한테", "까지", "부터", "라고",
            "은", "는", "이", "가", "을", "를", "에", "의", "도", "만", "로", "와", "과", "요",
        ),
        key=len,
        reverse=True,
    )
)  # fmt: skip
MIN_OVERLAP = 2
# 묻는 말(언제·어디 …)은 겹침으로 세지 않는다
_QUESTION_WORDS = frozenset(
    {"언제", "어디", "어디랑", "누구", "누구랑", "누가", "어떻게", "무엇", "얼마", "어느", "어떤"}
)


def words(text: str) -> set[str]:
    """낱말(조사·끝의 "요"를 하나 뗀 것, 두 글자 이상)."""
    found = set()
    for raw in _WORD.findall(text):
        word = raw
        for particle in _PARTICLES:
            if raw.endswith(particle) and len(raw) - len(particle) >= 2:
                word = raw[: -len(particle)]
                break
        if len(word) >= 2:
            found.add(word)
    return found


class ScriptedSuccessorAnswerer:
    """대본의 match 낱말이 질문에 모두 있고 근거 문장이 지금 인수인계서에 있으면 대본 답.
    아니면 질문과 낱말이 2개 이상(질문 낱말의 절반 이상) 겹치는 문장을 그대로 답으로.
    없으면 None(넘긴다, 지어내지 않음)."""

    def __init__(self, demo: HandoverDemoSource) -> None:
        self._demo = demo

    async def answer(
        self, question: str, sentences: Sequence[DocumentSentence]
    ) -> SuccessorReply | None:
        pack = self._demo.load()
        if pack is not None:
            reply = _scripted_reply(pack, question, sentences)
            if reply is not None:
                return reply
        # 겹치는 낱말이 2개 이상이고 질문 낱말의 절반 이상이어야 한다(흔한 말 두어 개로 답하지 않게)
        asked = words(question) - _QUESTION_WORDS
        best: tuple[int, DocumentSentence] | None = None
        for sentence in sentences:
            overlap = len(asked & words(sentence.text))
            enough = overlap >= MIN_OVERLAP and 2 * overlap >= len(asked)
            if enough and (best is None or overlap > best[0]):
                best = (overlap, sentence)
        if best is None:
            return None
        return SuccessorReply(answer=best[1].text, sentence_ids=(best[1].id,))


def _scripted_reply(
    pack: HandoverDemoPack, question: str, sentences: Sequence[DocumentSentence]
) -> SuccessorReply | None:
    texts = {s.key: s.text for s in pack.all_sentences()}
    for entry in pack.successor:
        if not entry.match or not all(w in question for w in entry.match):
            continue
        ids = []
        for key in entry.sentences:
            target = texts.get(key)
            found = next(
                (
                    s
                    for s in sentences
                    if target is not None and target in (s.text, s.original_text)
                ),
                None,
            )
            if found is None:
                break
            ids.append(found.id)
        else:
            if ids:
                return SuccessorReply(answer=entry.answer, sentence_ids=tuple(ids))
    return None


def scripted_handover_ai(demo: HandoverDemoSource) -> HandoverAi:
    return HandoverAi(
        tasks=ScriptedTaskExtractor(demo),
        questions=ScriptedQuestionWriter(demo),
        follow_up=ScriptedInterviewFollowUp(demo),
        summarizer=ScriptedHandoverSummarizer(demo),
        successor=ScriptedSuccessorAnswerer(demo),
        voice_editor=ScriptedVoiceEditor(),
    )
