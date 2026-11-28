"""디스크 저장소: 왕복, 필드가 늘거나 줄어도 읽기, 깨진 파일만 비켜 두기, 동시 쓰기, 예전 형식 옮겨 적기."""

from __future__ import annotations

import pickle
import sys
import threading
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.application.ports import AudioClip
from app.domain.assignment import Assignment
from app.domain.exam import ChannelKind, DeviceBinding, ExamMode, Frame, PairToken
from app.domain.grading import GradingSettings
from app.domain.profile import ProfessorProfile
from app.domain.question import QuestionEdit, QuestionEditKind
from app.domain.rubric import Criterion
from app.domain.session import SessionMode
from app.infrastructure.file_stores import (
    LEGACY_SCHEMA,
    MAGIC,
    SCHEMA_FILE,
    FileAssignmentRepository,
    FileAudioStore,
    FileFrameStore,
    FilePageImageStore,
    FilePairingStore,
    FileProfileStore,
    FileSessionRepository,
    PickleFolder,
    named_dumps,
    named_loads,
    prepare_data_dir,
)
from tests.conftest import make_session

NOW = datetime(2026, 11, 26, tzinfo=UTC)
HERE = sys.modules[__name__]


def assignment(assignment_id: str = "a1") -> Assignment:
    return Assignment.create(
        assignment_id=assignment_id,
        course="c",
        title="t",
        instructions="i",
        criteria=(Criterion.of(0, "기준"),),
        exam_mode=ExamMode.VOICE_ONLY,
        mode=SessionMode.DEMO,
        created_at=NOW,
    )


def test_everything_written_is_read_back_equal_after_a_restart(tmp_path: Path) -> None:
    root = prepare_data_dir(tmp_path)
    session = make_session()
    sessions = FileSessionRepository(root / "sessions")
    sessions.add(session)
    session.student_name = "고친 이름"
    sessions.save(session)
    FileAssignmentRepository(root / "assignments").add(assignment())
    FileProfileStore(root / "profile").save(ProfessorProfile(school="새빛대학교"))
    clip = AudioClip(content=b"\\x00\\x01", filename="a.webm", content_type="audio/webm")
    FileAudioStore(root / "audio").put("clip1", clip)
    FilePageImageStore(root / "pages").put("k-1", b"\\x89PNG")
    frame = Frame("f1", session.id, ChannelKind.WEBCAM, 1000, "image/jpeg", b"jpg", NOW)
    FileFrameStore(root / "frames").put(frame)

    root = prepare_data_dir(tmp_path)  # 다시 켠다
    again = FileSessionRepository(root / "sessions").get(session.id)
    assert again == session and again.version == 1
    assert again.questions[0].question.anchor == session.questions[0].question.anchor
    assert FileAssignmentRepository(root / "assignments").get("a1") == assignment()
    stored = FileProfileStore(root / "profile").get()
    assert stored is not None and stored.school == "새빛대학교"
    assert FileAudioStore(root / "audio").get("clip1") == clip
    assert FilePageImageStore(root / "pages").has("k-1")
    assert FileFrameStore(root / "frames").get("f1") == frame
    assert all(p.read_bytes().startswith(MAGIC) for p in tmp_path.rglob("*.pkl"))
    assert not (tmp_path / "_old").exists() and not list(tmp_path.rglob("_broken"))


@dataclass(frozen=True, slots=True)
class Card:
    name: str
    score: int = 0


def evolve(cls: type) -> None:
    """코드가 바뀐 것처럼, 같은 이름의 클래스를 다른 모양으로 바꿔 끼운다."""
    cls.__qualname__ = cls.__name__ = "Card"
    cls.__module__ = __name__
    HERE.Card = cls  # type: ignore[attr-defined]


@pytest.fixture
def original_card() -> Any:
    original = HERE.Card
    yield original
    HERE.Card = original  # type: ignore[attr-defined]


def test_a_new_field_takes_its_default_and_a_removed_field_is_ignored(
    tmp_path: Path, original_card: Any
) -> None:
    folder = PickleFolder(tmp_path)
    folder.write("c1", original_card("민지", 7))

    @dataclass(frozen=True, slots=True)
    class Grown:  # 필드가 둘 늘고(기본값·기본 공장), 가운데에 끼어들었다
        name: str
        tags: list[str] = field(default_factory=list)
        score: int = 0
        note: str = "없음"

    evolve(Grown)
    ((key, grown),) = list(PickleFolder(tmp_path).load())
    assert key == "c1" and isinstance(grown, Grown)
    assert (grown.name, grown.tags, grown.score, grown.note) == ("민지", [], 7, "없음")

    @dataclass(frozen=True, slots=True)
    class Shrunk:  # score가 없어졌다
        name: str

    evolve(Shrunk)
    ((_, shrunk),) = list(PickleFolder(tmp_path).load())
    assert isinstance(shrunk, Shrunk) and shrunk.name == "민지"
    assert not (tmp_path / "_broken").exists()


