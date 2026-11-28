"""전사본·정리 문장의 개인정보 가림 (SPEC 6-4).

출처: TalkDoc server/talkdoc/services/recordings/privacy.py (같은 팀 프로젝트).
원본과 다른 점:
- `titled_name`(직함 붙은 이름)은 가리지 않고 `pii_check=True` 플래그만 세운다(노하우로 쓰이는 협의 상대 이름).
- `masked`/`pii_check` 두 값을 함께 돌려주는 `mask_text()` 함수를 제공한다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_DIGIT_WORD = r"(?:공|영|일|이|삼|사|오|육|륙|칠|팔|구)"
_SURNAMES = "김이박최정강조윤장임한오서신권황안송류홍전고문양손배백허유남심노하곽성차주우구민진나지엄채원천방공현함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어은편용예봉경"
_PARTICLES = "이|가|은|는|을|를|의|께서|께|에게|한테|도|만|과|와|이랑|랑|이나|나|이요|요|이에요|예요|입니다|이세요|세요"
_TITLES = (
    "교수님|교수|선생님|선생|님|씨|군|양|학생|팀장님|팀장|과장님|과장|대리님|대리|부장님|부장"
    "|차장님|차장|실장님|실장|사장님|사장|대표님|대표|원장님|원장|박사님|박사|주임님|주임"
    "|사원|연구원님|연구원|매니저님|주무관님|주무관|담당자님|담당자"
)

# 전화·주민번호 등 실제로 가려야 하는 패턴 (titled_name 제외)
_MASK_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("rrn", "주민번호", re.compile(r"\d{6}\s?-\s?[1-4]\d{6}")),
    ("card", "카드번호", re.compile(r"(?<!\d)\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{4}(?!\d)")),
    (
        "phone",
        "전화번호",
        re.compile(r"(?<!\d)(?:01[016789]|02|0[3-6][1-5]|070)[ -.]?\d{3,4}[ -.]?\d{4}(?!\d)"),
    ),
    ("spoken_number", "번호", re.compile(rf"{_DIGIT_WORD}(?:[\s-]?{_DIGIT_WORD}){{7,}}")),
    ("email", "이메일", re.compile(r"[A-Za-z0-9._%+-]+\s?@\s?[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("long_number", "번호", re.compile(r"(?<![\d.,:])\d(?:[ -]?\d){7,}(?![\d.,:])")),
)

# 직함 붙은 이름 — 가리지 않고 pii_check 플래그만
_TITLED_NAME_PATTERN = re.compile(
    rf"(?<![가-힣])([{_SURNAMES}][가-힣]{{1,2}})(?=\s?(?:{_TITLES})(?:{_PARTICLES})?(?![가-힣]))"
)

_NOT_NAMES = frozenset(
    [
        "우리",
        "이번",
        "지난",
        "저희",
        "전체",
        "모든",
        "여러",
        "신입",
        "담당",
        "기존",
        "현재",
        "전임",
        "정규",
        "해당",
        "이분",
        "그분",
        "저분",
        "이전",
        "오늘",
        "내일",
        "어제",
        "신규",
        "고객",
        "손님",
        "학부",
        "대학",
        "연구",
        "공동",
        "이사",
        "부서",
        "조교",
        "강사",
        "수석",
        "선임",
        "책임",
        "전문",
        "객원",
        "명예",
        "초빙",
        "외래",
        "정교",
        "부교",
        "조교수",
        "부교수",
        "정교수",
        "강의",
        "수업",
        "동기",
        "선배",
        "후배",
        "친구",
        "사원",
        "직원",
        "주임",
        "대리",
        "과장",
        "차장",
        "부장",
        "실장",
        "팀장",
        "원장",
        "사장",
        "대표",
        "반장",
        "회장",
        "총장",
        "학장",
        "처장",
        "교장",
        "여기",
        "거기",
        "저기",
        "무슨",
        "어느",
        "어떤",
        "이런",
        "그런",
        "저런",
        "한국",
        "미국",
        "중국",
        "일본",
        "영국",
        "서울",
        "부산",
        "대구",
        "인천",
        "광주",
        "대전",
        "울산",
        "경기",
        "강원",
        "충북",
        "충남",
        "전북",
        "전남",
        "경북",
        "경남",
        "제주",
        "박사",
        "석사",
        "학사",
        "교수",
        "선생",
        "학생",
        "연구원",
        "담임",
        "부담임",
        "부회장",
        "이과",
        "문과",
        "공대",
        "의대",
        "법대",
        "상대",
    ]
)


@dataclass
class _Masker:
    """한 텍스트 내에서 같은 값 → 같은 자리표시(`010-****-****`)를 보장한다."""

    _tokens: dict[tuple[str, str], str] = field(default_factory=dict)
    _numbers: dict[str, int] = field(default_factory=dict)

    def _token(self, label: str, value: str) -> str:
        key = (label, re.sub(r"\s+", "", value))
        if key not in self._tokens:
            self._numbers[label] = self._numbers.get(label, 0) + 1
            n = self._numbers[label]
            # 전화번호 형태(01x-xxxx-xxxx)는 패턴 그대로, 나머지는 [라벨N]
            if label == "전화번호":
                parts = re.split(r"[ -.]", re.sub(r"\s", "", value))
                if len(parts) == 3:
                    self._tokens[key] = f"{parts[0]}-****-****"
                else:
                    self._tokens[key] = f"[{label}{n}]"
            else:
                self._tokens[key] = f"[{label}{n}]"
        return self._tokens[key]

    def apply(self, text: str) -> tuple[str, bool]:
        """(가린 글자, 실제로 가린 게 있으면 True)."""
        masked = text
        did_mask = False
        for _category, label, pattern in _MASK_PATTERNS:

            def _replace(match: re.Match[str], lbl: str = label) -> str:
                nonlocal did_mask
                did_mask = True
                return self._token(lbl, match.group(0))

            masked = pattern.sub(_replace, masked)
        return masked, did_mask


def _has_titled_name(text: str) -> bool:
    return any(m.group(1) not in _NOT_NAMES for m in _TITLED_NAME_PATTERN.finditer(text))


@dataclass(frozen=True, slots=True)
class MaskResult:
    text: str
    masked: bool
    pii_check: bool


def mask_text(text: str) -> MaskResult:
    """전화번호·주민번호 등은 가리고, 직함 붙은 이름은 가리지 않고 pii_check를 세운다."""
    masker = _Masker()
    masked_text, did_mask = masker.apply(text)
    pii_check = _has_titled_name(text)
    return MaskResult(text=masked_text, masked=did_mask, pii_check=pii_check)
