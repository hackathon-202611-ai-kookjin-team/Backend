"""인용 없는 질문: 같은 곳·같은 각도를, 제출물의 값·용어를 하나도 말하지 않는 문장으로 묻는다.

근거가 확인되지 않은 질문("근거 확인 필요")을 교수 검수 없이 학생에게 내보내야 할 때 대신 쓴다.
문장이 사실을 단정하지 않으므로 지어낼 것이 없고, 근거 인용은 짚은 곳의 글에서 그대로 따 오며,
탭 과제는 질문이 짚은 곳을 다시 찾게 한다.
"""

from __future__ import annotations

from dataclasses import replace

from app.domain.glossary import Glossary
from app.domain.question import Lens, QuestionDraft
from app.domain.submission import CodeAnchor, DocumentAnchor, RegionAnchor, Submission
from app.infrastructure.ai.claude_questions import safe_tap
from app.infrastructure.ai.interjections import build_interjections
from app.infrastructure.ai.page_questions import (
    FOLLOW_UP_HINTS,
    LENS_CONCEPTS,
    LENS_INTENTS,
    TEXT_PLAIN,
    clip,
    key_sentence,
    plain_draft,
)

CODE_PLAIN: dict[Lens, str] = {
    Lens.EVIDENCE: "표시한 부분을 이렇게 작성한 근거는 무엇인가요? 이 코드가 맡은 역할과 함께 설명해 주세요.",
    Lens.PROCESS: "표시한 부분이 어떤 순서로 동작하는지, 들어온 값이 결과가 되기까지 따라가며 설명해 주세요.",
    Lens.WHAT_IF: "표시한 부분을 빼거나 바꾸면 프로그램의 결과가 어떻게 달라지는지 설명해 주세요.",
    Lens.CONNECTION: "표시한 부분이 프로그램의 다른 부분과 어떻게 이어지는지, 무엇을 받아 무엇을 넘기는지 설명해 주세요.",
    Lens.ALTERNATIVE: "표시한 부분을 다른 방식으로도 만들 수 있었을까요? 지금 방식을 고른 이유와 그 대가를 말해 주세요.",
}  # fmt: skip
DEFAULT_LENS = Lens.PROCESS


class TemplatePlainQuestionWriter:
    """`PlainQuestionWriter` 구현."""

    def plain(self, submission: Submission, draft: QuestionDraft) -> QuestionDraft:
        anchor = draft.anchor
        lens = draft.lens or DEFAULT_LENS
        if isinstance(anchor, RegionAnchor):
            rewritten = plain_draft(submission, replace(draft, lens=lens))
        else:
            if isinstance(anchor, CodeAnchor):
                prompt = CODE_PLAIN[lens]
                lines = [line.text.strip() for line in anchor.snippet if line.text.strip()]
                inside = [
                    line.text.strip()
                    for line in anchor.snippet
                    if anchor.line_start <= line.number <= anchor.line_end and line.text.strip()
                ]
                evidence = clip((inside or lines or [anchor.path])[0])
            else:
                assert isinstance(anchor, DocumentAnchor)
                prompt = TEXT_PLAIN[lens].format(where="표시한 문단")
                text = submission.anchor_text(anchor)
                evidence = clip(key_sentence(text) or text)
            rewritten = replace(
                draft,
                prompt=prompt,
                tap_task=safe_tap(submission, anchor) or draft.tap_task,
                lens=lens,
                evidence=(evidence,),
            )
        concepts = (LENS_CONCEPTS[lens],)
        return replace(
            rewritten,
            intent=LENS_INTENTS[lens],
            concepts=concepts,
            follow_up_hint=FOLLOW_UP_HINTS[lens],
            interjections=build_interjections(
                anchor, concepts, Glossary.from_submission(submission)
            ),
            script=None,  # 문장이 바뀌면 시연 대본의 답과 맞지 않는다
        )