def test_only_the_file_that_cannot_be_read_is_set_aside(tmp_path: Path, original_card: Any) -> None:
    folder = PickleFolder(tmp_path)
    folder.write("good1", {"a": 1})
    folder.write("card", original_card("민지", 7))
    folder.write("good2", [1, 2, 3])
    (tmp_path / "broken.pkl").write_bytes(MAGIC + b"not a pickle at all")
    (tmp_path / "foreign.pkl").write_bytes(pickle.dumps(("old", 1)))  # 머리말 없는 파일

    @dataclass(frozen=True, slots=True)
    class Strict:  # 기본값 없는 새 필드: 옛 값으로는 되살릴 수 없다
        name: str
        owner: str

    evolve(Strict)
    loaded = dict(PickleFolder(tmp_path).load())
    assert loaded == {"good1": {"a": 1}, "good2": [1, 2, 3]}  # 나머지는 잃지 않는다
    broken = sorted(p.name for p in (tmp_path / "_broken").iterdir())
    assert len(broken) == 3 and "broken.pkl" in broken and "foreign.pkl" in broken
    assert dict(PickleFolder(tmp_path).load()) == loaded  # 다시 읽어도 그대로


def test_concurrent_writes_never_leave_a_half_written_file(tmp_path: Path) -> None:
    folder = PickleFolder(tmp_path)
    payload = {n: ("값" * 2000) + str(n) for n in range(8)}
    errors: list[BaseException] = []

    def work(n: int) -> None:
        try:
            for round_no in range(40):
                folder.write("shared", {"by": n, "round": round_no, "body": payload[n]})
                folder.write(f"own-{n}", payload[n])
        except BaseException as exc:
            errors.append(exc)

    def read() -> None:
        try:
            for _ in range(40):
                for path in tmp_path.glob("*.pkl"):
                    named_loads(path.read_bytes())  # 읽는 순간에도 늘 온전한 파일
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    threads.append(threading.Thread(target=read))
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    loaded = dict(PickleFolder(tmp_path).load())
    assert {k: v for k, v in loaded.items() if k != "shared"} == {
        f"own-{n}": payload[n] for n in range(8)
    }
    assert loaded["shared"]["body"] == payload[loaded["shared"]["by"]]
    assert not list(tmp_path.glob(".*.tmp")) and not (tmp_path / "_broken").exists()


