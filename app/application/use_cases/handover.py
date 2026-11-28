"""넘겨줘 유스케이스: 만들기 → 계획 → 시작 → 오늘의 질문·답하기 → 인수인계서·고치기 → 승인 → 후임자.

토큰 확인도 여기서 한다(전임자 경로·후임자 경로, API.md §8-1). 오늘 날짜는 주입한 시계에서
기관 현지 날짜(Asia/Seoul)로 읽고, 인수인계마다 시연용으로 넘긴 날 수를 더한다.
AI는 포트(`HandoverAi`) 뒤에 있다. AI가 낸 꼬리질문의 인용과 문장의 근거 인용은 여기서 다시
답 원문과 대조한다(직전 답·근거 답에 글자 그대로 있어야 한다). 꼬리질문·정리 문장·후임자 답의
사실(숫자·날짜·부서명·직책·사람)도 여기서 마지막으로 근거와 대조한다(`app.domain.grounding`).
녹음 답은 서버 음성 인식(`AnswerTranscriber`)이 기준이고, 실패하면 브라우저 받아쓰기로 이어 간다.
질문 읽어 주기는 같은 문장을 한 번만 만드는 보관소(`QuestionVoice`)를 쓴다(API.md §8-4).
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import PurePath

from app.application.errors import (
    AudioNotFoundError,
    InvalidAnswerInputError,
    PageNotFoundError,
    SourceUnavailableError,
    SpeechNotAvailableError,
    TranscriptionError,
)
from app.application.handover_ports import (
    AnswerTranscriber,
    BasisDraft,
    DocumentPages,
    DocumentSentence,
    HandoverAi,
    HandoverDemoPack,
    HandoverDemoSource,
    HandoverExporter,
    HandoverFollowUpDraft,
    HandoverQuestionDraft,
    HandoverRepository,
    InterviewRequest,
    InterviewTurn,
    QuestionVoice,
    SentenceDraft,
    StoredFile,
    SuccessorReply,
    UploadedDocument,
)
from app.application.ports import AudioClip, Clock, IdGenerator, SpeechClip, TokenGenerator
from app.domain.errors import EmptyAnswerError, TurnNotAnswerableError
from app.domain.glossary import strip_korean_particle
from app.domain.grounding import (
    handover_follow_up_problems,
    handover_sentence_problems,
    successor_answer_problems,
)
from app.domain.handover import (
    DEFAULT_PER_DAY,
    MAX_TITLE_LENGTH,
    NONE_SENTENCE,
    AlreadyStartedError,
    AskStatus,
    DemoOnlyError,
    DocumentChanges,
    DocumentKind,
    DocumentStatus,
    ExportUnavailableError,
    Handover,
    HandoverAnswer,
    HandoverDocument,
    HandoverForbiddenError,
    HandoverQuestion,
    HandoverSentence,
    HandoverTask,
    HandoverUnauthorizedError,
    InvalidHandoverError,
    MovedReadOnlyError,
    NotApprovedYetError,
    NoTasksError,
    Phase,
    ProposalStaleError,
    QuestionAnchor,
    QuestionKind,
    QuestionStatus,
    Role,
    Section,
    SentenceBasis,
    SentenceNotFoundError,
    SuccessorAsk,
    TaskSource,
    TasksStatus,
    Turn,
    TurnKind,
    VoiceEditProposal,
    VoiceEditSentenceDraft,
    check_departure,
    handover_to_blocks,
    is_closing_answer,
    is_none_answer,
    section_for,
)
from app.domain.privacy import mask_text

KST = timezone(timedelta(hours=9))  # 기관 현지 날짜. 한국은 일광 절약 시간이 없다
_SEED_LOCK = "\0demo-seed"  # 인수인계 id와 겹치지 않는 잠금 이름
_WORD = re.compile(r"[가-힣A-Za-z0-9]{2,}")
# 서버 음성 인식의 바깥 시간 제한 = 어댑터 자체 제한(NEOMGYEOJWO_STT_TIMEOUT_SEC) + 여유.
# 어댑터가 먼저 끊어야 사용량 장부에 실패가 남는다. 이 여유는 어댑터가 멈췄을 때만 쓰인다.
STT_GRACE_SEC = 2.0

logger = logging.getLogger(__name__)


# ── 명령·결과 ─────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class NewDocument:
    name: str
    kind: DocumentKind
    content: bytes
    content_type: str


@dataclass(frozen=True, slots=True)
class CreateHandoverCommand:
    title: str
    owner_name: str
    departure_date: date
    documents: tuple[NewDocument, ...] = ()
    task_names: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AnswerCommand:
    handover_id: str
    question_id: str
    turn_id: str
    token: str | None
    transcript: str | None = None
    audio: StoredFile | None = None
    device_transcript: str | None = None
    duration_sec: float | None = None
    client_attempt_id: str | None = None


@dataclass(frozen=True, slots=True)
class AnswerResult:
    handover: Handover
    question: HandoverQuestion
    answer: HandoverAnswer
    next_turn: Turn | None


@dataclass(frozen=True, slots=True)
class VoiceEditCommand:
    handover_id: str
    token: str | None
    sentence_ids: list[str]
    audio: StoredFile | None = None
    device_transcript: str | None = None
    duration_sec: float | None = None
    client_attempt_id: str | None = None


@dataclass(frozen=True, slots=True)
class VoiceEditApplyResult:
    document_changes: DocumentChanges
    sentences: list[HandoverSentence]


@dataclass(frozen=True, slots=True)
class AskResult:
    ask: SuccessorAsk
    basis: tuple[SentenceBasis, ...]


@dataclass(frozen=True, slots=True)
class AskedItem:
    ask: SuccessorAsk
    answered: bool


@dataclass(frozen=True, slots=True)
class SeedResult:
    handover: Handover
    created: bool


# ── 서비스 ────────────────────────────────────────────────────────────────


class HandoverService:
    def __init__(
        self,
        *,
        repository: HandoverRepository,
        ai: HandoverAi,
        demo: HandoverDemoSource,
        clock: Clock,
        ids: IdGenerator,
        tokens: TokenGenerator,
        pages: DocumentPages | None = None,
        transcriber: AnswerTranscriber | None = None,
        voice: QuestionVoice | None = None,
        stt_timeout_sec: float = 8.0,
        exporter: HandoverExporter | None = None,
    ) -> None:
        self._repo = repository
        self._pages = pages  # 문서 → 쪽 그림·쪽 글자. None이면 바꾸지 않는다(pages 0, ready)
        self._ai = ai
        self._demo = demo
        self._clock = clock
        self._ids = ids
        self._tokens = tokens
        self._locks: dict[str, asyncio.Lock] = {}
        self._transcriber = transcriber  # None: 서버 음성 인식 없음 → 브라우저 받아쓰기만
        self._voice = voice  # None: 읽어 주기 없음 → 늘 404
        self._stt_timeout_sec = stt_timeout_sec
        self._exporter = exporter  # None: HWPX 내보내기 없음 → ExportUnavailableError

    # ── 날짜·불러오기·토큰 ──
    def real_today(self) -> date:
        return self._clock.now().astimezone(KST).date()

    def today(self, handover: Handover) -> date:
        return handover.today(self.real_today())

    def _lock(self, handover_id: str) -> asyncio.Lock:
        return self._locks.setdefault(handover_id, asyncio.Lock())

    def _load(self, handover_id: str) -> Handover:
        """불러오면서, 지난날 답하지 않은 질문을 오늘 몫 앞으로 민다."""
        handover = self._repo.get(handover_id)
        if handover.roll_over(self.today(handover)):
            self._repo.save(handover)
        return handover

    def _role(self, handover_id: str, token: str | None) -> tuple[Handover, Role]:
        if not token:
            raise HandoverUnauthorizedError("토큰이 없습니다")
        handover = self._load(handover_id)
        role = handover.role_for(token)
        if role is None:
            raise HandoverForbiddenError("이 인수인계의 토큰이 아닙니다")
        return handover, role

    def owner(self, handover_id: str, token: str | None) -> Handover:
        """전임자 경로: 전임자 토큰만."""
        handover, role = self._role(handover_id, token)
        if role is not Role.OWNER:
            raise HandoverForbiddenError("후임자 토큰으로는 열 수 없어요")
        return handover

    def _writable(self, handover: Handover) -> None:
        """발령 뒤(moved) 전임자는 읽기만(§8-2)."""
        if handover.phase(self.today(handover)) is Phase.MOVED:
            raise MovedReadOnlyError("발령 뒤에는 인수인계서를 바꿀 수 없어요")

    def successor(self, handover_id: str, token: str | None) -> Handover:
        """후임자 경로: 후임자 또는 전임자 토큰, 승인 뒤에만."""
        handover, _ = self._role(handover_id, token)
        if not handover.approved:
            raise NotApprovedYetError("아직 전임자가 확인 중이에요")
        return handover

    # ── 시작 설정 ──
    async def create(self, command: CreateHandoverCommand) -> Handover:
        title = command.title.strip()
        owner_name = command.owner_name.strip()
        if not title or len(title) > MAX_TITLE_LENGTH:
            raise InvalidHandoverError(f"자리 이름은 1~{MAX_TITLE_LENGTH}자로 적어 주세요.")
        if not owner_name:
            raise InvalidHandoverError("전임자 이름을 적어 주세요.")
        check_departure(command.departure_date, self.real_today())
        names = _clean_names(command.task_names)
        if not command.documents and not names:
            raise InvalidHandoverError("업무 문서를 올리거나 업무 이름을 적어 주세요.")
        handover = Handover(
            id=self._ids.new_id(),
            title=title,
            owner_name=owner_name,
            departure_date=command.departure_date,
            created_at=self._clock.now(),
            owner_token=self._tokens.new_token(),
            successor_token=self._tokens.new_token(),
        )
        await self._add_documents(
            handover, [(d.name, d.kind, d.content, d.content_type) for d in command.documents]
        )
        source = TaskSource.MANUAL
        if not names:
            uploaded = [
                UploadedDocument(d.name, d.kind, d.content, tuple(stored.page_texts))
                for d, stored in zip(command.documents, handover.documents, strict=True)
            ]
            names = _clean_names(await self._ai.tasks.extract(uploaded))
            source = TaskSource.DOCUMENT
        handover.tasks = [
            HandoverTask(id=handover.new_id("t"), name=name, order=i, source=source)
            for i, name in enumerate(names, start=1)
        ]
        handover.tasks_status = TasksStatus.READY if handover.tasks else TasksStatus.FAILED
        self._repo.add(handover)
        return handover

    async def _add_documents(
        self, handover: Handover, files: Sequence[tuple[str, DocumentKind, bytes, str]]
    ) -> list[HandoverDocument]:
        """문서를 넣고 쪽 그림으로 바꾼다(문서끼리 함께). 못 바꾼 문서만 failed로 두고 나머지는 계속한다."""
        docs = []
        for name, kind, content, content_type in files:
            doc_id = handover.new_id("d")
            doc = HandoverDocument(
                id=doc_id,
                key=f"{handover.id}/documents/{doc_id}",
                name=name,
                kind=kind,
                content_type=content_type,
            )
            self._repo.put_file(doc.key, StoredFile(content, name, content_type))
            handover.documents.append(doc)
            docs.append(doc)
        if self._pages is not None and docs:
            pages = self._pages
            results = await asyncio.gather(
                *(
                    pages.convert(doc.key, doc.name, f[2])
                    for doc, f in zip(docs, files, strict=True)
                )
            )
            for doc, converted in zip(docs, results, strict=True):
                if converted is None or converted.pages == 0:
                    doc.status = DocumentStatus.FAILED
                    continue
                doc.status = DocumentStatus.READY
                doc.pages = converted.pages
                doc.page_texts = list(converted.page_texts)
                doc.blocks = list(converted.blocks)
        return docs

    def page_image(
        self,
        handover_id: str,
        token: str | None,
        document_id: str,
        page: int,
        width: int | None = None,
    ) -> bytes:
        """문서 쪽 그림: 전임자는 언제나, 후임자는 승인 뒤. 없는 문서·쪽·변환 실패 문서는 404."""
        handover, role = self._role(handover_id, token)
        if role is Role.SUCCESSOR and not handover.approved:
            raise NotApprovedYetError("아직 전임자가 확인 중이에요")
        doc = next((d for d in handover.documents if d.id == document_id), None)
        if doc is None or doc.status is not DocumentStatus.READY or not 1 <= page <= doc.pages:
            raise PageNotFoundError(f"문서 {document_id}에 {page}쪽이 없습니다")
        png = self._pages.image(doc.key, page, width) if self._pages is not None else None
        if png is None:
            raise PageNotFoundError(f"문서 {document_id} {page}쪽 그림이 보관소에 없습니다")
        return png

    def set_tasks(
        self,
        handover_id: str,
        token: str | None,
        entries: list[tuple[str | None, str]],
    ) -> Handover:
        handover = self.owner(handover_id, token)
        handover.set_tasks(entries)
        self._repo.save(handover)
        return handover

    def skip(
        self,
        handover_id: str,
        token: str | None,
        question_id: str,
        reason: str,
    ) -> HandoverQuestion:
        handover = self.owner(handover_id, token)
        self._writable(handover)
        today = self.today(handover)
        question = handover.skip(question_id, reason, today)
        if reason == "not_applicable":
            turn = question.turns[0] if question.turns else None
            if turn is not None:
                answer = HandoverAnswer(
                    id=handover.new_id("a"),
                    question_id=question.id,
                    turn_id=turn.id,
                    transcript="해당 없음",
                    answered_at=self._clock.now(),
                )
                handover.answers.append(answer)
                turn.transcript = "해당 없음"
                turn.answer_id = answer.id
                turn_index = question.turn_index(turn.id)
                drafts = [
                    SentenceDraft(
                        section_for(question.kind),
                        NONE_SENTENCE,
                        (BasisDraft(turn_index, "해당 없음"),),
                    )
                ]
                _apply_sentences(handover, question, turn_index, drafts, today)
        self._repo.save(handover)
        return question

    def change_plan(self, handover_id: str, token: str | None, per_day: int) -> Handover:
        handover = self.owner(handover_id, token)
        self._writable(handover)
        handover.change_plan(per_day, self.today(handover))
        self._repo.save(handover)
        return handover

    async def start(self, handover_id: str, token: str | None) -> Handover:
        async with self._lock(handover_id):
            handover = self.owner(handover_id, token)
            if handover.started_on is not None:
                raise AlreadyStartedError("이미 인터뷰를 시작했어요.")
            if not handover.tasks:
                raise NoTasksError("업무가 없어요.")
            drafts = await self._ai.questions.write(handover.ordered_tasks(), handover.documents)
            today = self.today(handover)
            questions = _questions_from_drafts(handover, drafts, today)
            handover.start(questions, today)
            self._repo.save(handover)
            if self._voice is not None:  # 오늘 몫 질문을 읽어 줄 소리를 미리 만든다
                self._voice.warm([q.prompt for q in handover.questions_on(today)])
            return handover

    # ── 오늘의 질문 ──
    def today_questions(
        self, handover_id: str, token: str | None
    ) -> tuple[Handover, list[HandoverQuestion]]:
        handover = self.owner(handover_id, token)
        return handover, handover.questions_on(self.today(handover))

    async def answer(self, command: AnswerCommand) -> AnswerResult:
        async with self._lock(command.handover_id):
            handover = self.owner(command.handover_id, command.token)
            self._writable(handover)
            question = handover.question(command.question_id)
            turn = question.turn(command.turn_id)
            if command.client_attempt_id:
                prior = next(
                    (
                        a
                        for a in handover.answers
                        if a.turn_id == turn.id
                        and a.question_id == question.id
                        and a.client_attempt_id == command.client_attempt_id
                    ),
                    None,
                )
                if prior is not None:
                    return self._answer_result(handover, question, prior)
            if turn.answered or turn is not question.turns[-1] or not question.is_open:
                raise TurnNotAnswerableError("이미 답한 차례예요. 화면을 새로고침해 주세요.")
            text = await self._answer_text(handover, question, command)
            mask = mask_text(text)
            text = mask.text  # 이후 저장·AI 호출·근거 검사는 모두 가린 글로(SPEC 6-4)
            today = self.today(handover)
            answer = HandoverAnswer(
                id=handover.new_id("a"),
                question_id=question.id,
                turn_id=turn.id,
                transcript=text,
                client_attempt_id=command.client_attempt_id,
                answered_at=self._clock.now(),
                masked=mask.masked,
                pii_check=mask.pii_check,
            )
            if command.audio is not None:
                answer.has_audio = True
                answer.audio_key = f"{handover.id}/audio/{answer.id}"
                if command.duration_sec is not None:
                    answer.duration_ms = round(command.duration_sec * 1000)
                self._repo.put_file(answer.audio_key, command.audio)
            turn.transcript = text
            turn.answer_id = answer.id
            handover.answers.append(answer)

            request = _interview_request(handover, question)
            turn_index = question.turn_index(turn.id)
            none_answer = is_none_answer(text)
            # 내용 없이 맺는 답("그 정도예요", "그때그때 달라요"): 문장은 남기지 않는다. 본 질문이면
            # 사례를 물을 꼬리질문은 내고, 꼬리질문의 답이면 그 질문을 끝낸다(원칙 7).
            closing_answer = not none_answer and is_closing_answer(text)
            ends_question = none_answer or (closing_answer and turn_index > 0)
            draft, summary_result = await self._follow_up_and_summary(
                request,
                ask_follow_up=question.can_follow_up() and not ends_question,
                summarize=not (none_answer or closing_answer),
            )
            follow: Turn | None = None
            if (
                draft is not None
                and draft.quote
                and draft.quote in text
                and not _follow_up_problems(request, draft.prompt, draft.quote)
            ):
                follow = question.add_follow_up(draft.prompt, draft.quote)
                if self._voice is not None:
                    self._voice.warm([follow.prompt])
            if follow is None:
                question.status = QuestionStatus.ANSWERED

            if none_answer:
                # "없어요"류: 본 질문이면 그 칸에 "없음(전임자 답)"을 근거와 함께 남긴다(SPEC 7).
                # 꼬리질문의 답이면 본 질문의 답이 이미 그 칸을 채웠으니 아무것도 남기지 않는다.
                drafts = (
                    [
                        SentenceDraft(
                            section_for(question.kind),
                            NONE_SENTENCE,
                            (BasisDraft(turn_index, text),),
                        )
                    ]
                    if turn_index == 0
                    else []
                )
            else:
                drafts = summary_result or []
            answer.changes = _apply_sentences(handover, question, turn_index, drafts, today)
            # reask 질문이면 원래 문장의 text·basis를 새 답으로 갱신한다
            if question.reask_of is not None:
                _revise_original_sentence(handover, question, answer.changes)
            self._repo.save(handover)
            return self._answer_result(handover, question, answer)

    async def _follow_up_and_summary(
        self, request: InterviewRequest, *, ask_follow_up: bool, summarize: bool
    ) -> tuple[HandoverFollowUpDraft | None, list[SentenceDraft] | None]:
        """꼬리질문과 정리를 동시에 부른다. 서로의 결과가 필요 없어서, 차례로 부르면 두 시간의 합만큼 기다린다.

        둘 다 같은 `request`(방금 답까지)를 본다. 꼬리질문이 실패하면 꼬리질문 없이 넘어가고, 정리가
        실패하면 지금처럼 오류로 올린다(두 포트 모두 감싸기에서 시간 초과·실패를 먼저 대역으로 넘긴다).
        """
        follow_result, summary_result = await asyncio.gather(
            self._ai.follow_up.follow_up(request) if ask_follow_up else _none(),
            self._ai.summarizer.summarize(request) if summarize else _none(),
            return_exceptions=True,
        )
        if isinstance(summary_result, BaseException):
            raise summary_result
        if isinstance(follow_result, BaseException):
            logger.warning("넘겨줘 꼬리질문 실패, 꼬리질문 없이 넘어감: %r", follow_result)
            follow_result = None
        return follow_result, summary_result

    def _answer_result(
        self, handover: Handover, question: HandoverQuestion, answer: HandoverAnswer
    ) -> AnswerResult:
        index = question.turn_index(answer.turn_id)
        next_turn = question.turns[index + 1] if index + 1 < len(question.turns) else None
        return AnswerResult(
            handover=handover, question=question, answer=answer, next_turn=next_turn
        )

    async def _answer_text(
        self, handover: Handover, question: HandoverQuestion, command: AnswerCommand
    ) -> str:
        """답 글자. 타자 답이 먼저, 녹음이면 서버 인식 → (실패·시간 초과) 브라우저 받아쓰기 → 503.

        침묵·빈 인식은 브라우저 받아쓰기가 있어도 422다(브라우저가 주운 소리가 읽어 준 질문일 수 있다).
        """
        if command.transcript is not None and command.transcript.strip():
            return command.transcript.strip()
        if command.audio is None:
            raise EmptyAnswerError("답이 비어 있습니다")
        if command.duration_sec is None:
            raise InvalidAnswerInputError("녹음 길이(duration_sec)가 필요해요.")
        device = (command.device_transcript or "").strip()
        if self._transcriber is None:
            if command.device_transcript is None:
                raise TranscriptionError("서버 음성 인식이 없어 브라우저 받아쓰기가 필요합니다")
            if device:
                return device
            raise EmptyAnswerError("답이 비어 있습니다")
        audio = command.audio
        try:
            heard = await asyncio.wait_for(
                self._transcriber.transcribe_audio(
                    AudioClip(audio.content, audio.filename, audio.content_type),
                    _keywords(handover, question),
                    command.duration_sec,
                ),
                timeout=self._stt_timeout_sec + STT_GRACE_SEC,
            )
        except (TranscriptionError, TimeoutError) as exc:
            if not device:
                raise TranscriptionError(
                    "말한 내용을 받아쓰지 못했어요. 다시 보내 주세요."
                ) from exc
            logger.warning("넘겨줘 음성 인식 실패 → 기기 받아쓰기로 대신합니다(%d자)", len(device))
            return device
        text = " ".join(heard.split())
        if not text:
            raise EmptyAnswerError("답변에서 인식된 내용이 없습니다")
        return text

    async def speech(
        self, handover_id: str, token: str | None, question_id: str, turn_id: str
    ) -> SpeechClip:
        """질문 읽어 주기. 꺼짐·실패·아직 차례가 아닌 질문은 `SpeechNotAvailableError`(화면은 글로 진행)."""
        handover = self.owner(handover_id, token)
        question = handover.question(question_id)
        turn = question.turn(turn_id)
        if question.scheduled_date is None or question.scheduled_date > self.today(handover):
            raise SpeechNotAvailableError("아직 차례가 오지 않은 질문입니다")
        clip = await self._voice.clip(turn.prompt) if self._voice is not None else None
        if clip is None:
            raise SpeechNotAvailableError("읽어 줄 소리를 준비하지 못했습니다")
        return clip

    # ── 인수인계서 ──
    def document(self, handover_id: str, token: str | None) -> Handover:
        return self.owner(handover_id, token)

    def edit_sentence(
        self, handover_id: str, token: str | None, sentence_id: str, text: str
    ) -> HandoverSentence | None:
        """직접 고치기. 빈 글이면 그 문장을 지우고 None."""
        handover = self.owner(handover_id, token)
        self._writable(handover)
        sentence = handover.sentence(sentence_id)
        cleaned = text.strip()
        if not cleaned:
            handover.remove_sentence(sentence_id)
            self._repo.save(handover)
            return None
        sentence.edit(cleaned, approved=handover.approved)
        self._repo.save(handover)
        return sentence

    async def reask(
        self,
        handover_id: str,
        token: str | None,
        sentence_id: str,
        note: str,
    ) -> HandoverQuestion:
        """문장을 다시 묻게 한다. AI가 꼬리질문을 만들어 오늘 몫 맨 앞에 넣는다."""
        handover = self.owner(handover_id, token)
        self._writable(handover)
        sentence = handover.sentence(sentence_id)
        today = self.today(handover)
        # 같은 문장에 이미 열린 reask 질문이 있으면 그 질문을 돌려준다
        existing = next(
            (q for q in handover.questions if q.reask_of == sentence_id and q.is_open), None
        )
        if existing is not None:
            return existing
        # 그 문장의 근거 답 중 첫 번째로 InterviewRequest를 구성
        basis = sentence.basis[0] if sentence.basis else None
        if basis is not None:
            basis_question = next(
                (q for q in handover.questions if q.id == basis.question_id), None
            )
        else:
            basis_question = None
        head = sentence.text if len(sentence.text) <= 30 else sentence.text[:30] + "…"
        note_suffix = f" ({note.strip()})" if note.strip() else ""
        fallback_prompt = f"'{head}'에 대해 조금 더 구체적으로 들려주실 수 있을까요?{note_suffix}"
        if basis_question is None:
            prompt = fallback_prompt
            quote = ""
        else:
            task = handover.task(basis_question.task_id)
            request = InterviewRequest(
                task_name=task.name if task else "",
                kind=basis_question.kind,
                question_prompt=basis_question.prompt,
                turns=tuple(
                    InterviewTurn(prompt=t.prompt, quote=t.quote, transcript=t.transcript)
                    for t in basis_question.turns
                    if t.transcript is not None
                ),
                anchor_excerpt=basis_question.anchor.excerpt if basis_question.anchor else "",
                anchor_page_text=_anchor_page_text(handover, basis_question),
            )
            draft = await self._ai.follow_up.follow_up(request)
            if (
                draft is not None
                and draft.quote
                and not _follow_up_problems(request, draft.prompt, draft.quote)
            ):
                prompt = draft.prompt
                quote = draft.quote
            else:
                prompt = fallback_prompt
                quote = ""
        question = _new_question(
            handover,
            task_id=sentence.task_id,
            kind=QuestionKind.REASK,
            prompt=prompt,
            anchor=None,
        )
        question.reask_of = sentence_id
        if quote:
            question.turns[0].quote = quote
        handover.put_first_today(question, today)
        self._repo.save(handover)
        if self._voice is not None:
            self._voice.warm([question.prompt])
        return question

    def audio(self, handover_id: str, token: str | None, answer_id: str) -> StoredFile:
        """녹음 듣기: 전임자는 언제나, 후임자는 승인 뒤."""
        handover, role = self._role(handover_id, token)
        if role is Role.SUCCESSOR and not handover.approved:
            raise NotApprovedYetError("아직 전임자가 확인 중이에요")
        if answer_id.startswith(VOICE_EDIT_AUDIO_PREFIX):
            # 말로 고치기 녹음도 근거에 답처럼 붙으므로, 화면은 같은 녹음 듣기 주소로 부른다.
            voice = self._repo.get_file(_voice_edit_audio_key(handover_id, answer_id))
            if voice is None:
                raise AudioNotFoundError(f"말로 고치기 녹음 {answer_id}이(가) 없습니다")
            return voice
        answer = handover.answer(answer_id)
        if answer is None or not answer.has_audio or answer.audio_key is None:
            raise AudioNotFoundError(f"답 {answer_id}에 녹음이 없습니다")
        clip = self._repo.get_file(answer.audio_key)
        if clip is None:
            raise AudioNotFoundError(f"답 {answer_id}의 녹음 파일이 없습니다")
        return clip

    def voice_edit_audio(self, handover_id: str, token: str | None, audio_id: str) -> StoredFile:
        """말로 고치기 녹음 듣기: 전임자는 언제나, 후임자는 승인 뒤."""
        handover, role = self._role(handover_id, token)
        if role is Role.SUCCESSOR and not handover.approved:
            raise NotApprovedYetError("아직 전임자가 확인 중이에요")
        clip = self._repo.get_file(_voice_edit_audio_key(handover_id, audio_id))
        if clip is None:
            raise AudioNotFoundError(f"말로 고치기 녹음 {audio_id}이(가) 없습니다")
        return clip

    # ── 말로 고치기 ──
    async def propose_voice_edit(self, cmd: VoiceEditCommand) -> VoiceEditProposal:
        """말로 고치기 제안을 만든다. 문서는 아직 바뀌지 않는다."""
        async with self._lock(cmd.handover_id):
            handover = self.owner(cmd.handover_id, cmd.token)
            self._writable(handover)

            if cmd.client_attempt_id:
                prior = next(
                    (
                        p
                        for p in handover.voice_edit_proposals
                        if p.client_attempt_id == cmd.client_attempt_id
                    ),
                    None,
                )
                if prior is not None:
                    return prior

            sentences = _validate_voice_edit_sentences(handover, cmd.sentence_ids)
            task_id = sentences[0].task_id
            task = handover.task(task_id)
            task_name = task.name if task else ""

            instruction = await self._transcribe_voice_edit(
                handover, cmd.audio, cmd.device_transcript, cmd.duration_sec
            )
            if not instruction:
                raise InvalidHandoverError("받아쓴 내용이 없어요. 다시 말해 주세요.")

            audio_id = await self._store_voice_edit_audio(handover, cmd.audio)
            answer_transcripts = _basis_answer_transcripts(handover, sentences)
            after_drafts, fallback = await self._rewrite_sentences(
                sentences, task_name, instruction, answer_transcripts
            )

            proposal = VoiceEditProposal(
                id=handover.new_id("ve"),
                task_id=task_id,
                instruction=instruction,
                sentence_ids=list(cmd.sentence_ids),
                before=[
                    HandoverSentence(
                        id=s.id,
                        task_id=s.task_id,
                        section=s.section,
                        text=s.text,
                        basis=list(s.basis),
                        edited=s.edited,
                        original_text=s.original_text,
                    )
                    for s in sentences
                ],
                after=after_drafts,
                fallback=fallback,
                audio_id=audio_id,
                created_at=self._clock.now(),
                client_attempt_id=cmd.client_attempt_id,
            )
            handover.voice_edit_proposals.append(proposal)
            self._repo.save(handover)
            return proposal

    async def _store_voice_edit_audio(
        self, handover: Handover, audio: StoredFile | None
    ) -> str | None:
        if audio is None:
            return None
        audio_id = handover.new_id(VOICE_EDIT_AUDIO_PREFIX)
        self._repo.put_file(_voice_edit_audio_key(handover.id, audio_id), audio)
        return audio_id

    async def _rewrite_sentences(
        self,
        sentences: list[HandoverSentence],
        task_name: str,
        instruction: str,
        answer_transcripts: list[str] | None = None,
    ) -> tuple[list[VoiceEditSentenceDraft], bool]:
        """AI로 문장을 고친다. 실패하거나 없으면 원래 문장 그대로(fallback=True)."""
        orig = [VoiceEditSentenceDraft(section=s.section.value, text=s.text) for s in sentences]
        if self._ai.voice_editor is None:
            return orig, True
        transcripts = [instruction, *(answer_transcripts or [])]
        try:
            result = await self._ai.voice_editor.rewrite(
                task_name=task_name,
                sentences=sentences,
                answer_transcripts=transcripts,
                instruction=instruction,
            )
        except Exception as exc:
            logger.warning("넘겨줘 말로 고치기 AI 실패(%s) → fallback", exc)
            return orig, True
        if result is None:
            return orig, True
        if [(d.section, d.text.strip()) for d in result] == [(d.section, d.text) for d in orig]:
            # 바뀐 것이 없으면 "고치지 못함"으로 알린다(화면이 다시 말하기·직접 고치기를 권한다).
            return orig, True
        return result, False

    async def _transcribe_voice_edit(
        self,
        handover: Handover,
        audio: StoredFile | None,
        device_transcript: str | None,
        duration_sec: float | None,
    ) -> str:
        """말로 고치기용 받아쓰기. 타자 입력이 먼저, 녹음이면 서버 인식 → 브라우저 받아쓰기."""
        if audio is None:
            device = (device_transcript or "").strip()
            if not device:
                raise InvalidHandoverError("녹음이나 받아쓰기 중 하나는 있어야 합니다.")
            return device
        if duration_sec is None:
            raise InvalidAnswerInputError("녹음 길이(duration_sec)가 필요해요.")
        device = (device_transcript or "").strip()
        if self._transcriber is None:
            if not device:
                raise TranscriptionError("서버 음성 인식이 없어 브라우저 받아쓰기가 필요합니다")
            return device
        try:
            heard = await asyncio.wait_for(
                self._transcriber.transcribe_audio(
                    AudioClip(audio.content, audio.filename, audio.content_type),
                    (),
                    duration_sec,
                ),
                timeout=self._stt_timeout_sec + STT_GRACE_SEC,
            )
        except (TranscriptionError, TimeoutError) as exc:
            if not device:
                raise TranscriptionError(
                    "말한 내용을 받아쓰지 못했어요. 다시 보내 주세요."
                ) from exc
            logger.warning("넘겨줘 말로 고치기 음성 인식 실패 → 기기 받아쓰기(%d자)", len(device))
            return device
        text = " ".join(heard.split())
        return text

    async def apply_voice_edit(
        self,
        handover_id: str,
        token: str | None,
        proposal_id: str,
    ) -> VoiceEditApplyResult:
        """말로 고치기 제안을 반영한다."""
        async with self._lock(handover_id):
            handover = self.owner(handover_id, token)
            self._writable(handover)
            proposal = handover.voice_edit_proposal(proposal_id)
            _check_proposal_stale(handover, proposal)
            today = self.today(handover)
            changes = _apply_voice_edit_drafts(handover, proposal, today)
            proposal.applied = True
            self._repo.save(handover)
            task_sentences = handover.task_sentences(proposal.task_id)
            return VoiceEditApplyResult(document_changes=changes, sentences=task_sentences)

    def discard_voice_edit(
        self,
        handover_id: str,
        token: str | None,
        proposal_id: str,
    ) -> None:
        """말로 고치기 제안을 버린다."""
        handover = self.owner(handover_id, token)
        self._writable(handover)
        handover.voice_edit_proposal(proposal_id)  # ProposalNotFoundError if missing
        handover.voice_edit_proposals = [
            p for p in handover.voice_edit_proposals if p.id != proposal_id
        ]
        self._repo.save(handover)

    def approve(self, handover_id: str, token: str | None, *, accept_gaps: bool) -> Handover:
        handover = self.owner(handover_id, token)
        self._writable(handover)
        handover.approve(accept_gaps=accept_gaps, now=self._clock.now())
        self._repo.save(handover)
        return handover

    async def export_hwpx(self, handover_id: str, token: str | None) -> bytes:
        """HWPX 내보내기: 전임자는 항상, 후임자는 승인 뒤만."""
        handover, role = self._role(handover_id, token)
        if role is Role.SUCCESSOR and not handover.approved:
            raise NotApprovedYetError("아직 전임자가 확인 중이에요")
        if self._exporter is None:
            raise ExportUnavailableError("HWPX 내보내기 엔진이 연결되지 않았어요.")
        today = self.today(handover)
        blocks = handover_to_blocks(handover, today)
        return await self._exporter.export_hwpx(blocks)

    # ── 시연 ──
    def next_day(self, handover_id: str, token: str | None) -> Handover:
        handover = self.owner(handover_id, token)
        if not handover.demo:
            raise DemoOnlyError("시연용 인수인계에서만 다음 날로 넘길 수 있어요")
        handover.day_offset += 1
        handover.roll_over(self.today(handover))
        self._repo.save(handover)
        return handover

    async def seed(self, *, reset: bool = False) -> SeedResult:
        """demo.json으로 시연 인수인계를 만든다. 이미 있으면 그대로, `reset`이면 시드가 만든 것만 바꿔 끼운다.

        문서 변환을 기다리는 동안 같은 요청이 또 와도 시드가 둘 생기지 않게 잠근다.
        """
        async with self._lock(_SEED_LOCK):
            existing = self._repo.find_demo_seed()
            if existing is not None and not reset:
                return SeedResult(handover=self._load(existing.id), created=False)
            pack = self._demo.load()
            if pack is None:
                raise SourceUnavailableError("넘겨줘 시연 데이터(demo.json)를 찾지 못했어요.")
            handover = await self._seeded(pack)
            if existing is not None:
                self._repo.remove(existing.id)
            self._repo.add(handover)
            return SeedResult(handover=handover, created=True)

    async def _seeded(self, pack: HandoverDemoPack) -> Handover:
        """1일차 = 시드한 날의 이틀 전. 1·2일차 답과 문장을 기록해, 오늘이 3일차가 되게 한다."""
        now = self._clock.now()
        day1 = self.real_today() - timedelta(days=2)
        handover = Handover(
            id=self._ids.new_id(),
            title=pack.title,
            owner_name=pack.owner_name,
            departure_date=day1 + timedelta(days=pack.departure_in_days),
            created_at=now,
            owner_token=self._tokens.new_token(),
            successor_token=self._tokens.new_token(),
            demo=True,
            demo_seed=True,
            started_on=day1,
            questions_per_day=pack.questions_per_day or DEFAULT_PER_DAY,
        )
        added = await self._add_documents(
            handover,
            [
                (
                    d.name,
                    d.kind,
                    d.content,
                    mimetypes.guess_type(d.file)[0] or "application/octet-stream",
                )
                for d in pack.documents
            ],
        )
        doc_ids = {d.key: doc.id for d, doc in zip(pack.documents, added, strict=True)}
        task_ids: dict[str, str] = {}
        for i, t in enumerate(pack.tasks, start=1):
            task = HandoverTask(id=handover.new_id("t"), name=t.name, order=i)
            task_ids[t.key] = task.id
            handover.tasks.append(task)
        by_key: dict[str, HandoverQuestion] = {}
        for i, dq in enumerate(pack.questions):
            anchor = None
            if dq.anchor is not None and dq.anchor.document in doc_ids:
                anchor = _anchor(
                    handover, doc_ids[dq.anchor.document], dq.anchor.page, dq.anchor.excerpt
                )
            question = _new_question(
                handover,
                task_id=task_ids.get(dq.task, ""),
                kind=dq.kind,
                prompt=dq.prompt,
                anchor=anchor,
                order=i,
            )
            question.scheduled_date = day1 + timedelta(days=max(dq.day, 1) - 1)
            by_key[dq.key] = question
            handover.questions.append(question)
        _seed_answers(handover, by_key, pack, now)
        _seed_sentences(handover, by_key, task_ids, pack)
        return handover

    # ── 후임자 ──
    def successor_document(self, handover_id: str, token: str | None) -> Handover:
        return self.successor(handover_id, token)

    async def ask(self, handover_id: str, token: str | None, question: str) -> AskResult:
        async with self._lock(handover_id):
            handover = self.successor(handover_id, token)
            text = question.strip()
            if not text:
                raise InvalidHandoverError("질문을 적어 주세요.")
            names = {t.id: t.name for t in handover.tasks}
            sentences = [
                DocumentSentence(
                    id=s.id,
                    task_name=names.get(s.task_id, ""),
                    section=s.section,
                    text=s.text,
                    original_text=s.original_text,
                )
                for s in handover.sentences
            ]
            reply = await self._ai.successor.answer(text, sentences)
            cited = _grounded_reply(handover, reply)
            ask = SuccessorAsk(id=handover.new_id("k"), question=text, asked_at=self._clock.now())
            if reply is not None and cited:
                ask.status = AskStatus.ANSWERED
                ask.answer = reply.answer
                ask.sentence_ids = [s.id for s in cited]
            else:
                # 모르면 넘긴다: 전임자 오늘 몫 맨 앞에 후임자 질문을 만든다
                first = handover.ordered_tasks()
                forwarded = _new_question(
                    handover,
                    task_id=first[0].id if first else "",
                    kind=QuestionKind.SUCCESSOR,
                    prompt=text,
                    anchor=None,
                )
                handover.put_first_today(forwarded, self.today(handover))
                ask.forwarded_question_id = forwarded.id
            handover.asks.append(ask)
            self._repo.save(handover)
            basis = tuple(b for s in cited for b in s.basis) if ask.answer else ()
            return AskResult(ask=ask, basis=basis)

    def asked(self, handover_id: str, token: str | None) -> list[AskedItem]:
        """후임자가 넘긴 질문과 전임자가 답했는지."""
        handover = self.successor(handover_id, token)
        items = []
        for ask in handover.asks:
            if ask.forwarded_question_id is None:
                continue
            question = next(
                (q for q in handover.questions if q.id == ask.forwarded_question_id), None
            )
            items.append(AskedItem(ask=ask, answered=question is not None and question.is_done))
        return items


# ── 도우미 ────────────────────────────────────────────────────────────────


def _clean_names(names: Sequence[str]) -> list[str]:
    seen: list[str] = []
    for name in names:
        cleaned = name.strip()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen


def _keywords(handover: Handover, question: HandoverQuestion) -> tuple[str, ...]:
    """받아쓰기 용어 힌트: 업무 이름과 질문이 짚은 문장의 낱말(조사를 뗀 것, 처음 나온 순서)."""
    task = handover.task(question.task_id)
    texts = [task.name if task else "", question.anchor.excerpt if question.anchor else ""]
    words = (strip_korean_particle(w) for text in texts for w in _WORD.findall(text))
    return tuple(dict.fromkeys(words))


def _seed_answers(
    handover: Handover, by_key: dict[str, HandoverQuestion], pack: HandoverDemoPack, now: datetime
) -> None:
    """미리 답해 둔 것(turns[0] = 본 질문의 답, 그 뒤 = 꼬리질문과 그 답)을 그대로 기록한다."""
    for da in pack.answers:
        question = by_key.get(da.question)
        if question is None or not da.turns:
            continue
        for index, dt in enumerate(da.turns):
            if index == 0:
                turn = question.turns[0]
            else:
                turn = Turn(
                    id=f"{question.id}-t{index + 1}",
                    kind=TurnKind.FOLLOW_UP,
                    prompt=dt.prompt or "",
                    quote=dt.quote,
                )
                question.turns.append(turn)
            answer = HandoverAnswer(
                id=handover.new_id("a"),
                question_id=question.id,
                turn_id=turn.id,
                transcript=dt.transcript,
                answered_at=now,
            )
            turn.transcript = dt.transcript
            turn.answer_id = answer.id
            handover.answers.append(answer)
        question.status = QuestionStatus.ANSWERED


def _seed_sentences(
    handover: Handover,
    by_key: dict[str, HandoverQuestion],
    task_ids: dict[str, str],
    pack: HandoverDemoPack,
) -> None:
    """미리 정리해 둔 문장. 근거 인용이 그 답에 글자 그대로 있는 것만 근거로 삼고, 근거가 없으면 넣지 않는다."""
    for ds in pack.sentences:
        basis: list[SentenceBasis] = []
        added_on: date | None = None
        for b in ds.basis:
            question = by_key.get(b.question)
            found = _basis_for(handover, question, b.turn, b.quote) if question else None
            if question is not None and found is not None:
                basis.append(found)
                added_on = added_on or question.scheduled_date
        if not basis:
            continue
        handover.sentences.append(
            HandoverSentence(
                id=handover.new_id("s"),
                task_id=task_ids.get(ds.task, ""),
                section=ds.section,
                text=ds.text,
                basis=basis,
                added_on=added_on,
            )
        )


def _new_question(
    handover: Handover,
    *,
    task_id: str,
    kind: QuestionKind,
    prompt: str,
    anchor: QuestionAnchor | None,
    order: int = 0,
) -> HandoverQuestion:
    question_id = handover.new_id("q")
    return HandoverQuestion(
        id=question_id,
        task_id=task_id,
        kind=kind,
        order=order,
        anchor=anchor,
        turns=[Turn(id=f"{question_id}-t1", kind=TurnKind.MAIN, prompt=prompt)],
    )


def _anchor(handover: Handover, document_id: str, page: int, excerpt: str) -> QuestionAnchor:
    """짚을 곳. 그 쪽에서 인용이 든 글 블록을 찾으면 상자를 채우고, 못 찾으면 box는 None."""
    doc = next(d for d in handover.documents if d.id == document_id)
    anchor = QuestionAnchor(
        document_id=document_id,
        page=page,
        excerpt=excerpt,
        label=f"{PurePath(doc.name).stem} {page}쪽",
    )
    found = doc.find_block(page, excerpt)
    if found is not None:
        anchor.block = found.block
        anchor.box = found.box
        anchor.region_kind = found.kind
    return anchor


def _questions_from_drafts(
    handover: Handover, drafts: Sequence[HandoverQuestionDraft], today: date
) -> list[HandoverQuestion]:
    task_ids = {t.id for t in handover.tasks}
    doc_ids = {d.id for d in handover.documents}
    usable = [d for d in drafts if d.task_id in task_ids and d.prompt.strip()]
    fixed_days = bool(usable) and all(d.day is not None and d.day >= 1 for d in usable)
    questions = []
    for i, draft in enumerate(usable):
        anchor = None
        if draft.anchor is not None and draft.anchor.document_id in doc_ids:
            anchor = _anchor(
                handover, draft.anchor.document_id, draft.anchor.page, draft.anchor.excerpt
            )
        question = _new_question(
            handover,
            task_id=draft.task_id,
            kind=draft.kind,
            prompt=draft.prompt.strip(),
            anchor=anchor,
            order=i,
        )
        if fixed_days and draft.day is not None:
            question.scheduled_date = today + timedelta(days=draft.day - 1)
        questions.append(question)
    return questions


def _interview_request(handover: Handover, question: HandoverQuestion) -> InterviewRequest:
    task = handover.task(question.task_id)
    return InterviewRequest(
        task_name=task.name if task else "",
        kind=question.kind,
        question_prompt=question.prompt,
        turns=tuple(
            InterviewTurn(prompt=t.prompt, quote=t.quote, transcript=t.transcript)
            for t in question.turns
            if t.transcript is not None
        ),
        anchor_excerpt=question.anchor.excerpt if question.anchor else "",
        anchor_page_text=_anchor_page_text(handover, question),
        earlier_answers=tuple(
            t.transcript
            for other in handover.questions
            if other.task_id == question.task_id and other.id != question.id
            for t in other.turns
            if t.transcript
        ),
    )


def _anchor_page_text(handover: Handover, question: HandoverQuestion) -> str:
    anchor = question.anchor
    if anchor is None:
        return ""
    for document in handover.documents:
        if document.id == anchor.document_id and 0 < anchor.page <= len(document.page_texts):
            return document.page_texts[anchor.page - 1]
    return ""


def _basis_for(
    handover: Handover, question: HandoverQuestion, turn_index: int, quote: str
) -> SentenceBasis | None:
    """근거 인용이 그 턴의 답에 글자 그대로 있을 때만 근거로 삼는다."""
    if not quote or not 0 <= turn_index < len(question.turns):
        return None
    turn = question.turns[turn_index]
    if turn.transcript is None or turn.answer_id is None or quote not in turn.transcript:
        return None
    answer = handover.answer(turn.answer_id)
    if answer is None:
        return None
    return SentenceBasis(
        answer_id=answer.id,
        question_id=question.id,
        turn_id=turn.id,
        quote=quote,
        start_ms=0 if answer.has_audio else None,
        end_ms=answer.duration_ms if answer.has_audio else None,
    )


async def _none() -> None:
    """동시에 부를 때 부르지 않는 쪽 자리."""
    return None


def _apply_sentences(
    handover: Handover,
    question: HandoverQuestion,
    turn_index: int,
    drafts: Sequence[SentenceDraft],
    today: date,
) -> DocumentChanges:
    """정리한 문장을 그 업무에 넣는다. 근거가 맞지 않는 문장은 버리고, 다 버려지면 답 원문을 넣는다."""
    changes = DocumentChanges(task_id=question.task_id)
    existing = {(s.section, s.text) for s in handover.task_sentences(question.task_id)}
    kept: list[tuple[SentenceDraft, list[SentenceBasis]]] = []
    for draft in drafts:
        basis = [
            b
            for b in (_basis_for(handover, question, x.turn, x.quote) for x in draft.basis)
            if b is not None
        ]
        if not basis or not draft.text.strip():
            changes.dropped += 1
            continue
        if not draft.raw and _sentence_problems(handover, question, draft.text, basis):
            changes.dropped += 1  # 근거 밖 사실(숫자·날짜·부서명·직책·사람)이 든 문장(SPEC 6-3)
            continue
        if (draft.section, draft.text.strip()) in existing:
            continue
        kept.append((draft, basis))
    if not kept and changes.dropped:
        transcript = question.turns[turn_index].transcript or ""
        raw_basis = _basis_for(handover, question, turn_index, transcript)
        if raw_basis is not None:
            raw = SentenceDraft(section_for(question.kind), transcript, (), raw=True)
            kept.append((raw, [raw_basis]))
    for draft, basis in kept:
        smask = mask_text(draft.text.strip())
        sentence = HandoverSentence(
            id=handover.new_id("s"),
            task_id=question.task_id,
            section=draft.section,
            text=smask.text,
            basis=basis,
            raw=draft.raw,
            masked=smask.masked,
            pii_check=smask.pii_check,
            changed_after_approval=handover.approved,
            added_on=today,
        )
        handover.sentences.append(sentence)
        changes.added.append(sentence.id)
        if draft.raw:
            changes.raw += 1
    return changes


def _revise_original_sentence(
    handover: Handover, question: HandoverQuestion, changes: DocumentChanges
) -> None:
    """reask 질문 답 후 원래 문장(reask_of)을 새 정리 결과로 갱신한다.

    새 문장 중 첫 번째로 원래 문장의 text·raw·masked·pii_check를 갱신하고
    basis는 기존 근거에 새 근거를 더한다. 새 문장은 제거한다.
    근거 검사를 통과한 문장만 changes.added에 들어 있으므로 별도 검사는 불필요.
    """
    if not changes.added or question.reask_of is None:
        return
    orig = next((s for s in handover.sentences if s.id == question.reask_of), None)
    if orig is None:
        return
    # 칸에 무관하게 이번 답으로 새로 생긴 문장 중 첫 번째로 갱신
    new_sentence = next(
        (s for s in handover.sentences if s.id in changes.added),
        None,
    )
    if new_sentence is None:
        return
    orig.text = new_sentence.text
    orig.raw = new_sentence.raw
    orig.masked = new_sentence.masked
    orig.pii_check = new_sentence.pii_check
    orig.basis = [*orig.basis, *new_sentence.basis]
    if handover.approved:
        orig.changed_after_approval = True
    # 새 문장은 제거
    handover.sentences = [s for s in handover.sentences if s.id != new_sentence.id]
    changes.added = [sid for sid in changes.added if sid != new_sentence.id]
    changes.updated = [orig.id]


def _grounded_reply(handover: Handover, reply: SuccessorReply | None) -> list[HandoverSentence]:
    """후임자 답의 근거 문장. 문장이 없거나, 답에 근거 문장에 없는 숫자가 있으면 빈 목록(넘긴다)."""
    if reply is None or not reply.answer.strip() or not reply.sentence_ids:
        return []
    by_id = {s.id: s for s in handover.sentences}
    cited = [by_id[i] for i in reply.sentence_ids if i in by_id]
    if len(cited) != len(reply.sentence_ids):
        return []
    if successor_answer_problems(reply.answer, [s.text for s in cited]):
        return []  # 답에 근거 문장 밖 사실(숫자·날짜·부서명·직책·사람)이 있으면 넘긴다(SPEC 6-7)
    return cited


def _follow_up_problems(request: InterviewRequest, prompt: str, quote: str) -> list[str]:
    """꼬리질문 마지막 관문: 인용은 방금 답, 사실은 방금 답·짚은 문장·그 쪽 글자·앞선 답에."""
    last = request.turns[-1].transcript if request.turns else ""
    context = (
        request.task_name,
        request.anchor_excerpt,
        request.anchor_page_text,
        *(t.transcript for t in request.turns[:-1]),
        *request.earlier_answers,
    )
    return handover_follow_up_problems(prompt, quote, last, context)


def _sentence_problems(
    handover: Handover, question: HandoverQuestion, text: str, basis: Sequence[SentenceBasis]
) -> list[str]:
    """정리 문장의 사실이 그 근거 턴들의 답이나 올린 문서의 쪽 글자에 있는지."""
    answers = [question.turn(b.turn_id).transcript or "" for b in basis]
    pages = [page for document in handover.documents for page in document.page_texts]
    return handover_sentence_problems(text, answers, pages)


VOICE_EDIT_AUDIO_PREFIX = "ve-a"
"""말로 고치기 녹음 id 앞부분. 근거의 `answer_id`로 쓰여서 녹음 듣기 경로가 이 앞부분을 보고 찾아간다."""


def _voice_edit_audio_key(handover_id: str, audio_id: str) -> str:
    return f"{handover_id}/voice-edit-audio/{audio_id}"


def _basis_answer_transcripts(handover: Handover, sentences: list[HandoverSentence]) -> list[str]:
    """선택 문장들의 근거 답 전사본(중복 제거, 빈 것은 제외)."""
    seen: set[str] = set()
    texts: list[str] = []
    for sentence in sentences:
        for basis in sentence.basis:
            if basis.answer_id in seen:
                continue
            seen.add(basis.answer_id)
            answer = handover.answer(basis.answer_id)
            if answer is not None and answer.transcript:
                texts.append(answer.transcript)
    return texts


def _validate_voice_edit_sentences(
    handover: Handover, sentence_ids: list[str]
) -> list[HandoverSentence]:
    """선택한 문장을 검증하고 목록을 돌려준다. 1~5개, 모두 같은 업무여야 한다."""
    if not sentence_ids:
        raise InvalidHandoverError("선택한 문장이 없어요.")
    if len(sentence_ids) > 5:
        raise InvalidHandoverError("선택한 문장은 최대 5개까지입니다.")
    sentences = [handover.sentence(sid) for sid in sentence_ids]
    task_ids = {s.task_id for s in sentences}
    if len(task_ids) > 1:
        raise InvalidHandoverError("선택한 문장이 같은 업무 안에 있어야 합니다.")
    return sentences


def _check_proposal_stale(handover: Handover, proposal: VoiceEditProposal) -> None:
    """제안 때 스냅샷(before)과 현재 문장이 다르면 ProposalStaleError."""
    for before_s in proposal.before:
        try:
            current = handover.sentence(before_s.id)
        except SentenceNotFoundError as exc:
            raise ProposalStaleError(
                f"제안한 뒤 문장 {before_s.id}이(가) 지워졌어요. 다시 고쳐 주세요."
            ) from exc
        if current.text != before_s.text:
            raise ProposalStaleError(
                f"제안한 뒤 문장 {before_s.id}이(가) 바뀌었어요. 다시 고쳐 주세요."
            )


def _proposal_basis(proposal: VoiceEditProposal) -> list[SentenceBasis]:
    """제안의 근거: 선택 문장들의 근거 합 + 말로 고치기 녹음."""
    basis: list[SentenceBasis] = []
    for s in proposal.before:
        basis.extend(s.basis)
    if proposal.audio_id is not None:
        basis.append(
            SentenceBasis(
                answer_id=proposal.audio_id,
                question_id="",
                turn_id="",
                quote=proposal.instruction[:100] if proposal.instruction else "",
                start_ms=None,
                end_ms=None,
            )
        )
    return basis


def _apply_voice_edit_drafts(
    handover: Handover, proposal: VoiceEditProposal, today: date
) -> DocumentChanges:
    """말로 고치기 after 문장들을 handover에 반영하고 변화를 돌려준다."""
    if not proposal.after:
        for before_s in proposal.before:
            handover.remove_sentence(before_s.id)
        return DocumentChanges(task_id=proposal.task_id)

    added_ids: list[str] = []
    updated_ids: list[str] = []
    first_id = proposal.before[0].id if proposal.before else None
    fallback_section = proposal.before[0].section if proposal.before else Section.PROCEDURE
    basis_list = _proposal_basis(proposal)

    for i, draft in enumerate(proposal.after):
        try:
            section = Section(draft.section)
        except ValueError:
            section = fallback_section
        smask = mask_text(draft.text.strip()) if draft.text.strip() else None
        text = smask.text if smask else draft.text
        masked = smask.masked if smask else False
        pii_check = smask.pii_check if smask else False

        if i == 0 and first_id is not None:
            sentence = handover.sentence(first_id)
            sentence.edited = True
            sentence.section = section
            sentence.text = text
            sentence.masked = masked
            sentence.pii_check = pii_check
            if sentence.original_text is None:
                sentence.original_text = proposal.before[0].text
            sentence.basis = basis_list
            if handover.approved:
                sentence.changed_after_approval = True
            updated_ids.append(first_id)
        else:
            new_s = HandoverSentence(
                id=handover.new_id("s"),
                task_id=proposal.task_id,
                section=section,
                text=text,
                basis=basis_list,
                edited=True,
                masked=masked,
                pii_check=pii_check,
                changed_after_approval=handover.approved,
                added_on=today,
            )
            handover.sentences.append(new_s)
            added_ids.append(new_s.id)

    for before_s in proposal.before[1:]:
        handover.remove_sentence(before_s.id)

    return DocumentChanges(task_id=proposal.task_id, added=added_ids, updated=updated_ids)
