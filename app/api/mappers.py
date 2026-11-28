"""도메인 객체 → API 응답 스키마 변환."""

from __future__ import annotations

from typing import Literal

from app.api import schemas as s
from app.api.errors import spec_for_name
from app.api.mappers_basis import basis_out
from app.api.mappers_results import assignment_results_out
from app.api.recording_mappers import recording_settings_out
from app.application.use_cases.assignments import AssignmentView, ReviewQueue
from app.application.use_cases.class_map import ClassMap, MapEntry
from app.application.use_cases.queries import SessionView
from app.application.use_cases.session_start import PendingStart
from app.application.use_cases.speech import QuestionSpeech
from app.domain.answer import AnswerChannel, AnswerRules, Attempt, ClientTelemetry, Turn
from app.domain.assessment import VERDICT_LABELS_KO, Verdict, VerdictCounts
from app.domain.assignment import Assignment
from app.domain.exam import ChannelKind, ChannelState, ScreenSurface
from app.domain.grading import GradingSettings
from app.domain.integrity import CHECK_RECOMMENDED_LABEL, IntegritySignal
from app.domain.question import Question
from app.domain.rubric import Blueprint, Criterion, Focus, Lens, LevelDescriptors
from app.domain.session import (
    QUESTIONS_PER_SESSION,
    AnswerHandling,
    DemoScenario,
    QuestionProgress,
    Session,
)
from app.domain.submission import (
    Anchor,
    Box,
    CodeAnchor,
    DocumentAnchor,
    MaterialKind,
    Page,
    RegionAnchor,
    SourceKind,
    Submission,
    student_label,
)
from app.domain.tap import TapChoiceKind, TapTask


def verdict_label(verdict: Verdict | None) -> str | None:
    return VERDICT_LABELS_KO[verdict] if verdict is not None else None


def _verdict(verdict: Verdict | None) -> s.VerdictValue | None:
    return verdict.value if verdict is not None else None


def adjust_value(value: int) -> s.AdjustValue:
    if value == -1:
        return -1
    if value == 1:
        return 1
    return 0


def _current_weight(weights: tuple[int, ...], index: int | None, fallback: int) -> int:
    if index is not None and 0 <= index < len(weights):
        return weights[index]
    return fallback


ACCEPTED_UPLOADS = ["pdf", "hwp", "hwpx", "docx", "pptx", "image", "github"]
THUMB_WIDTH = 360


def page_image_url(session_id: str, page: int, width: int | None = None) -> str:
    url = f"/api/sessions/{session_id}/pages/{page}.png"
    return f"{url}?w={width}" if width else url


def _box(box: Box | None) -> list[float] | None:
    return list(box) if box is not None else None


def anchor_out(
    anchor: Anchor, *, for_student: bool = False
) -> s.CodeAnchorOut | s.DocumentAnchorOut | s.RegionAnchorOut:
    """`for_student`면 이름표에서 위치 번호(쪽·문단·슬라이드·줄 번호)를 뺀다 — 화면이 그 자리를 표시한다.
    코드의 줄 번호("19행")는 화면에 보이므로 그대로 둔다."""
    if isinstance(anchor, CodeAnchor):
        return s.CodeAnchorOut(
            path=anchor.path,
            line_start=anchor.line_start,
            line_end=anchor.line_end,
            highlight_line=anchor.highlight_line,
            label=anchor.short_label(),
            snippet_lines=[s.SnippetLineOut(number=x.number, text=x.text) for x in anchor.snippet],
        )
    if isinstance(anchor, DocumentAnchor):
        return s.DocumentAnchorOut(
            page=anchor.page,
            paragraph=anchor.paragraph,
            label=student_label(anchor.short_label()) if for_student else anchor.short_label(),
            excerpt=anchor.excerpt,
        )
    return s.RegionAnchorOut(
        page=anchor.page,
        block=anchor.block,
        region_kind=anchor.region_kind.value,
        box=list(anchor.box),
        label=student_label(anchor.label, anchor.excerpt) if for_student else anchor.label,
        excerpt=anchor.excerpt,
    )


def submission_out(submission: Submission) -> s.SubmissionOut:
    source = submission.source
    return s.SubmissionOut(
        title=submission.title,
        source_kind=source.kind.value,
        # 사람이 읽는 출처: 올린 파일 이름·저장소 주소. 시연 과제는 내부 id("nursing-care")가 아니라 제목.
        source_label=submission.title if source.kind is SourceKind.SAMPLE else source.label,
        material=submission.material.value,
    )