def test_concurrent_saves_of_one_session_keep_the_last_version(tmp_path: Path) -> None:
    repository = FileSessionRepository(tmp_path)
    repository.add(make_session())
    lost: list[int] = []

    def rename(n: int) -> None:
        for _ in range(20):
            session = repository.get("s1")
            session.student_name = f"학생{n}"
            try:
                repository.save(session)
            except Exception:  # 낙관적 잠금 충돌은 정상(다시 읽고 시도한다)
                lost.append(n)

    threads = [threading.Thread(target=rename, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    in_memory = repository.get("s1")
    on_disk = FileSessionRepository(tmp_path).get("s1")
    assert on_disk == in_memory and on_disk.version == 6 * 20 - len(lost)


def legacy_write(folder: Path, key: str, value: object) -> Path:
    """예전 형식: 필드 이름 없이(슬롯 데이터클래스는 값 순서대로) 적은 pickle."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{key}.pkl"
    path.write_bytes(pickle.dumps((key, value), protocol=pickle.HIGHEST_PROTOCOL))
    return path


def test_legacy_files_from_the_last_positional_code_are_rewritten_not_wiped(
    tmp_path: Path, original_card: Any
) -> None:
    session = make_session()
    legacy_write(tmp_path / "sessions", session.id, session)
    legacy_write(tmp_path / "assignments", "a1", assignment())
    legacy_write(tmp_path / "cards", "c1", original_card("민지", 7))
    (tmp_path / SCHEMA_FILE).write_text(LEGACY_SCHEMA)

    @dataclass(frozen=True, slots=True)
    class Appended:  # 그 뒤로 끝에 필드가 하나 늘었다
        name: str
        score: int = 0
        note: str = "없음"

    evolve(Appended)
    prepare_data_dir(tmp_path)
    assert not (tmp_path / SCHEMA_FILE).exists() and not (tmp_path / "_old").exists()
    assert FileSessionRepository(tmp_path / "sessions").get(session.id) == session
    assert FileAssignmentRepository(tmp_path / "assignments").get("a1") == assignment()
    ((_, card),) = list(PickleFolder(tmp_path / "cards").load())
    assert (card.name, card.score, card.note) == ("민지", 7, "없음")
    prepare_data_dir(tmp_path)  # 다시 켜도 아무 일 없다
    assert FileSessionRepository(tmp_path / "sessions").get(session.id) == session


def test_legacy_files_of_unknown_origin_are_set_aside_file_by_file(tmp_path: Path) -> None:
    session = make_session()
    old = legacy_write(tmp_path / "sessions", "old", session)
    PickleFolder(tmp_path / "assignments").write("a1", assignment())  # 새 형식 파일은 그대로 둔다
    (tmp_path / SCHEMA_FILE).write_text("0" * 40)  # 다른 코드가 적은 폴더
    prepare_data_dir(tmp_path)
    assert not old.exists() and len(list((tmp_path / "_old").rglob("old.pkl"))) == 1
    assert FileAssignmentRepository(tmp_path / "assignments").get("a1") == assignment()
    assert FileSessionRepository(tmp_path / "sessions").list_all() == []


def test_named_format_is_what_makes_field_changes_safe() -> None:
    data = named_dumps(("k", make_session()))
    assert data.startswith(MAGIC) and named_loads(data)[1] == make_session()
    with pytest.raises(ValueError, match="필드 이름"):
        named_loads(pickle.dumps(("k", 1)))


def test_question_edit_history_survives_a_restart(tmp_path: Path) -> None:
    """질문 수정 흔적(`Question.edits` — 열거형·시각이 든 데이터클래스의 튜플)도 그대로 읽힌다."""
    session = make_session()
    session.preview = True
    item = session.questions[0]
    at = datetime(2026, 11, 26, 9, 0, tzinfo=UTC)
    changed = replace(item.question, prompt="고친 질문이에요")
    sessions = FileSessionRepository(tmp_path / "sessions")
    sessions.add(session)
    session.replace_question(item.question.id, changed, at, QuestionEditKind.PROMPT)
    sessions.save(session)
    loaded = FileSessionRepository(tmp_path / "sessions").get(session.id)
    assert loaded.questions[0].question.edits == (
        QuestionEdit(
            kind=QuestionEditKind.PROMPT, original_prompt=item.question.prompt, edited_at=at
        ),
    )
    assert not (tmp_path / "sessions" / "_broken").exists()


def test_pairing_survives_a_restart_and_used_or_expired_qr_tokens_do_not(tmp_path: Path) -> None:
    root = prepare_data_dir(tmp_path) / "pairing"
    store = FilePairingStore(root, now=NOW)
    device = DeviceBinding(device_id="d1", session_id="s1", upload_token="up-1", paired_at=NOW)
    store.save_device(device)
    store.save_token(
        PairToken(token="qr-live", session_id="s1", expires_at=NOW + timedelta(minutes=10))
    )
    store.save_token(
        PairToken(token="qr-used", session_id="s1", expires_at=NOW + timedelta(minutes=10))
    )
    store.save_token(
        PairToken(token="qr-old", session_id="s1", expires_at=NOW - timedelta(seconds=1))
    )
    assert store.take_token("qr-used") is not None

    again = FilePairingStore(root, now=NOW)  # 다시 켠다
    assert again.find_device("up-1") == device  # 휴대폰은 같은 업로드 토큰으로 계속 올린다
    assert again.take_token("qr-live") is not None  # 아직 안 쓴 QR은 남는다
    assert again.take_token("qr-used") is None  # 한 번 쓴 QR은 다시 살아나지 않는다
    assert again.take_token("qr-old") is None  # 켤 때 만료된 QR은 지운다

    third = FilePairingStore(root, now=NOW)
    assert third.take_token("qr-live") is None  # 다시 켜도 일회용은 일회용
    assert len(list((root / "tokens").glob("*.pkl"))) == 0


def test_assignment_saved_before_weights_and_grading_reads_with_defaults(tmp_path: Path) -> None:
    """배점·채점 설정이 생기기 전 저장분: 배점은 고르게 나누고 채점 설정은 기본값."""
    two = replace(
        assignment(),
        criteria=(Criterion(index=0, title="가"), Criterion(index=1, title="나", weight=0)),
    )
    data = named_dumps(("a1", two))
    # 예전 파일에는 Assignment.grading·Criterion.weight 칸이 없다 → 필드 이름 목록에서 빼고 적는다
    old = data.replace(b"\x8c\x07grading", b"\x8c\x07grad_xx").replace(
        b"\x8c\x06weight", b"\x8c\x06weig_x"
    )
    assert b"weig_x" in old and b"grad_xx" in old
    folder = tmp_path / "assignments"
    PickleFolder(folder).write("a1", None)  # 파일 이름을 맞추려고 한 번 적은 뒤 덮어쓴다
    path = next(folder.glob("*.pkl"))
    path.write_bytes(old)
    loaded = FileAssignmentRepository(folder).get("a1")
    assert [c.weight for c in loaded.criteria] == [50, 50]
    assert loaded.grading == GradingSettings()
