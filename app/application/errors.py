"""애플리케이션 계층 예외 — 유스케이스 실행 중 발생하는, 도메인 규칙 밖의 실패."""

from __future__ import annotations


class ApplicationError(Exception):
    """모든 애플리케이션 예외의 기반 클래스."""


class PageNotFoundError(ApplicationError):
    """문서에 없는 쪽이거나 쪽 그림이 보관소에 없다."""


class ConcurrentUpdateError(ApplicationError):
    """같은 인수인계를 동시에 수정하려 했다(낙관적 잠금 충돌)."""


class InvalidSourceError(ApplicationError):
    """올린 문서가 잘못되었다(손상된 파일, 지원하지 않는 형식, 용량 초과 등)."""


class SourceUnavailableError(ApplicationError):
    """필요한 자료·도구를 지금 쓸 수 없다(시연 데이터가 없음 등)."""


class EmptySourceError(ApplicationError):
    """올린 문서에서 읽을 내용을 찾지 못했다."""


class InvalidAnswerInputError(ApplicationError):
    """녹음과 글 중 하나가 필요하다, 또는 녹음이 잘못되었다."""


class TranscriptionError(ApplicationError):
    """음성 인식에 실패했다."""


class SpeechSynthesisError(ApplicationError):
    """질문을 소리로 만들지 못했다(인터뷰는 글로 계속한다)."""


class SpeechNotAvailableError(ApplicationError):
    """읽어 줄 소리가 없다: 음성 합성이 꺼져 있거나 실패했다."""


class AudioNotFoundError(ApplicationError):
    """요청한 답에 저장된 녹음이 없다(타자 답이거나 아직 답하지 않음)."""
