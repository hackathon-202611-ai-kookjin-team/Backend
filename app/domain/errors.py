"""도메인 규칙 위반을 나타내는 예외.

예외는 '무엇이 잘못되었는가'만 표현한다. HTTP 상태 코드나 사용자에게 보여 줄
한국어 문구는 바깥 계층(api)이 이 타입을 보고 결정한다.
"""

from __future__ import annotations


class DomainError(Exception):
    """모든 도메인 예외의 기반 클래스."""


class QuestionNotFoundError(DomainError):
    """인수인계에 없는 질문 id."""


class TurnNotFoundError(DomainError):
    """질문에 없는 턴 id(이미 다시 만들어져 사라진 꼬리질문 포함)."""


class InvalidTransitionError(DomainError):
    """상태 머신이 허용하지 않는 전이를 시도했다."""


class TurnNotAnswerableError(InvalidTransitionError):
    """지금 답할 수 없는 턴이다(이미 지나간 턴, 다음 턴이 진행된 뒤의 재녹음 등)."""


class EmptyAnswerError(DomainError):
    """답변 내용이 비어 있다."""
