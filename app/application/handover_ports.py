"""넘겨줘 포트: 저장소, AI 다섯 개, 시연 데이터.

지금은 대본 대역(`infrastructure/ai/scripted_handover.py`)과 메모리 저장소(`infrastructure/handover_store.py`)가
붙어 있다. 실제 Claude 구현·파일 저장소는 같은 포트에 끼운다(조립은 `container.build_handover`).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

from app.application.ports import AudioClip, SpeechClip
from app.domain.handover import (
    DocumentBlock,
    DocumentKind,
    Handover,
    HandoverDocument,
    HandoverSentence,
    HandoverTask,
    QuestionKind,
    Section,
    VoiceEditSentenceDraft,
)

# ── 저장소 ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class StoredFile:
    """올린 문서·녹음의 바이트."""

    content: bytes
    filename: str
    content_type: str


class HandoverRepository(Protocol):
    """인수인계와 그 파일(문서·녹음 바이트). `version`으로 낙관적 잠금을 한다."""

    def add(self, handover: Handover) -> None: ...

    def get(self, handover_id: str) -> Handover:
        """없으면 `HandoverNotFoundError`."""
        ...

    def save(self, handover: Handover) -> None: ...

    def remove(self, handover_id: str) -> None: ...

    def find_demo_seed(self) -> Handover | None: ...

    def put_file(self, key: str, file: StoredFile) -> None: ...

    def get_file(self, key: str) -> StoredFile | None: ...


# ── 문서 쪽 그림 ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ConvertedDocument:
    """문서 하나를 쪽 그림으로 바꾼 결과. 쪽 수 = `len(page_texts)`."""

    page_texts: tuple[str, ...]  # 쪽마다 글자(1쪽이 [0])
    blocks: tuple[DocumentBlock, ...] = ()  # 모든 쪽의 글 블록(상자는 0~1 비율)

    @property
    def pages(self) -> int:
        return len(self.page_texts)


class DocumentPages(Protocol):
    """문서 바이트 → 쪽 글자·글 블록. 쪽 그림은 `key`로 보관소에 두고 `image`로 꺼낸다.

    깨진 파일·지원 안 하는 형식·변환기 없음이면 `convert`가 None을 돌려준다(예외를 내지 않는다).
    """

    async def convert(self, key: str, name: str, content: bytes) -> ConvertedDocument | None: ...

    def image(self, key: str, page: int, width: int | None = None) -> bytes | None:
        """`page`는 1부터. 없으면 None."""
        ...


# ── AI ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class UploadedDocument:
    name: str
    kind: DocumentKind
    content: bytes
    # 쪽마다 글자(쪽 그림 변환이 채운 `HandoverDocument.page_texts`). 업무 뽑기가 읽는다
    page_texts: tuple[str, ...] = ()


class TaskExtractor(Protocol):
    """올린 문서 → 업무 이름 목록(중요도 순). 못 뽑으면 빈 목록."""

    async def extract(self, documents: Sequence[UploadedDocument]) -> list[str]: ...


@dataclass(frozen=True, slots=True)
class AnchorDraft:
    document_id: str
    page: int
    excerpt: str  # 그 문서(page 쪽)에 글자 그대로 있는 문장


@dataclass(frozen=True, slots=True)
class HandoverQuestionDraft:
    task_id: str
    kind: QuestionKind
    prompt: str
    anchor: AnchorDraft | None = None
    day: int | None = None  # 정해진 인터뷰 날(1부터). 모든 질문에 있을 때만 그대로 쓴다


class HandoverQuestionWriter(Protocol):
    """업무·문서 → 질문들. 업무마다 다섯 유형, 중요도가 높은 업무부터."""

    async def write(
        self, tasks: Sequence[HandoverTask], documents: Sequence[HandoverDocument]
    ) -> list[HandoverQuestionDraft]: ...


@dataclass(frozen=True, slots=True)
class InterviewTurn:
    prompt: str
    quote: str | None
    transcript: str


@dataclass(frozen=True, slots=True)
class InterviewRequest:
    """한 질문의 지금까지 답한 턴들(마지막 = 방금 답한 턴)."""

    task_name: str
    kind: QuestionKind
    question_prompt: str
    turns: tuple[InterviewTurn, ...]
    anchor_excerpt: str = ""  # 본 질문이 짚은 문서 문장(없으면 빈 글)
    anchor_page_text: str = ""  # 그 문장이 있는 쪽의 글자 전체(쪽 그림 변환 전이면 빈 글)
    # 같은 업무의 다른 질문에서 이미 들은 답들(SPEC 6-2 "이미 답한 것은 다시 묻지 않는다", 근거 검사 대조용)
    earlier_answers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class HandoverFollowUpDraft:
    prompt: str
    quote: str  # 직전 답에 글자 그대로 있어야 한다(유스케이스가 다시 확인한다)


class InterviewFollowUp(Protocol):
    """질문·직전 답들 → 꼬리질문 하나, 더 물을 게 없으면 None."""

    async def follow_up(self, request: InterviewRequest) -> HandoverFollowUpDraft | None: ...


@dataclass(frozen=True, slots=True)
class BasisDraft:
    turn: int  # 그 질문의 턴 순번(0부터)
    quote: str  # 그 턴 답에 글자 그대로 있는 구절


@dataclass(frozen=True, slots=True)
class SentenceDraft:
    section: Section
    text: str
    basis: tuple[BasisDraft, ...]
    raw: bool = False  # 답 원문을 그대로 넣은 문장("정리 안 됨")


class HandoverSummarizer(Protocol):
    """방금 한 답 → 그 업무의 새 문장들. 마지막 턴이 방금 답한 턴이다."""

    async def summarize(self, request: InterviewRequest) -> list[SentenceDraft]: ...


@dataclass(frozen=True, slots=True)
class DocumentSentence:
    id: str
    task_name: str
    section: Section
    text: str
    original_text: str | None = None


@dataclass(frozen=True, slots=True)
class SuccessorReply:
    answer: str
    sentence_ids: tuple[str, ...]


class SuccessorAnswerer(Protocol):
    """후임자 질문·인수인계서 문장들 → 답과 근거 문장. 근거가 없으면 None(넘긴다)."""

    async def answer(
        self, question: str, sentences: Sequence[DocumentSentence]
    ) -> SuccessorReply | None: ...


class HandoverVoiceEditor(Protocol):
    """말로 고치기: 선택 문장·받아쓰기 → 고친 문장 목록. 판단할 수 없으면 None."""

    async def rewrite(
        self,
        task_name: str,
        sentences: list[HandoverSentence],
        answer_transcripts: list[str],
        instruction: str,
    ) -> list[VoiceEditSentenceDraft] | None: ...


@dataclass(frozen=True, slots=True)
class HandoverAi:
    tasks: TaskExtractor
    questions: HandoverQuestionWriter
    follow_up: InterviewFollowUp
    summarizer: HandoverSummarizer
    successor: SuccessorAnswerer
    voice_editor: HandoverVoiceEditor | None = None


# ── 음성 ──────────────────────────────────────────────────────────────────


class AnswerTranscriber(Protocol):
    """녹음 답을 받아쓴다(`OpenAISpeechTranscriber.transcribe_audio`). 용어 힌트는 낱말 목록으로만 준다
    (자유 글 prompt 금지 — CLAUDE.md "음성"). 실패·시간 초과는 `TranscriptionError`, 침묵이면 빈 글."""

    async def transcribe_audio(
        self, audio: AudioClip, terms: Sequence[str], duration_sec: float | None
    ) -> str: ...


class QuestionVoice(Protocol):
    """질문 읽어 주기(`QuestionSpeech`와 같은 보관소). 같은 문장은 한 번만 만들고, 못 만들면 None."""

    async def clip(self, text: str) -> SpeechClip | None: ...

    def warm(self, texts: Iterable[str]) -> None:
        """뒤에서 미리 만들어 둔다(기다리지 않는다)."""


# ── 시연 데이터(demo.json) ────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class DemoDocument:
    key: str
    file: str
    name: str
    kind: DocumentKind
    content: bytes = b""


@dataclass(frozen=True, slots=True)
class DemoTask:
    key: str
    name: str


@dataclass(frozen=True, slots=True)
class DemoAnchor:
    document: str
    page: int
    excerpt: str


@dataclass(frozen=True, slots=True)
class DemoQuestion:
    key: str
    task: str
    kind: QuestionKind
    day: int
    prompt: str
    anchor: DemoAnchor | None = None


@dataclass(frozen=True, slots=True)
class DemoTurn:
    transcript: str
    prompt: str | None = None
    quote: str | None = None


@dataclass(frozen=True, slots=True)
class DemoAnswer:
    question: str
    turns: tuple[DemoTurn, ...]


@dataclass(frozen=True, slots=True)
class DemoBasis:
    question: str
    turn: int
    quote: str


@dataclass(frozen=True, slots=True)
class DemoSentence:
    key: str
    task: str
    section: Section
    text: str
    basis: tuple[DemoBasis, ...]


@dataclass(frozen=True, slots=True)
class DemoLive:
    question: str
    turns: tuple[DemoTurn, ...]
    sentences: tuple[DemoSentence, ...]


@dataclass(frozen=True, slots=True)
class DemoSuccessor:
    ask: str
    match: tuple[str, ...]
    answer: str
    sentences: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HandoverDemoPack:
    title: str
    owner_name: str
    departure_in_days: int
    questions_per_day: int
    documents: tuple[DemoDocument, ...] = ()
    tasks: tuple[DemoTask, ...] = ()
    questions: tuple[DemoQuestion, ...] = ()
    answers: tuple[DemoAnswer, ...] = ()
    sentences: tuple[DemoSentence, ...] = ()
    live: tuple[DemoLive, ...] = ()
    successor: tuple[DemoSuccessor, ...] = ()
    successor_forward_example: str = ""

    def question_by_prompt(self, prompt: str) -> DemoQuestion | None:
        return next((q for q in self.questions if q.prompt == prompt), None)

    def scripted_turns(self, question_key: str) -> tuple[DemoTurn, ...]:
        """그 질문의 대본 턴(live가 먼저, 없으면 미리 답해 둔 answers)."""
        for live in self.live:
            if live.question == question_key:
                return live.turns
        for answer in self.answers:
            if answer.question == question_key:
                return answer.turns
        return ()

    def all_sentences(self) -> tuple[DemoSentence, ...]:
        return self.sentences + tuple(s for live in self.live for s in live.sentences)


class HandoverDemoSource(Protocol):
    """시연 데이터. 파일이 없으면 None."""

    def load(self) -> HandoverDemoPack | None: ...


# ── HWPX 내보내기 ─────────────────────────────────────────────────────────


class HandoverExporter(Protocol):
    """블록 목록 → HWPX 바이트. 엔진 없으면 `ExportUnavailableError`, 실패·타임아웃이면 `ExportFailedError`."""

    async def export_hwpx(self, blocks: list[dict[str, object]]) -> bytes: ...