def submission_body_out(session: Session) -> s.SubmissionBodyOut:
    """제출물 본문. 코드는 저장소 전체가 아니라 질문이 짚은 파일만 보낸다."""
    submission = session.submission
    pages: dict[int, list[s.ParagraphOut]] = {}
    for chunk in submission.document_chunks:
        pages.setdefault(chunk.page, []).append(
            s.ParagraphOut(paragraph=chunk.paragraph, text=chunk.text)
        )
    asked_paths = {
        item.question.anchor.path
        for item in session.questions
        if isinstance(item.question.anchor, CodeAnchor)
    }
    return s.SubmissionBodyOut(
        title=submission.title,
        material=submission.material.value,
        pages=[s.PageOut(page=n, paragraphs=paragraphs) for n, paragraphs in sorted(pages.items())],
        files=[
            s.CodeFileOut(path=c.path, first_line=c.first_line, lines=list(c.lines))
            for c in submission.code_chunks
            if c.path in asked_paths
        ],
        sheets=[
            sheet_out(session.id, sheet, for_student=shown_to_student(session))
            for sheet in submission.sheets
        ],
    )


def shown_to_student(session: Session) -> bool:
    """학생이 응시하며 보는 응답인가(교수의 미리 보기, 끝난 뒤 교수가 보는 리포트 화면은 아니다)."""
    return not session.preview and session.report is None


def sheet_out(session_id: str, sheet: Page, *, for_student: bool = False) -> s.SheetOut:
    return s.SheetOut(
        page=sheet.page,
        width=sheet.width,
        height=sheet.height,
        image_url=page_image_url(session_id, sheet.page),
        blocks=[
            s.SheetBlockOut(
                block=b.block,
                kind=b.kind.value,
                box=list(b.box),
                label=student_label(b.label, b.text) if for_student else b.label,
                text=b.text,
            )
            for b in sheet.blocks
        ],
    )


def paper_sheets(session: Session) -> list[s.PaperSheetOut]:
    return [
        s.PaperSheetOut(
            page=sheet.page,
            aspect=sheet.aspect,
            thumb_url=page_image_url(session.id, sheet.page, THUMB_WIDTH),
        )
        for sheet in session.submission.sheets
    ]


def rules_out(rules: AnswerRules) -> s.RulesOut:
    return s.RulesOut(
        main_time_limit_sec=rules.main_time_limit_sec,
        follow_up_time_limit_sec=rules.follow_up_time_limit_sec,
        max_rerecords_per_question=rules.max_rerecords_per_question,
        min_follow_ups=rules.min_follow_ups,
        max_follow_ups=rules.max_follow_ups,
        tap_time_limit_sec=rules.tap_time_limit_sec,
    )


def _choices(task: TapTask, *, for_student: bool = False) -> list[s.TapChoiceOut]:
    """`for_student`면 보기 이름표에서 위치 번호를 뺀다(코드 줄 번호는 화면에 보이므로 그대로)."""
    plain = for_student and task.choice_kind is not TapChoiceKind.LINE
    return [
        s.TapChoiceOut(
            id=c.id,
            label=student_label(c.label, c.text) if plain else c.label,
            text=c.text,
            page=c.page,
            box=_box(c.box),
        )
        for c in task.choices
    ]


def goal_text(goals: tuple[str, ...], index: int | None) -> str | None:
    return goals[index] if index is not None and 0 <= index < len(goals) else None


def question_goal(question: Question, goals: tuple[str, ...]) -> str | None:
    """질문이 겨냥한 기준 제목: 질문에 붙은 기준 사본이 먼저, 없으면 과제 goals."""
    if question.criterion is not None:
        return question.criterion.title
    return goal_text(goals, question.goal_index)


def levels_out(levels: LevelDescriptors) -> s.LevelsIO:
    return s.LevelsIO(
        understood=levels.understood, partial=levels.partial, not_explained=levels.not_explained
    )


def criterion_out(criterion: Criterion) -> s.CriterionOut:
    bp = criterion.blueprint
    return s.CriterionOut(
        index=criterion.index,
        title=criterion.title,
        levels=levels_out(criterion.levels),
        blueprint=s.BlueprintIO(
            ask=bp.ask,
            lens=bp.lens.value if bp.lens else None,
            focus=bp.focus.value,
            avoid=bp.avoid,
            fixed_question=bp.fixed_question,
        ),
        weight=criterion.weight,
    )


