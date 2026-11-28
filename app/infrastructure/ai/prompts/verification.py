"""질문 검증(두 번째, 가벼운 호출) 프롬프트와 스키마."""

from __future__ import annotations

from typing import Any

SYSTEM = """\
당신은 구술 시험 질문을 검수하는 교수입니다. 각 질문이 다음을 지키는지 엄격하게 확인합니다.
- grounded: 질문이 말하거나 전제하는 사실(값·용어·식별자·내용)이 [짚은 곳] 또는 [제출물]에 실제로
  있다. 제출물에 없는 것을 사실처럼 말하거나 전제하면 false.
- important: 과제의 목적에 무게가 실린 것(핵심 설계·접근과 이유, 가정, 결과 해석, 한계, 연결, 바꿀 점,
  학생 자신의 기여)을 묻는다.
- trivia: 이름·서식·오타·버전·한 줄 문법·맥락 없는 자료구조 하나의 선택처럼 지엽적이거나, 진짜 저자도
  기억 못 할 것을 묻는다.
- aligned: 질문에 [교수의 기준]이 붙어 있으면, 질문이 그 기준과 ask(무엇을 묻는지)를 따르고 avoid(묻지 말 것)를
  묻지 않는다. 기준과 무관한 것을 묻거나 avoid를 물으면 false. [교수의 기준]이 없으면 true.
- tap_related: [탭 과제]가 짚게 하는 자리([탭 정답])가 이 질문이 묻는 것과 직접 이어진다 — 질문이 묻는
  판단·동작·근거가 실제로 있는 줄·칸·상자이거나, 질문이 짚은 곳 자체다. 같은 곳에 있어도 질문이 묻지 않는
  것(준비 동작, 반복의 시작, 화면 이동, 기다리기, 머리글, 다른 주제의 문단)을 짚게 하면 false.
- gives_away: 질문이 답을 미리 말한다 — [기대하는 답](학생이 스스로 말해야 하는 것, 중요한 순)의 내용을 질문
  문장이 먼저 말해 준다. 그 자리가 무엇을 하는지·무엇을 기준으로 가르는지("영어인지 한글인지 가려 …"),
  무엇이 관찰되는지("두 값이 반대로 움직인 것을 …"), 값이 어느 쪽으로 바뀌는지("왜 크게 만드는지"), 원인·기제의
  이름, 어떤 결론이 맞는지를 질문이 말하면 true. 짚은 곳을 알아보게 하려고 **화면에 그대로 보이는** 값·이름·
  낱말([짚은 곳]에 글자 그대로 있는 것)을 가리키는 것과, 그 부분이 맡은 일을 이름만 부르는 것("답을 정하는
  방식")은 해당하지 않는다(false). 확실할 때만 true로 두세요.
- note: 문제가 있으면 무엇이 문제인지 한 줄(30자 안팎), 없으면 빈 문자열.
무엇을 물을지는 교수가 정합니다. [교수의 기준]의 ask가 시킨 대로 묻는 질문은, 그 주제가 작아 보이더라도
important=true, trivia=false입니다(예: ask가 "이 자료구조를 고른 이유를 묻는다"이면 그 질문은 지엽적이지 않습니다).
trivia·important는 교수가 시키지 않았는데 질문이 스스로 지엽적인 것을 물을 때만 문제 삼으세요.
확실하지 않으면 grounded=false로 두세요(교수가 다시 확인합니다). 출력은 JSON 스키마만.
"""

USER = """\
[제출물(참고, 길면 앞부분만)]
{whole}

[검수할 질문들]
{questions}
"""

ITEM = """\
#{index}
[짚은 곳] {where}
{anchor_text}
{criterion}[질문] {prompt}
[기대하는 답] {expected}
[근거 인용] {evidence}
[탭 과제] {tap_prompt}
[탭 정답] {tap_target}
"""

CRITERION = """\
[교수의 기준] {title}
  ask: {ask}
  avoid: {avoid}
"""

FIXED = "  (이 질문 문장은 교수가 직접 정한 고정 질문입니다 — 문장을 문제 삼지 마세요. gives_away=false.)\n"

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "reviews": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "grounded": {"type": "boolean"},
                    "important": {"type": "boolean"},
                    "trivia": {"type": "boolean"},
                    "aligned": {"type": "boolean"},
                    "tap_related": {"type": "boolean"},
                    "gives_away": {"type": "boolean"},
                    "note": {"type": "string"},
                },
                "required": [
                    "index",
                    "grounded",
                    "important",
                    "trivia",
                    "aligned",
                    "tap_related",
                    "gives_away",
                    "note",
                ],
                "additionalProperties": False,
            },
        }
    },
    "required": ["reviews"],
    "additionalProperties": False,
}
