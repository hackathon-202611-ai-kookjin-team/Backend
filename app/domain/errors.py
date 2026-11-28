"""도메인 규칙 위반을 나타내는 예외.

예외는 '무엇이 잘못되었는가'만 표현한다. HTTP 상태 코드나 사용자에게 보여 줄
한국어 문구는 바깥 계층(api)이 이 타입을 보고 결정한다.
"""

from __future__ import annotations


class DomainError(Exception):
    """모든 도메인 예외의 기반 클래스."""


class InvalidSessionError(DomainError):
    """세션을 만들 수 없는 입력(빈 이름, 질문 개수·순서 오류 등)."""


class InvalidAssignmentError(DomainError):
    """과제를 만들 수 없는 입력(빈 제목, 확인하고 싶은 것 개수 등). 메시지는 사용자용 문장."""


class InvalidJudgmentError(DomainError):
    """교수 판정의 세부 조정·한마디가 허용 범위 밖이다. 메시지는 사용자용 문장."""


class AnchorNotFoundError(DomainError):
    """제출물에 존재하지 않는 위치(파일·줄·쪽·문단)를 가리켰다."""


class QuestionNotFoundError(DomainError):
    """세션에 없는 질문 id."""


class TurnNotFoundError(DomainError):
    """질문에 없는 턴 id(이미 다시 만들어져 사라진 꼬리질문 포함)."""


class InvalidTransitionError(DomainError):
    """상태 머신이 허용하지 않는 전이를 시도했다."""


class SessionCompletedError(InvalidTransitionError):
    """이미 완료된 세션의 답변을 바꾸려 했다."""


class QuestionOutOfOrderError(InvalidTransitionError):
    """앞 질문을 끝내지 않고 다음 질문을 시작하려 했다."""


class TurnNotAnswerableError(InvalidTransitionError):
    """지금 답할 수 없는 턴이다(이미 지나간 턴, 다음 턴이 진행된 뒤의 재녹음 등)."""


class SessionNotReadyError(InvalidTransitionError):
    """아직 끝나지 않은 질문이 있어 세션을 완료할 수 없다."""


class ReportNotReadyError(DomainError):
    """세션이 완료되지 않아 리포트가 없다."""


class AttemptLimitExceededError(DomainError):
    """질문당 한 번뿐인 재녹음을 이미 썼다."""


class AnswerTooLongError(DomainError):
    """답변 길이가 턴의 제한 시간(+유예)을 넘었다."""


class EmptyAnswerError(DomainError):
    """답변 내용이 비어 있다."""


class InvalidTelemetryError(DomainError):
    """클라이언트가 보낸 타이밍 정보가 형식에 맞지 않는다."""


class TapAlreadyRecordedError(InvalidTransitionError):
    """탭 과제는 질문당 한 번만 할 수 있다."""


class InvalidTapSelectionError(DomainError):
    """탭 과제 보기에 없는 항목을 골랐다."""


class InvalidObservationError(DomainError):
    """클라이언트 관찰 값이 형식에 맞지 않는다."""


class PairingTokenInvalidError(DomainError):
    """없거나, 이미 쓰였거나, 만료된 페어링 토큰."""


class AwaitingReviewError(InvalidTransitionError):
    """교수가 질문을 검수하기 전이라 아직 답할 수 없다."""


class QuestionLockedError(InvalidTransitionError):
    """응시가 시작된 뒤라 질문을 다시 만들거나 고칠 수 없다."""
