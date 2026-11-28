"""디스크 저장소: 왕복, 필드가 늘거나 줄어도 읽기, 깨진 파일만 비켜 두기, 동시 쓰기, 예전 형식 옮겨 적기."""

from __future__ import annotations

import pickle
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from app.application.ports import SpeechClip
from app.infrastructure.file_stores import (
    LEGACY_SCHEMA,
    MAGIC,
    SCHEMA_FILE,
    FilePageImageStore,
    FileSpeechStore,
    PickleFolder,
    named_dumps,
    named_loads,
    prepare_data_dir,
)

HERE = sys.modules[__name__]


def test_page_images_and_speech_are_read_back_after_a_restart(tmp_path: Path) -> None:
    root = prepare_data_dir(tmp_path)
    FilePageImageStore(root / "pages").put("k-1", b"\x89PNG")
    clip = SpeechClip(content=b"mp3", duration_ms=1200)
    FileSpeechStore(root / "speech").put("voice-1", clip)

    root = prepare_data_dir(tmp_path)  # 다시 켠다
    assert FilePageImageStore(root / "pages").has("k-1")
    assert FileSpeechStore(root / "speech").get("voice-1") == clip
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


def legacy_write(folder: Path, key: str, value: object) -> Path:
    """예전 형식: 필드 이름 없이(슬롯 데이터클래스는 값 순서대로) 적은 pickle."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{key}.pkl"
    path.write_bytes(pickle.dumps((key, value), protocol=pickle.HIGHEST_PROTOCOL))
    return path


def test_legacy_files_from_the_last_positional_code_are_rewritten_not_wiped(
    tmp_path: Path, original_card: Any
) -> None:
    legacy_write(tmp_path / "cards", "c1", original_card("민지", 7))
    legacy_write(tmp_path / "plain", "p1", {"a": 1})
    (tmp_path / SCHEMA_FILE).write_text(LEGACY_SCHEMA)

    @dataclass(frozen=True, slots=True)
    class Appended:  # 그 뒤로 끝에 필드가 하나 늘었다
        name: str
        score: int = 0
        note: str = "없음"

    evolve(Appended)
    prepare_data_dir(tmp_path)
    assert not (tmp_path / SCHEMA_FILE).exists() and not (tmp_path / "_old").exists()
    ((_, card),) = list(PickleFolder(tmp_path / "cards").load())
    assert (card.name, card.score, card.note) == ("민지", 7, "없음")
    assert dict(PickleFolder(tmp_path / "plain").load()) == {"p1": {"a": 1}}
    prepare_data_dir(tmp_path)  # 다시 켜도 아무 일 없다
    assert dict(PickleFolder(tmp_path / "plain").load()) == {"p1": {"a": 1}}


def test_legacy_files_of_unknown_origin_are_set_aside_file_by_file(tmp_path: Path) -> None:
    old = legacy_write(tmp_path / "handovers", "old", {"a": 1})
    PickleFolder(tmp_path / "plain").write("p1", [1, 2])  # 새 형식 파일은 그대로 둔다
    (tmp_path / SCHEMA_FILE).write_text("0" * 40)  # 다른 코드가 적은 폴더
    prepare_data_dir(tmp_path)
    assert not old.exists() and len(list((tmp_path / "_old").rglob("old.pkl"))) == 1
    assert dict(PickleFolder(tmp_path / "plain").load()) == {"p1": [1, 2]}
    assert list(PickleFolder(tmp_path / "handovers").load()) == []


def test_named_format_is_what_makes_field_changes_safe(original_card: Any) -> None:
    data = named_dumps(("k", original_card("민지", 7)))
    assert data.startswith(MAGIC) and named_loads(data)[1] == original_card("민지", 7)
    with pytest.raises(ValueError, match="필드 이름"):
        named_loads(pickle.dumps(("k", 1)))