def grading_out(assignment: Assignment) -> s.GradingOut:
    g = assignment.grading
    return s.GradingOut(
        partial_percent=g.partial_percent,
        cuts=s.GradeCutsIO(A=g.cut_a, B=g.cut_b),
        max_score=assignment.max_score,
    )


def grading_in(current: GradingSettings, body: s.GradingIn) -> GradingSettings:
    """보낸 값만 바꾼다(검사는 도메인이 한다)."""
    cuts = body.cuts or s.GradeCutsIn()
    return GradingSettings(
        partial_percent=current.partial_percent
        if body.partial_percent is None
        else body.partial_percent,
        cut_a=current.cut_a if cuts.A is None else cuts.A,
        cut_b=current.cut_b if cuts.B is None else cuts.B,
    )


def criterion_in(index: int, body: s.CriterionIn) -> Criterion:
    bp = body.blueprint
    return Criterion.of(
        index,
        body.title,
        LevelDescriptors.of(
            understood=body.levels.understood,
            partial=body.levels.partial,
            not_explained=body.levels.not_explained,
        ),
        Blueprint.of(
            ask=bp.ask,
            lens=Lens(bp.lens) if bp.lens else None,
            focus=Focus(bp.focus),
            avoid=bp.avoid,
            fixed_question=bp.fixed_question,
        ),
        weight=body.weight,
    )


def criteria_in(items: list[s.CriterionIn]) -> tuple[Criterion, ...]:
    """`index`는 보낸 값이 있으면 그 순서로 정렬하고, 0부터 다시 매긴다."""
    ordered = sorted(
        enumerate(items), key=lambda p: (p[1].index if p[1].index is not None else p[0], p[0])
    )
    return tuple(criterion_in(i, body) for i, (_, body) in enumerate(ordered))


# ── 학생용 ──────────────────────────────────────────────────────────────


def turn_speech(
    speech: QuestionSpeech | None, session: Session, question_id: str, turn: Turn
) -> tuple[str | None, int | None]:
    """(읽어 주는 소리의 주소, 길이). 음성 합성이 꺼져 있거나 검수 대기면 둘 다 None.
    주소의 `v`는 문장의 지문이다 — 문장을 고치면 주소가 바뀌어 옛 소리가 재생되지 않는다."""
    if speech is None or not speech.available or session.is_awaiting_review:
        return None, None
    url = (
        f"/api/sessions/{session.id}/questions/{question_id}/turns/{turn.id}/speech"
        f"?v={speech.key(turn.prompt)[:10]}"
    )
    return url, speech.duration_ms(turn.prompt)


def turn_out(
    turn: Turn,
    *,
    speech: QuestionSpeech | None = None,
    session: Session | None = None,
    question_id: str | None = None,
) -> s.TurnOut:
    url, duration = (
        turn_speech(speech, session, question_id, turn)
        if session is not None and question_id is not None
        else (None, None)
    )
    return s.TurnOut(
        id=turn.id,
        kind=turn.kind.value,
        prompt=turn.prompt,
        time_limit_sec=turn.time_limit_sec,
        status="answered" if turn.is_answered else "pending",
        attempts_used=len(turn.attempts),
        transcript=turn.latest.transcript if turn.latest else None,
        speech_url=url,
        speech_duration_ms=duration,
    )


def _rerecordable_turn(item: QuestionProgress, session: Session) -> str | None:
    answered = [t for t in item.turns if t.is_answered]
    if not answered or item.rerecords_left(session.rules) <= 0:
        return None
    later_started = any(
        q.has_started or q.tap_result is not None
        for q in session.questions
        if q.question.order > item.question.order
    )
    return None if later_started or session.report else answered[-1].id


def question_edits_out(question: Question) -> list[s.QuestionEditOut]:
    return [
        s.QuestionEditOut(
            kind=e.kind.value, original_prompt=e.original_prompt, edited_at=e.edited_at
        )
        for e in question.edits
    ]


