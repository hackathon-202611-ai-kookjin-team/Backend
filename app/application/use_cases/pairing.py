"""측면 카메라(휴대폰) 페어링: PC에서 QR용 일회용 토큰 발급 → 휴대폰이 토큰을 업로드 토큰으로 교환."""

from __future__ import annotations

from app.application.errors import SessionNotFoundError
from app.application.ports import (
    Clock,
    IdGenerator,
    PairingStore,
    PresenceTracker,
    SessionRepository,
    TokenGenerator,
)
from app.domain.errors import PairingTokenInvalidError
from app.domain.exam import PAIR_TOKEN_TTL, ChannelKind, DeviceBinding, PairToken


class CreatePairing:
    def __init__(
        self,
        *,
        repository: SessionRepository,
        pairing: PairingStore,
        tokens: TokenGenerator,
        clock: Clock,
    ) -> None:
        self._repository = repository
        self._pairing = pairing
        self._tokens = tokens
        self._clock = clock

    def execute(self, session_id: str) -> PairToken:
        if not self._repository.exists(session_id):
            raise SessionNotFoundError(f"세션 {session_id}을(를) 찾을 수 없습니다")
        token = PairToken(
            token=self._tokens.new_token(),
            session_id=session_id,
            expires_at=self._clock.now() + PAIR_TOKEN_TTL,
        )
        self._pairing.save_token(token)
        return token


class RedeemPairing:
    """페어링 토큰은 한 번만 쓸 수 있다. 성공하면 기기 id와 업로드 토큰을 준다."""

    def __init__(
        self,
        *,
        pairing: PairingStore,
        presence: PresenceTracker,
        ids: IdGenerator,
        tokens: TokenGenerator,
        clock: Clock,
    ) -> None:
        self._pairing = pairing
        self._presence = presence
        self._ids = ids
        self._tokens = tokens
        self._clock = clock

    def execute(self, pair_token: str) -> DeviceBinding:
        token = self._pairing.take_token(pair_token)
        if token is None:
            raise PairingTokenInvalidError("없거나 이미 사용된 페어링 토큰입니다")
        now = self._clock.now()
        token.ensure_usable(now)
        device = DeviceBinding(
            device_id=self._ids.new_id(),
            session_id=token.session_id,
            upload_token=self._tokens.new_token(),
            paired_at=now,
        )
        self._pairing.save_device(device)
        self._presence.touch(token.session_id, ChannelKind.SIDE_CAMERA, now)
        return device
