"""애플리케이션 계층 예외 — 유스케이스 실행 중 발생하는, 도메인 규칙 밖의 실패."""

from __future__ import annotations


class ApplicationError(Exception):
    """모든 애플리케이션 예외의 기반 클래스."""


class SessionNotFoundError(ApplicationError):
    pass


class AssignmentNotFoundError(ApplicationError):
    pass


class PageNotFoundError(ApplicationError):
    """세션 제출물에 없는 쪽이거나 쪽 그림이 보관소에 없다."""


class ConcurrentUpdateError(ApplicationError):
    """같은 세션을 동시에 수정하려 했다(낙관적 잠금 충돌)."""


class UnsupportedSourceError(ApplicationError):
    """등록된 로더가 없는 제출물 종류."""


class InvalidSourceError(ApplicationError):
    """제출물 입력이 잘못되었다(URL 형식, 손상된 PDF, 용량 초과 등)."""


class SourceNotFoundError(ApplicationError):
    """제출물을 찾을 수 없다(없는 저장소·샘플)."""


class SourceUnavailableError(ApplicationError):
    """외부 저장소에 일시적으로 접근할 수 없다(네트워크, rate limit)."""


class EmptySourceError(ApplicationError):
    """제출물에서 질문을 만들 만한 내용을 찾지 못했다."""


class QuestionGenerationError(ApplicationError):
    """질문을 필요한 개수만큼 만들지 못했다."""


class GenerationInterruptedError(ApplicationError):
    """질문을 만드는 도중 서버가 꺼졌거나 제한 시간을 넘겼다(다시 시도할 수 있다)."""


class AnswerInProgressError(ApplicationError):
    """같은 턴의 답을 이미 처리하고 있다(두 번 눌렀거나 다시 보냈다)."""


class TypedAnswerNotAllowedError(ApplicationError):
    """현재 모드에서는 타이핑 답변이 허용되지 않는다."""


class InvalidAnswerInputError(ApplicationError):
    """오디오와 텍스트 중 정확히 하나가 필요하다, 또는 오디오가 잘못되었다."""


class TranscriptionError(ApplicationError):
    """음성 인식에 실패했다."""


class SpeechSynthesisError(ApplicationError):
    """질문을 소리로 만들지 못했다(시험은 글로 계속한다)."""


class SpeechNotAvailableError(ApplicationError):
    """읽어 줄 소리가 없다: 음성 합성이 꺼져 있거나 실패했거나, 아직 볼 수 없는 질문이다."""


class AudioNotFoundError(ApplicationError):
    """요청한 답변에 저장된 오디오가 없다(타이핑 답변이거나 아직 답하지 않음)."""


class SessionUnauthorizedError(ApplicationError):
    """학생 API에 세션 토큰이 없다."""


class SessionForbiddenError(ApplicationError):
    """세션 토큰이 이 응시의 것이 아니다."""


class UploadUnauthorizedError(ApplicationError):
    """측면 카메라 업로드 토큰이 없거나 이 세션의 것이 아니다."""


class FrameNotFoundError(ApplicationError):
    pass


class InvalidFrameError(ApplicationError):
    """지원하지 않는 이미지 형식이거나 비어 있다."""


class CriterionNotFoundError(ApplicationError):
    """과제에 없는 기준 번호(0부터)."""


class ResultNotAvailableError(ApplicationError):
    """학생이 볼 수 있는 결과가 아니다(공개 전·판단 전·답 보이기를 끔·없는 녹음)."""


class CourseNotFoundError(ApplicationError):
    """그 이름(과제의 `course`)으로 낸 과제가 하나도 없다."""


class NoteNotFoundError(ApplicationError):
    """수업 노트에 없는 강조한 내용 id."""