def question_out(
    item: QuestionProgress,
    session: Session,
    goals: tuple[str, ...] = (),
    speech: QuestionSpeech | None = None,
    *,
    include_professor_details: bool,
) -> s.QuestionOut:
    question = item.question
    pending = item.pending_turn
    for_student = shown_to_student(session)
    main_url, main_duration = turn_speech(speech, session, question.id, item.main_turn)
    return s.QuestionOut(
        edits=question_edits_out(question) if include_professor_details else [],
        id=question.id,
        order=question.order,
        prompt=question.prompt,
        topic=question.topic,
        # `intent`는 기대하는 답의 방향이다. 학생이 응시하는 세션에는 내려보내지 않고,
        # 교수의 미리 보기 세션(질문 손보기 화면)에서만 준다. 리포트·검수 묶음은 따로 준다.
        intent=question.intent if session.preview else None,
        anchor=anchor_out(question.anchor, for_student=for_student),
        status=item.status.value,
        turns=[
            turn_out(t, speech=speech, session=session, question_id=question.id) for t in item.turns
        ],
        current_turn_id=pending.id if pending else None,
        rerecords_left=item.rerecords_left(session.rules),
        rerecordable_turn_id=_rerecordable_turn(item, session),
        tap_task=s.TapTaskOut(
            prompt=question.tap_task.prompt,
            time_limit_sec=question.tap_task.time_limit_sec,
            choice_kind=question.tap_task.choice_kind.value,
            choices=_choices(question.tap_task, for_student=for_student),
            done=item.tap_result is not None,
        ),
        interjections=interjections_out(question),
        goal_index=question.goal_index,
        goal=question_goal(question, goals),
        lens=question.lens.value if question.lens else None,
        review=s.QuestionReviewOut(
            flags=list(question.flags) if include_professor_details else [],
            approved=not session.is_awaiting_review,
        ),
        evidence=list(question.evidence),
        speech_url=main_url,
        speech_duration_ms=main_duration,
    )


def interjections_out(question: Question) -> list[s.InterjectionOut]:
    return [
        s.InterjectionOut(id=i.id, trigger_terms=list(i.trigger_terms), prompt=i.prompt)
        for i in question.interjections
    ]


def channels_out(
    channels: dict[ChannelKind, ChannelState], surface: ScreenSurface | None
) -> s.ChannelsOut:
    def one(kind: ChannelKind) -> s.ChannelOut:
        state = channels[kind]
        return s.ChannelOut(
            status=state.status.value, required=state.required, last_seen_at=state.last_seen_at
        )

    seen = [c.last_seen_at for c in channels.values() if c.last_seen_at is not None]
    return s.ChannelsOut(
        screen=one(ChannelKind.SCREEN),
        webcam=one(ChannelKind.WEBCAM),
        side_camera=one(ChannelKind.SIDE_CAMERA),
        screen_surface=surface.value if surface else None,
        last_seen_at=max(seen) if seen else None,
    )


def session_out(
    view: SessionView,
    *,
    typed_answers_allowed: bool,
    goals: tuple[str, ...] = (),
    speech: QuestionSpeech | None = None,
) -> s.SessionOut:
    session = view.session
    current = session.current_question
    current_turn = current.pending_turn if current else None
    hidden = session.is_awaiting_review
    return s.SessionOut(
        id=session.id,
        assignment_id=session.assignment_id,
        student_name=session.student_name,
        status=session.status.value,
        preview=session.preview,
        mode=session.mode.value,
        answers=session.answer_handling.value,
        exam_mode=session.exam_mode.value,
        scenario=session.scenario.value if session.scenario else None,
        created_at=session.created_at,
        submission=submission_out(session.submission),
        rules=rules_out(session.rules),
        channels=channels_out(view.channels, view.screen_surface),
        typed_answers_allowed=typed_answers_allowed,
        progress=s.ProgressOut(done=session.done_count, total=len(session.questions)),
        current_question_id=current.question.id if current and not hidden else None,
        current_turn_id=current_turn.id if current_turn and not hidden else None,
        can_complete=session.is_ready_to_complete,
        # 검수 대기 중에는 학생에게 질문을 미리 보여 주지 않는다.
        questions=[]
        if hidden
        else [
            question_out(i, session, goals, speech, include_professor_details=session.preview)
            for i in session.questions
        ],
    )


