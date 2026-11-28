from __future__ import annotations

from dataclasses import dataclass

from app.application.errors import AudioNotFoundError
from app.application.ports import AudioClip, AudioStore, SessionRepository


@dataclass(frozen=True, slots=True)
class GetAnswerAudioQuery:
    session_id: str
    question_id: str
    turn_id: str
    attempt: int | None = None  # None이면 유효한(마지막) 시도


class GetAnswerAudio:
    """교수가 학생 답변 원본을 다시 들을 수 있도록 저장된 오디오를 돌려준다."""

    def __init__(self, *, repository: SessionRepository, audio_store: AudioStore) -> None:
        self._repository = repository
        self._audio_store = audio_store

    def execute(self, query: GetAnswerAudioQuery) -> AudioClip:
        turn = (
            self._repository.get(query.session_id).progress(query.question_id).turn(query.turn_id)
        )
        if query.attempt is None:
            attempt = turn.latest
        else:
            attempt = next((a for a in turn.attempts if a.number == query.attempt), None)
        clip = self._audio_store.get(attempt.audio_id) if attempt and attempt.audio_id else None
        if clip is None:
            raise AudioNotFoundError("저장된 오디오가 없습니다")
        return clip
