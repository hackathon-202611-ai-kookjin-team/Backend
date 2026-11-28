"""넘겨줘 테스트용 작은 demo.json(실제 시연 데이터와 따로, pytest의 tmp 폴더에 쓴다)과 고정 시계."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

LIVE_ANSWER = "보통은 건축과로 보내요. 그런데 도로를 점용한 경우는 건설과로 넘겨요."
LIVE_FOLLOW_UP = "'보통은'이라고 하셨는데, 건축과로 보내지 않은 때는 어떤 경우였나요?"
LIVE_SENTENCE = "도로를 점용한 위반건축물 민원은 건축과가 아니라 건설과로 이관한다."
LIVE_PROMPT = (
    "지침에는 '접수 후 3일 이내 소관 부서로 이관한다'고 돼 있는데, "
    "어느 부서로 보낼지 애매했던 민원이 있었나요?"
)
SUCCESSOR_ASK = "도로를 점용한 위반건축물 민원은 어디로 보내요?"
SUCCESSOR_ANSWER = "도로를 점용한 위반건축물 민원은 건설과로 이관합니다."
FORWARD_ASK = "불법 주차 차량 견인은 누가 해요?"
TASK_1 = "위반건축물 민원 접수·이관"
TASK_2 = "이행강제금 부과"

DEMO: dict[str, Any] = {
    "version": 1,
    "title": "○○구청 건축과 · 위반건축물 민원",
    "owner_name": "한도윤",
    "departure_in_days": 12,
    "questions_per_day": 2,
    "documents": [
        {"key": "duty", "file": "업무분장표.pdf", "name": "업무분장표.hwp", "kind": "duty_table"},
        {
            "key": "manual",
            "file": "처리지침.pdf",
            "name": "위반건축물_처리지침.pdf",
            "kind": "manual",
        },
    ],
    "tasks": [{"key": "t1", "name": TASK_1}, {"key": "t2", "name": TASK_2}],
    "questions": [
        {
            "key": "q1",
            "task": "t1",
            "kind": "people",
            "day": 1,
            "prompt": "지침에는 '관계 부서와 협의한다'고 돼 있는데, 주로 어느 부서의 누구와 협의하세요?",
            "anchor": {
                "document": "manual",
                "page": 1,
                "excerpt": "필요하면 관계 부서와 협의한다.",
            },
        },
        {
            "key": "q2",
            "task": "t2",
            "kind": "schedule",
            "day": 1,
            "prompt": "이행강제금은 해마다 언제 부과하세요?",
            "anchor": None,
        },
        {
            "key": "q3",
            "task": "t1",
            "kind": "mistake",
            "day": 2,
            "prompt": "이관할 때 처음 맡은 사람이 자주 하는 실수는 무엇인가요?",
            "anchor": None,
        },
        {
            "key": "q4",
            "task": "t2",
            "kind": "people",
            "day": 2,
            "prompt": "이행강제금 부과는 어느 부서와 협의하세요?",
            "anchor": None,
        },
        {
            "key": "q9",
            "task": "t1",
            "kind": "exception",
            "day": 3,
            "prompt": LIVE_PROMPT,
            "anchor": {
                "document": "manual",
                "page": 1,
                "excerpt": "접수 후 3일 이내 소관 부서로 이관한다.",
            },
        },
        {
            "key": "q5",
            "task": "t2",
            "kind": "exception",
            "day": 3,
            "prompt": "이행강제금을 절차대로 부과하기 애매했던 경우가 있었나요?",
            "anchor": None,
        },
        {
            "key": "q6",
            "task": "t1",
            "kind": "schedule",
            "day": 4,
            "prompt": "위반건축물 민원은 해마다 몰리는 시기가 있나요?",
            "anchor": None,
        },
        {
            "key": "q7",
            "task": "t2",
            "kind": "mistake",
            "day": 4,
            "prompt": "이행강제금 부과에서 자주 하는 실수는 무엇인가요?",
            "anchor": None,
        },
    ],
    "answers": [
        {
            "question": "q1",
            "turns": [
                {"transcript": "보통은 담당자한테 물어봐요."},
                {
                    "prompt": "'담당자한테'라고 하셨는데, 어느 부서의 어떤 직책인가요?",
                    "quote": "담당자한테",
                    "transcript": "도로관리팀 주무관에게 물어봐요.",
                },
            ],
        },
        {"question": "q2", "turns": [{"transcript": "매년 3월에 부과해요."}]},
        {
            "question": "q3",
            "turns": [{"transcript": "처음에는 이관 공문 번호를 빠뜨리는 실수를 많이 해요."}],
        },
        {"question": "q4", "turns": [{"transcript": "세무과 담당 주무관과 협의해요."}]},
    ],
    "sentences": [
        {
            "key": "s1",
            "task": "t1",
            "section": "people",
            "text": "관계 부서 협의는 도로관리팀 주무관에게 한다.",
            "basis": [{"question": "q1", "turn": 1, "quote": "도로관리팀 주무관"}],
        },
        {
            "key": "s2",
            "task": "t2",
            "section": "schedule",
            "text": "이행강제금은 매년 3월에 부과한다.",
            "basis": [{"question": "q2", "turn": 0, "quote": "매년 3월에 부과"}],
        },
        {
            "key": "s3",
            "task": "t1",
            "section": "mistakes",
            "text": "이관 공문에 번호를 빠뜨리지 않는다.",
            "basis": [{"question": "q3", "turn": 0, "quote": "이관 공문 번호를 빠뜨리는"}],
        },
        {
            "key": "s4",
            "task": "t2",
            "section": "people",
            "text": "이행강제금은 세무과 담당 주무관과 협의한다.",
            "basis": [{"question": "q4", "turn": 0, "quote": "세무과 담당 주무관"}],
        },
    ],
    "live": [
        {
            "question": "q9",
            "turns": [
                {"transcript": LIVE_ANSWER},
                {
                    "prompt": LIVE_FOLLOW_UP,
                    "quote": "보통은",
                    "transcript": "도로를 점용했으면 건설과예요.",
                },
            ],
            "sentences": [
                {
                    "key": "s20",
                    "task": "t1",
                    "section": "exceptions",
                    "text": LIVE_SENTENCE,
                    "basis": [
                        {
                            "question": "q9",
                            "turn": 0,
                            "quote": "도로를 점용한 경우는 건설과로 넘겨요",
                        }
                    ],
                }
            ],
        }
    ],
    "successor": [
        {
            "ask": SUCCESSOR_ASK,
            "match": ["도로", "점용"],
            "answer": SUCCESSOR_ANSWER,
            "sentences": ["s20"],
        }
    ],
    "successor_forward_example": FORWARD_ASK,
}


def write_demo(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "demo.json").write_text(json.dumps(DEMO, ensure_ascii=False), encoding="utf-8")
    (folder / "업무분장표.pdf").write_bytes(b"%PDF-duty")
    (folder / "처리지침.pdf").write_bytes(b"%PDF-manual")
    return folder


class HandoverClock:
    """고정 시계: 2026-12-03 10:00 (Asia/Seoul). 부를 때마다 1초씩만 간다."""

    def __init__(self) -> None:
        self.current = datetime(2026, 12, 3, 1, 0, tzinfo=UTC)

    def now(self) -> datetime:
        self.current += timedelta(seconds=1)
        return self.current