def pending_session_out(
    pending: PendingStart,
    *,
    channels: s.ChannelsOut,
    rules: AnswerRules,
    typed_answers_allowed: bool,
    material: MaterialKind,
    answers: AnswerHandling,
    scenario: DemoScenario | None,
    title: str | None = None,
) -> s.SessionOut:
    """아직 질문을 만드는 중(또는 만들다 실패한) 접수를 세션 모양으로. 질문은 없다.
    `title`은 시연 과제의 제목(내부 id 대신 보여 준다). `answers`·`scenario`는 이 접수로 열릴
    세션의 값이다(`StartSession.plan_answers`)."""
    command = pending.command
    source = command.source
    label = str(
        title
        or getattr(source, "filename", None)
        or getattr(source, "sample_id", None)
        or getattr(source, "url", "")
    )
    kind = source.kind if source.kind in ("github", "sample") else "file"
    if kind == "file" and label.lower().endswith(".pdf"):
        kind = "pdf"
    error = None
    if pending.failure is not None:
        spec = spec_for_name(pending.failure.error)
        detail = pending.failure.detail
        error = s.GenerationErrorOut(
            status=spec.status,
            code=spec.code,
            message=detail if spec.use_detail_as_message and detail else spec.message,
        )
    assignment = command.assignment
    return s.SessionOut(
        id=pending.session_id,
        assignment_id=assignment.id if assignment else None,
        student_name=command.student_name.strip(),
        status=pending.status.value,
        generation_error=error,
        preview=command.preview,
        mode=command.mode.value,
        answers=answers.value,
        exam_mode=command.exam_mode.value,
        scenario=scenario.value if scenario else None,
        created_at=pending.created_at,
        submission=s.SubmissionOut(
            title=label, source_kind=kind, source_label=label, material=material.value
        ),
        rules=rules_out(rules),
        channels=channels,
        typed_answers_allowed=typed_answers_allowed,
        progress=s.ProgressOut(
            done=0, total=len(assignment.criteria) if assignment else QUESTIONS_PER_SESSION
        ),
        current_question_id=None,
        current_turn_id=None,
        can_complete=False,
        questions=[],
    )


# ── 교수용 ──────────────────────────────────────────────────────────────


def audio_url(session_id: str, question_id: str, turn_id: str, attempt: Attempt) -> str | None:
    if attempt.audio_id is None:
        return None
    return (
        f"/api/sessions/{session_id}/questions/{question_id}/turns/{turn_id}/audio"
        f"?attempt={attempt.number}"
    )


def timeline_out(telemetry: ClientTelemetry, duration_sec: float) -> s.TimelineOut:
    origin = telemetry.origin_ms

    def rel(value: int | None) -> int | None:
        if value is None or origin is None:
            return None
        return value - origin

    end: int | None = None
    if telemetry.record_started_ms is not None:
        end = rel(telemetry.record_started_ms + int(duration_sec * 1000))
    elif telemetry.speech_segments:
        end = rel(telemetry.speech_segments[-1][1])
    return s.TimelineOut(
        shown_at_ms=rel(telemetry.shown_at_ms),
        record_started_ms=rel(telemetry.record_started_ms),
        speech_onset_ms=rel(telemetry.speech_onset_ms),
        speech_segments=[
            (start - origin, stop - origin)
            for start, stop in telemetry.speech_segments
            if origin is not None
        ],
        end_ms=end,
        visibility_events=[
            {"type": e.type, "at_ms": e.at_ms - origin}
            for e in telemetry.visibility_events
            if origin is not None
        ],
        interjections_shown=[
            {"id": i.id, "at_ms": i.at_ms - origin}
            for i in telemetry.interjections_shown
            if origin is not None
        ],
    )


def _report_turn(session: Session, item: QuestionProgress, turn: Turn) -> s.ReportTurnOut:
    return s.ReportTurnOut(
        id=turn.id,
        kind=turn.kind.value,
        prompt=turn.prompt,
        time_limit_sec=turn.time_limit_sec,
        reason=turn.reason,
        attempts=[
            s.ReportAttemptOut(
                number=a.number,
                transcript=a.transcript,
                duration_sec=a.duration_sec,
                channel=a.channel.value,
                recorded_at=a.recorded_at,
                audio_url=audio_url(session.id, item.question.id, turn.id, a),
                label=a.label,
                transcript_source=(
                    "typed"
                    if a.channel is AnswerChannel.TYPED
                    else "device"
                    if a.from_device_transcript
                    else "server"
                ),
                is_counted=a is turn.latest,
                timeline=timeline_out(a.telemetry, a.duration_sec),
            )
            for a in turn.attempts
        ],
    )


