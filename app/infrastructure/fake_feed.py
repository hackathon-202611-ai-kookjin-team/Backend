"""체험용 화면·웹캠·측면 카메라 프레임과 관찰 흉내(Pillow로 그린 자리표시 이미지).

교수 화면의 3채널 증거 보기를 네트워크·카메라 없이 시연하기 위한 것이다.
실서비스에서는 쓰이지 않는다.
"""

from __future__ import annotations

import io
from functools import lru_cache

from PIL import Image, ImageDraw

from app.application.ports import ExamFeed, SimulatedFrame
from app.domain.answer import ClientTelemetry, TurnKind
from app.domain.exam import ChannelKind, Observation, ObservationKind
from app.domain.question import Question
from app.domain.session import DemoScenario

SIZE = (320, 180)
INTERVALS_MS = {
    ChannelKind.SCREEN: 3_000,
    ChannelKind.WEBCAM: 2_000,
    ChannelKind.SIDE_CAMERA: 2_000,
}
BACKGROUNDS = {
    ChannelKind.SCREEN: (236, 240, 245),
    ChannelKind.WEBCAM: (52, 58, 64),
    ChannelKind.SIDE_CAMERA: (88, 76, 64),
}
GAZE_OFF_MS = 6_000

# 낭독 시나리오에서 본 답변 중 관찰이 생기는 시각(질문 표시 기준 ms)
RELAYED_EVENTS: dict[int, tuple[tuple[ObservationKind, ChannelKind, int, str], ...]] = {
    1: (
        (
            ObservationKind.SECOND_DEVICE,
            ChannelKind.SIDE_CAMERA,
            11_000,
            "책상 위 휴대폰 화면이 켜져 있음",
        ),
        (
            ObservationKind.GAZE_OFF_WHILE_SPEAKING,
            ChannelKind.WEBCAM,
            13_000,
            "말하는 동안 시선이 오른쪽 아래",
        ),
    ),
    2: (
        (ObservationKind.GAZE_OFF_WHILE_SPEAKING, ChannelKind.WEBCAM, 12_500, "시선이 화면 아래쪽"),
    ),
    3: ((ObservationKind.SECOND_DEVICE, ChannelKind.SIDE_CAMERA, 12_500, "노트북 옆 태블릿 화면"),),
}


def _clock(ms: int) -> str:
    total = max(0, ms // 1000)
    return f"{total // 60}:{total % 60:02d}"


@lru_cache(maxsize=512)
def _render(channel: ChannelKind, label: str, second_device: bool, gaze_off: bool) -> bytes:
    image = Image.new("RGB", SIZE, BACKGROUNDS[channel])
    draw = ImageDraw.Draw(image)
    if channel is ChannelKind.SCREEN:
        draw.rectangle((10, 24, 310, 170), fill=(255, 255, 255), outline=(180, 186, 196))
        for row in range(8):
            width = 120 + (row * 37) % 160
            draw.rectangle((24, 36 + row * 16, 24 + width, 44 + row * 16), fill=(200, 208, 220))
    elif channel is ChannelKind.WEBCAM:
        draw.ellipse((120, 30, 200, 120), fill=(224, 188, 160))
        dx = 10 if gaze_off else 0
        dy = 8 if gaze_off else 0
        for eye_x in (142, 178):
            draw.ellipse((eye_x - 6, 62, eye_x + 6, 74), fill=(255, 255, 255))
            draw.ellipse(
                (eye_x - 3 + dx, 65 + dy // 2, eye_x + 3 + dx, 71 + dy // 2), fill=(30, 30, 30)
            )
        draw.rectangle((100, 120, 220, 180), fill=(70, 110, 160))
    else:
        draw.rectangle((0, 120, 320, 180), fill=(120, 96, 72))  # 책상
        draw.rectangle((40, 60, 200, 128), fill=(40, 44, 52))  # 노트북 화면
        draw.rectangle((30, 126, 210, 134), fill=(150, 150, 156))
        if second_device:
            draw.rectangle((236, 92, 276, 150), fill=(20, 20, 24), outline=(240, 240, 240))
            draw.rectangle((240, 98, 272, 144), fill=(90, 160, 230))
            draw.text((222, 152), "2nd device", fill=(255, 230, 120))
    draw.text((8, 6), label, fill=(255, 80, 80) if (second_device or gaze_off) else (120, 120, 120))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=70)
    return buffer.getvalue()


class FakeExamFeedSimulator:
    """`ExamFeedSimulator` 구현."""

    def simulate(
        self,
        scenario: DemoScenario,
        question: Question,
        turn_kind: TurnKind,
        telemetry: ClientTelemetry,
        duration_sec: float,
    ) -> ExamFeed:
        origin = telemetry.origin_ms or 0
        end = origin + int(duration_sec * 1000) + 1_000
        events: tuple[tuple[ObservationKind, ChannelKind, int, str], ...] = ()
        if scenario is DemoScenario.RELAYED and turn_kind is TurnKind.MAIN:
            events = RELAYED_EVENTS.get(question.order, ())
        observations = tuple(
            Observation(channel=channel, at_ms=origin + offset, kind=kind, detail=detail)
            for kind, channel, offset, detail in events
        )
        device_from = min(
            (o.at_ms for o in observations if o.kind is ObservationKind.SECOND_DEVICE),
            default=None,
        )
        gaze_from = [
            o.at_ms for o in observations if o.kind is ObservationKind.GAZE_OFF_WHILE_SPEAKING
        ]

        frames: list[SimulatedFrame] = []
        for channel, interval in INTERVALS_MS.items():
            for at in range(origin, end, interval):
                second_device = (
                    channel is ChannelKind.SIDE_CAMERA
                    and device_from is not None
                    and at >= device_from
                )
                gaze_off = channel is ChannelKind.WEBCAM and any(
                    start <= at <= start + GAZE_OFF_MS for start in gaze_from
                )
                label = f"{channel.value.upper()} Q{question.order} {_clock(at - origin)}"
                frames.append(
                    SimulatedFrame(
                        channel=channel,
                        at_ms=at,
                        content=_render(channel, label, second_device, gaze_off),
                    )
                )
        return ExamFeed(frames=tuple(frames), observations=observations)