def _tap_out(item: QuestionProgress) -> s.ReportTapOut:
    task, result = item.question.tap_task, item.tap_result
    return s.ReportTapOut(
        prompt=task.prompt,
        time_limit_sec=task.time_limit_sec,
        choice_kind=task.choice_kind.value,
        choices=_choices(task),
        correct=sorted(task.correct),
        done=result is not None,
        selected=list(result.selected) if result else None,
        elapsed_ms=result.elapsed_ms if result else None,
        is_correct=result.is_correct if result else None,
        timed_out=result.timed_out if result else None,
    )


def signal_out(signal: IntegritySignal) -> s.SignalOut:
    return s.SignalOut(
        code=signal.code.value,
        label_ko=signal.label_ko,
        detail_ko=signal.detail_ko,
        weight=signal.weight,
        turn_id=signal.turn_id,
        at_ms=signal.at_ms,
    )


def counts_out(counts: VerdictCounts) -> s.VerdictCountsOut:
    return s.VerdictCountsOut(
        understood=counts.understood, partial=counts.partial, not_explained=counts.not_explained
    )


def face_check_out(session: Session) -> s.FaceCheckOut | None:
    check = session.face_check
    if check is None:
        return None
    return s.FaceCheckOut(status=check.status.value, note=check.note, updated_at=check.updated_at)


def report_out(
    session: Session, goals: tuple[str, ...] = (), weights: tuple[int, ...] = ()
) -> s.ReportOut:
    """`weights`는 과제의 지금 기준 배점(기준 순서). 없으면 질문이 들고 있는 기준 사본의 값."""
    report = session.require_report()
    items: list[s.ReportItemOut] = []
    for item in session.questions:
        assessment = report.assessment_for(item.question.id)
        assert assessment is not None  # 완료된 세션은 모든 질문이 평가되어 있다
        main = item.main_turn.latest
        assert main is not None
        items.append(
            s.ReportItemOut(
                edits=question_edits_out(item.question),
                question_id=item.question.id,
                order=item.question.order,
                question=item.question.prompt,
                topic=item.question.topic,
                intent=item.question.intent,
                anchor=anchor_out(item.question.anchor),
                verdict=assessment.verdict.value,
                verdict_label_ko=VERDICT_LABELS_KO[assessment.verdict],
                professor_verdict=_verdict(item.professor_verdict),
                professor_verdict_label_ko=verdict_label(item.professor_verdict),
                professor_adjust=adjust_value(item.professor_adjust),
                professor_comment=item.professor_comment,
                summary=assessment.summary,
                summary_flags=list(assessment.flags),
                evidence_quotes=list(assessment.evidence_quotes),
                evidence=list(item.question.evidence),
                review_flags=list(item.question.flags),
                concepts_explained=list(assessment.concepts_explained),
                concepts_missing=list(assessment.concepts_missing),
                concepts_unasked=list(assessment.concepts_unasked),
                main_coverage=assessment.main_coverage,
                follow_up_coverage=assessment.follow_up_coverage,
                transcript=main.transcript,
                answer_audio_url=audio_url(session.id, item.question.id, item.main_turn.id, main),
                answer_duration_sec=main.duration_sec,
                turns=[_report_turn(session, item, t) for t in item.turns],
                tap=_tap_out(item),
                interjections=interjections_out(item.question),
                signals=[signal_out(x) for x in report.integrity.for_question(item.question.id)],
                goal_index=item.question.goal_index,
                goal=question_goal(item.question, goals),
                lens=item.question.lens.value if item.question.lens else None,
                criterion=(
                    s.CriterionBriefOut(
                        index=c.index,
                        title=c.title,
                        levels=levels_out(c.levels),
                        weight=_current_weight(weights, item.question.goal_index, c.weight),
                    )
                    if (c := item.question.criterion) is not None
                    else None
                ),
                basis=basis_out(item, assessment),
            )
        )
    integrity = report.integrity
    assert session.completed_at is not None
    return s.ReportOut(
        session_id=session.id,
        assignment_id=session.assignment_id,
        student_name=session.student_name,
        submission=submission_out(session.submission),
        created_at=session.created_at,
        completed_at=session.completed_at,
        overall=counts_out(report.overall),
        reviewed_count=session.reviewed_count,
        integrity=s.IntegrityOut(
            needs_check=integrity.needs_check,
            label=CHECK_RECOMMENDED_LABEL if integrity.needs_check else None,
            reasons=list(integrity.reasons),
        ),
        face_check=face_check_out(session),
        exam_mode=session.exam_mode.value,
        session_signals=[signal_out(x) for x in integrity.session_signals],
        items=items,
        disclaimer=report.disclaimer,
    )


OUTLINE_MAX_CODE_LINES = 160


def _page_marks(
    submission: Submission, anchors: list[tuple[str, Anchor]]
) -> list[s.PaperOutlineMarkOut]:
    index_of = {sheet.page: i for i, sheet in enumerate(submission.sheets)}
    return [
        s.PaperOutlineMarkOut(
            question_id=question_id,
            page=index_of[anchor.page],
            start=anchor.block - 1,
            span=1,
            box=list(anchor.box),
        )
        for question_id, anchor in anchors
        if isinstance(anchor, RegionAnchor) and anchor.page in index_of
    ]


def paper_outline_out(session: Session) -> s.PaperOutlineOut:
    """목록의 작은 종이 그림용 윤곽: 덩어리 길이와 질문이 짚은 자리만 담는다."""
    submission = session.submission
    anchors = [(item.question.id, item.question.anchor) for item in session.questions]
    pages: list[list[int]] = []
    indents: list[list[int]] = []
    marks: list[s.PaperOutlineMarkOut] = []
    if submission.material.value == "pages":
        marks = _page_marks(submission, anchors)
    elif submission.material.value == "document":
        numbers = sorted({c.page for c in submission.document_chunks})
        for index, number in enumerate(numbers):
            chunks = [c for c in submission.document_chunks if c.page == number]
            pages.append([len(c.text) for c in chunks])
            for question_id, anchor in anchors:
                if not isinstance(anchor, DocumentAnchor) or anchor.page != number:
                    continue
                at = next(
                    (i for i, c in enumerate(chunks) if c.paragraph == anchor.paragraph), None
                )
                if at is not None:
                    marks.append(
                        s.PaperOutlineMarkOut(question_id=question_id, page=index, start=at, span=1)
                    )
    else:
        asked = [a.path for _, a in anchors if isinstance(a, CodeAnchor)]
        files = [c for c in submission.code_chunks if c.path in asked]
        for index, chunk in enumerate(files):
            lines = chunk.lines[:OUTLINE_MAX_CODE_LINES]
            pages.append([len(line.strip()) for line in lines])
            indents.append([len(line) - len(line.lstrip()) for line in lines])
            for question_id, anchor in anchors:
                if not isinstance(anchor, CodeAnchor) or anchor.path != chunk.path:
                    continue
                start = anchor.line_start - chunk.first_line
                if 0 <= start < len(lines):
                    span = min(anchor.line_end - anchor.line_start + 1, len(lines) - start)
                    marks.append(
                        s.PaperOutlineMarkOut(
                            question_id=question_id, page=index, start=start, span=span
                        )
                    )
    return s.PaperOutlineOut(
        material=submission.material.value,
        pages=pages,
        indents=indents,
        marks=marks,
        sheets=paper_sheets(session),
    )


def session_list_item_out(session: Session) -> s.SessionListItemOut:
    report = session.report
    questions = []
    for item in session.questions:
        assessment = report.assessment_for(item.question.id) if report else None
        questions.append(
            s.SessionListQuestionOut(
                id=item.question.id,
                order=item.question.order,
                topic=item.question.topic,
                anchor_label=item.question.anchor.short_label(),
                ai_verdict=_verdict(assessment.verdict if assessment else None),
                professor_verdict=_verdict(item.professor_verdict),
                professor_adjust=adjust_value(item.professor_adjust),
                goal_index=item.question.goal_index,
                lens=item.question.lens.value if item.question.lens else None,
            )
        )
    status: Literal["scheduled", "done"] | None = (
        session.face_check.status.value if session.face_check else None
    )
    return s.SessionListItemOut(
        id=session.id,
        assignment_id=session.assignment_id,
        student_name=session.student_name,
        title=session.submission.title,
        source_kind=session.submission.source.kind.value,
        status=session.status.value,
        mode=session.mode.value,
        answers=session.answer_handling.value,
        exam_mode=session.exam_mode.value,
        created_at=session.created_at,
        completed_at=session.completed_at,
        progress=s.ProgressOut(done=session.done_count, total=len(session.questions)),
        verdict_counts=counts_out(report.overall) if report else None,
        reviewed_count=session.reviewed_count,
        needs_check=report.integrity.needs_check if report else None,
        face_check_status=status,
        questions=questions,
        paper=paper_outline_out(session),
    )


# ── 과제·반 전체 지도 ─────────────────────────────────────────────────────


def assignment_out(view: AssignmentView) -> s.AssignmentOut:
    a, stats = view.assignment, view.stats
    return s.AssignmentOut(
        id=a.id,
        course=a.course,
        title=a.title,
        instructions=a.instructions,
        goals=list(a.goals),
        criteria=[criterion_out(c) for c in a.criteria],
        review_mode=a.review_mode.value,
        exam_mode=a.exam_mode.value,
        mode=a.mode.value,
        created_at=a.created_at,
        sample_id=a.sample_id,
        join_path=f"/a/{a.id}",
        accepts=ACCEPTED_UPLOADS,
        stats=s.AssignmentStatsOut(
            students=stats.students,
            completed=stats.completed,
            reviewed=stats.reviewed,
            needs_check=stats.needs_check,
            awaiting_review=stats.awaiting_review,
        ),
        recording=recording_settings_out(a.recording),
        grading=grading_out(a),
        results=assignment_results_out(a, stats.ready),
    )


def review_queue_out(queue: ReviewQueue) -> s.ReviewOut:
    return s.ReviewOut(
        assignment_id=queue.assignment_id,
        waiting=queue.waiting,
        groups=[
            s.ReviewGroupOut(
                criterion=group.criterion.index,
                title=group.criterion.title,
                ask=group.criterion.blueprint.ask,
                items=[
                    s.ReviewItemOut(
                        edits=question_edits_out(item.question),
                        session_id=item.session.id,
                        student_name=item.session.student_name,
                        question_id=item.question.id,
                        prompt=item.question.prompt,
                        anchor=anchor_out(item.question.anchor),
                        lens=item.question.lens.value if item.question.lens else None,
                        flags=list(item.question.flags),
                        evidence=list(item.question.evidence),
                        approved=not item.session.is_awaiting_review,
                    )
                    for item in group.items
                ],
            )
            for group in queue.groups
        ],
    )


def _map_verdict(entry: MapEntry) -> s.MapVerdictValue:
    return entry.verdict.value if entry.verdict is not None else "pending"


def _map_place(
    entry: MapEntry,
) -> tuple[s.BlockKindValue | None, int | None, list[float] | None]:
    anchor = entry.item.question.anchor
    if isinstance(anchor, CodeAnchor):
        return None, None, None
    if isinstance(anchor, DocumentAnchor):
        return None, anchor.page, None
    return anchor.region_kind.value, anchor.page, list(anchor.box)


def class_map_out(data: ClassMap) -> s.ClassMapOut:
    goals: list[s.MapGoalOut] = []
    for row in data.goals:
        entries: list[s.MapEntryOut] = []
        for entry in row.entries:
            region_kind, page, box = _map_place(entry)
            entries.append(
                s.MapEntryOut(
                    session_id=entry.session.id,
                    student_name=entry.session.student_name,
                    question_id=entry.item.question.id,
                    verdict=_map_verdict(entry),
                    by_professor=entry.by_professor,
                    label=entry.item.question.anchor.short_label(),
                    region_kind=region_kind,
                    page=page,
                    box=box,
                )
            )
        goals.append(
            s.MapGoalOut(
                index=row.index,
                text=row.text,
                asked=len(row.entries),
                counts=s.MapCountsOut(
                    understood=row.count(Verdict.UNDERSTOOD),
                    partial=row.count(Verdict.PARTIAL),
                    not_explained=row.count(Verdict.NOT_EXPLAINED),
                    pending=row.count(None),
                ),
                entries=entries,
            )
        )
    students = []
    for student in data.students:
        marks = []
        for entry in student.entries:
            _, page, box = _map_place(entry)
            marks.append(
                s.MapMarkOut(
                    question_id=entry.item.question.id,
                    goal_index=entry.item.question.goal_index,
                    page=page,
                    box=box,
                    tone=_map_verdict(entry),
                )
            )
        students.append(
            s.MapStudentOut(
                session_id=student.session.id,
                student_name=student.session.student_name,
                status=student.session.status.value,
                needs_check=student.needs_check,
                sheets=paper_sheets(student.session),
                marks=marks,
            )
        )
    return s.ClassMapOut(assignment_id=data.assignment.id, goals=goals, students=students)
