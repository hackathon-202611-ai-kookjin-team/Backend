"""근거 확인(환각 방지) — 결정적 검사.

AI가 만든 문장(질문·꼬리질문·인수인계서 문장·후임자 답·말로 고친 문장)이 근거(올린 문서·전임자의 답)에
**없는 사실**을 말하면 안 된다. 모델의 자기 점검과 별개로, 여기의 검사는 항상 돈다(CLAUDE.md 원칙 3).

- 인용은 근거 글에 그대로 있어야 한다(띄어쓰기·대소문자·따옴표 모양 무시).
- 숫자·날짜·기간·따옴표 속 용어·영어 낱말·부서명·직책·직함 붙은 이름은 근거 글에 있어야 한다.
- 꼬리질문은 쪽·줄 번호를 말하지 않고(화면이 짚어 보여 준다), 답을 미리 말하지 않는다.

걸린 문장은 유스케이스·대역 전환(`handover_fallback`)이 한 번 다시 만들고, 그래도 걸리면 대본 대역으로 바꾼다.
"""

from __future__ import annotations

import itertools
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from app.domain.submission import has_position_number

_QUOTE_CHARS = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "`": "'", "´": "'"})
_QUOTED = re.compile(
    r"'([^'\n]{1,80})'|\"([^\"\n]{1,80})\"|「([^」\n]{1,80})」|『([^』\n]{1,80})』"
)
_LINE_RANGE = re.compile(r"(\d+)\s*[–~\-]\s*(\d+)\s*(?:번째\s*)?(?:줄|행)")
_LINE_REF = re.compile(r"(\d+)\s*(?:번째\s*)?(?:줄|행)(?!렬)")
_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])\d+(?:[.,]\d+)*")
_LATIN = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*(\(\))?")
_PAGE_REF = re.compile(
    r"\d+\s*쪽|\d+\s*페이지|p\.\s*\d+|\d+\s*번째\s*문단|\d+\s*문단|상자\s*\d+\s*-\s*\d+|"
    r"(?:첫|둘|셋|넷|다섯)째\s*문단"
)
# 질문 문장에 흔히 쓰이지만 근거 글의 사실이 아닌 영어 낱말
_GENERIC_LATIN = frozenset(
    {"ai", "ok", "vs", "etc", "eg", "ie", "o", "n", "x", "y", "if", "or", "and", "the", "a"}
)


def normalize(text: str) -> str:
    """NFKC + 소문자 + 따옴표 통일. 띄어쓰기는 남긴다(숫자 경계 판단용)."""
    return unicodedata.normalize("NFKC", text).translate(_QUOTE_CHARS).lower()


def squash(text: str) -> str:
    """띄어쓰기를 모두 없앤 정규형 — 인용 대조용."""
    return re.sub(r"\s+", "", normalize(text))


def contains(haystack: str, needle: str) -> bool:
    """needle이 haystack에 그대로 있나(띄어쓰기·대소문자·따옴표 모양 무시)."""
    target = squash(needle).strip("…").strip(".")
    return bool(target) and target in squash(haystack)


def _digits(text: str) -> str:
    return re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", normalize(text))


def has_number(haystack: str, number: str) -> bool:
    """숫자 토큰이 경계째로 있나("13.5"는 "113.5"·"13.55"에 맞지 않는다). 천 단위 쉼표 무시."""
    value = _digits(number)
    pattern = rf"(?<![\d.]){re.escape(value)}(?![\d]|\.\d)"
    return re.search(pattern, _digits(haystack)) is not None


def _is_identifier(token: str, called: bool) -> bool:
    body = token.split(".")
    return (
        called
        or "_" in token
        or len(body) > 1
        or re.search(r"[a-z][A-Z]", token) is not None
        or re.search(r"[A-Za-z]\d|\d[A-Za-z]", token) is not None
    )


@dataclass(frozen=True, slots=True)
class Claims:
    """문장이 근거 글에 대해 단정하는 것들."""

    quoted: tuple[str, ...] = ()
    numbers: tuple[str, ...] = ()
    identifiers: tuple[str, ...] = ()
    terms: tuple[str, ...] = ()  # 식별자가 아닌 영어 낱말·약어(예: TUG, SpO2는 식별자 쪽)
    lines: tuple[int, ...] = ()  # "44행", "12~18번째 줄"


def extract_claims(text: str) -> Claims:
    raw = unicodedata.normalize("NFKC", text).translate(_QUOTE_CHARS)
    quoted = tuple(
        next(g for g in m.groups() if g is not None).strip() for m in _QUOTED.finditer(raw)
    )
    rest = _QUOTED.sub(" ", raw)
    lines: list[int] = []
    for m in _LINE_RANGE.finditer(rest):
        lines.extend((int(m.group(1)), int(m.group(2))))
    rest = _LINE_RANGE.sub(" ", rest)
    lines.extend(int(m.group(1)) for m in _LINE_REF.finditer(rest))
    rest = _LINE_REF.sub(" ", rest)
    identifiers: list[str] = []
    terms: list[str] = []
    for m in _LATIN.finditer(rest):
        token, called = m.group(0).removesuffix("()"), m.group(1) is not None
        if token.lower() in _GENERIC_LATIN:
            continue
        (identifiers if _is_identifier(token, called) else terms).append(token)
    rest = _LATIN.sub(" ", rest)
    numbers = tuple(m.group(0).rstrip(".,") for m in _NUMBER.finditer(rest))
    return Claims(
        quoted=tuple(q for q in quoted if q),
        numbers=numbers,
        identifiers=tuple(identifiers),
        terms=tuple(terms),
        lines=tuple(lines),
    )


def _is_adnominal(word: str) -> bool:
    """뒤의 이름을 꾸미는 말인가("뽑은", "있는", "부르던"): 끝 글자가 는·던이거나 ㄴ 받침."""
    last = word[-1]
    return last in "는던" or ("가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 == 4)


# 꼬리질문이 "그 자리에서 일어나는 일"을 먼저 풀어 말한 뒤 묻는 꼴: "… 같은 i로 채우는 건 … 어떻게 이어지나요?"
_STATED_ACTION = re.compile(r"(?P<clause>[^,?.!]*?[가-힣])\s(?:건|것은|것이|게|거는|것도|것과)\s")
# 무엇이 같고 다른지, 어느 것이 먼저인지, 어느 쪽으로 움직이는지 — 관찰을 담는 말.
# 낱말째로만 본다("할 것 같은데"의 "같은"은 아니다). 뒤쪽은 활용하는 말의 앞머리("반대로", "커지는").
_OBSERVATION = re.compile(
    r"(?<![가-힣])(?:"
    r"(?:같은|똑같은|동일한|다른|서로|각각|따로|함께|동시에|먼저|나중에|차례로|순서대로|매번|항상|"
    r"모두|전부|일부만)(?![가-힣])"
    r"|(?:반대|커지|작아지|늘어|줄어|높아지|낮아지|빨라지|느려지)[가-힣]*"
    r")"
)
_LINE_LABEL = re.compile(r"\d+(?:\s*[–~\-]\s*\d+)?\s*(?:번째\s*)?(?:줄|행)\S*")


def stated_observations(prompt: str, known: Iterable[str]) -> list[str]:
    """꼬리질문이 먼저 말해 버린 관찰(결정적으로 알 수 있는 것만).

    "두 민원을 같은 부서로 보내는 건 어떤 기준으로 정하나요?"처럼, 그 자리에서 무엇이 일어나는지를 풀어 쓴
    구절("… 보내는 건")을 주어로 삼아 묻는 꼴만 본다. 그 구절에 관찰을 담는 말("같은", "반대로", "먼저"…)이
    있는데 전임자의 말·맥락(`known`)에는 그 말이 없으면, 면접관이 답을 말해 준 것이다. 따옴표 속(전임자의
    말)은 보지 않는다. 전임자가 한 일을 가리키는 구절("…라고 하신 건")은 해당하지 않는다.
    """
    said = {m.group(0) for text in known for m in _OBSERVATION.finditer(normalize(text))}
    raw = _QUOTED.sub(" ", unicodedata.normalize("NFKC", prompt).translate(_QUOTE_CHARS))
    found: list[str] = []
    for match in _STATED_ACTION.finditer(raw):
        clause = _LINE_LABEL.sub(" ", match.group("clause"))
        last = clause.split()[-1] if clause.split() else ""
        if not last or not _is_adnominal(last):
            continue  # 꾸미는 꼴("채우는", "채운")로 끝나는 구절만
        if re.search(r"[시셨]|신$", last):
            continue  # 전임자가 한 일("말씀하신 건", "고르신 것은")
        found.extend(m.group(0) for m in _OBSERVATION.finditer(clause) if m.group(0) not in said)
    return list(dict.fromkeys(found))


# ── 넘겨줘: 인수인계서 문장·꼬리질문·후임자 답 ────────────────────────────────
# 행정 글에서는 코드 이름보다 부서명·직책·사람·날짜가 "없는 사실"이 되기 쉽다(SPEC 6-3).
# 위의 숫자·인용 용어·영어 낱말 검사에 더해, 그런 말을 뽑아 근거 글에 있는지 본다. 근거 글과의 대조는
# `contains`처럼 띄어쓰기·대소문자를 무시하고, 뽑은 말에서 조사를 떼어 내므로 조사 차이도 문제 삼지 않는다.

# 낱말 끝에 붙는 조사·서술격 어미(긴 것부터 떼어 본다)
_KO_PARTICLES = tuple(
    sorted(
        (
            "에서는", "에게서", "으로는", "에서도", "이에요", "입니다", "께서는",
            "에서", "에게", "한테", "께서", "으로", "까지", "부터", "이랑", "하고", "처럼", "보다",
            "마다", "로는", "와는", "과는", "에는", "에도", "이요", "예요", "이고", "이며", "이나",
            "이다", "께", "은", "는", "이", "가", "을", "를", "에", "의", "도", "만", "로", "와",
            "과", "랑", "요", "씩", "쯤",
        ),
        key=len,
        reverse=True,
    )
)  # fmt: skip
_KO_WORD = re.compile(r"[가-힣]+")

# 조직 이름 끝(부서·팀·계·센터·청·실·국·소). 앞에 두 글자 이상이 있어야 조직으로 본다.
_ORG_SUFFIXES = ("센터", "과", "팀", "계", "청", "실", "국", "소")
# 그 끝으로 끝나지만 조직이 아닌 흔한 말(낱말의 끝 부분으로 대조한다: "처리결과"도 걸러진다).
# 조직 이름의 끝과 겹치는 말은 넣지 않는다("교통과"의 "통과", "감사과"의 "사과", "안전과"의 "전과").
_NOT_ORG_ENDINGS = frozenset(
    {
        # 과
        "결과", "효과", "성과", "부과", "초과", "투과", "간과",
        # 계
        "관계", "단계", "체계", "연계", "설계", "통계", "합계", "회계", "세계", "경계", "한계",
        "업계", "학계", "직계", "인계", "집계", "총계", "기계", "가계", "누계", "생태계",
        # 청
        "요청", "신청", "초청", "경청", "방청", "간청",
        # 국
        "결국", "당국", "전국", "한국", "외국", "약국", "본국", "시국", "정국", "난국",
        # 팀(앞말이 가리키는 말일 뿐인 것)
        "저희팀", "우리팀", "같은팀", "다른팀", "해당팀", "담당팀", "상대팀", "어느팀", "모든팀",
    }
)  # fmt: skip
# "…실"은 "하실·보내실"처럼 높임 꾸밈꼴과, "…소"는 "장소·업소·취소"처럼 흔한 말과 겹친다.
# 이 둘은 조직으로 흔한 끝만 받는다("출장소"·"사업소"는 조직, "장소"·"숙박업소"는 아니다).
_ORG_SIL_ENDINGS = (
    "감사실", "비서실", "기획실", "예산실", "민원실", "상황실", "홍보실", "정보실", "관실",
    "정책실", "법무실", "총무실", "행정실", "상담실", "조정실", "협력실", "전략실", "운영실",
)  # fmt: skip
_ORG_SO_ENDINGS = (
    "사업소", "영업소", "출장소", "보건소", "보건지소", "연구소", "사무소", "관리소", "검사소",
    "파출소", "분소", "진료소", "상담소", "정비소", "측정소",
)  # fmt: skip
_ORG_ONE_SYLLABLE_STEM = frozenset({"시청", "구청", "도청", "군청"})

# 직책(긴 것부터). "과장해서"·"소장품"처럼 뒤에 다른 말이 붙으면 직책으로 보지 않는다.
_TITLES = tuple(
    sorted(
        (
            "주무관", "팀장", "과장", "계장", "국장", "실장", "소장", "센터장", "청장", "구청장",
            "부구청장", "부시장", "사무관", "서기관", "담당관", "주임", "본부장", "부장", "차장",
        ),
        key=len,
        reverse=True,
    )
)  # fmt: skip
# 직함 앞의 사람 이름: 성 + 이름 두 글자(복성은 + 두 글자)
_SURNAMES = frozenset(
    "김이박최정강조윤장임한오서신권황안송류유홍전고문양손배백허남심노하곽성차주우구민진나지엄"
    "변채원천방공현함염여추도석선설마길연위표명기반왕금옥육인맹제모탁국어은편용예경봉"
)
_DOUBLE_SURNAMES = ("남궁", "황보", "제갈", "선우", "독고", "사공")
# 이름으로 보지 않는 끝 글자(조사·어미: "정리해 팀장에게", "같은 팀의 주무관")
_NOT_NAME_ENDINGS = frozenset("의에서고며면게지도를을은는가와과로다요해한된던할들께만랑이")
_NOT_NAME_WORDS = frozenset(
    {"담당", "해당", "소속", "관할", "소관", "전임", "후임", "신임", "현장", "업무", "민원", "상대"}
)

_WEEKDAY = re.compile(r"[월화수목금토일]요일")
_DATE_WORDS = re.compile(r"상반기|하반기|연초|연말|월초|월말|말일|초순|중순|하순")
# 날짜·기간 말 뒤에 붙을 수 있는 것(조사 등). 그 밖의 글자가 이어지면 다른 낱말이다("한 주무관").
_COUNT_TAIL = (
    r"(?:" + "|".join(_KO_PARTICLES) + r"|동안|간|이상|이내|안에|뒤|후|전|정도|째)?(?![가-힣])"
)
_COUNTED = re.compile(
    r"(?<![가-힣])(?P<core>(?:첫째|둘째|셋째|넷째|다섯째|마지막)\s*주"
    r"|(?:한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*(?:달|주|해|개월|시간)"
    r"|(?:두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*(?:번(?!째)|차례|명|건|곳)"
    r"|하루|이틀|사흘|나흘|닷새|열흘|보름)" + _COUNT_TAIL
)
_LEADING_QUESTION = re.compile(
    r"때문(?:이|인)?(?:죠|지요|잖아요|이겠죠|일까요|인가요)|잖아요|아닌가요|아니었나요|아니죠"
)


def _strip_particle(word: str) -> list[str]:
    """낱말에서 조사를 뗀 후보들(조사 하나, 겹친 조사 둘: "현장소장에게도"). 맨 끝은 낱말 그대로."""

    def once(text: str) -> list[str]:
        return [text[: -len(p)] for p in _KO_PARTICLES if text.endswith(p) and len(text) > len(p)]

    first = once(word)
    return list(dict.fromkeys([*first, *(b for base in first for b in once(base)), word]))


def _has_final_consonant(syllable: str) -> bool:
    return "가" <= syllable <= "힣" and (ord(syllable) - 0xAC00) % 28 != 0


_ORG_ONLY_ENDINGS = {"실": _ORG_SIL_ENDINGS, "소": _ORG_SO_ENDINGS}


def _org_base(base: str) -> str | None:
    """조사를 뗀 말이 조직 이름이면 그 이름."""
    if base in _ORG_ONE_SYLLABLE_STEM:
        return base
    suffix = next((x for x in _ORG_SUFFIXES if base.endswith(x)), None)
    if suffix is None or len(base) - len(suffix) < 2:
        return None
    only = _ORG_ONLY_ENDINGS.get(suffix)
    rejected = (
        any(base.endswith(word) for word in _NOT_ORG_ENDINGS)
        or (only is not None and not base.endswith(only))
        or (suffix == "과" and base[:-1].endswith(_TITLES))  # "팀장과", "주무관과": 직책 + 조사
    )
    return None if rejected else base


# 조사 "과" 뒤에 더 붙을 수 있는 것("건물과", "건물과도", "건물과의"). "건축과로"·"건축과에"는 부서다.
_AFTER_CONJUNCTION_GWA = frozenset({"", "는", "의", "도", "만"})


@dataclass(frozen=True, slots=True)
class _Org:
    name: str
    bare: bool  # 조사 없이 낱말 그대로("위생과 식품위생팀"의 "위생과")
    # "…과"로 끝나는데 앞 글자에 받침이 있으면 조사 "과"일 수도 있다("계약일과 위반 표기일",
    # "건물과도"). 그때는 조사를 뗀 말이 근거에 있어도 통과한다.
    stem: str = ""


def _org_in_word(word: str) -> _Org | None:
    for base in _strip_particle(word):
        name = _org_base(base)
        if name is None:
            continue
        tail = word[len(base) :]
        ambiguous = (
            tail in _AFTER_CONJUNCTION_GWA
            and name.endswith("과")
            and _has_final_consonant(name[-2])
        )
        return _Org(name, not tail, name[:-1] if ambiguous else "")
    return None


def _without_quotes(text: str) -> str:
    return _QUOTED.sub(" ", unicodedata.normalize("NFKC", text).translate(_QUOTE_CHARS))


def _org_mentions(text: str) -> list[list[_Org]]:
    """조직 이름들. 띄어쓰기로만 이어진 이름("건설과 도로관리팀")은 한 묶음(목록)이다."""
    raw = _without_quotes(text)
    chains: list[list[_Org]] = []
    previous_end = -1
    for match in _KO_WORD.finditer(raw):
        org = _org_in_word(match.group(0))
        if org is None:
            previous_end = -1
            continue
        joined = (
            chains
            and previous_end >= 0
            and chains[-1][-1].bare
            and raw[previous_end : match.start()].isspace()
        )
        if joined:
            chains[-1].append(org)
        else:
            chains.append([org])
        previous_end = match.end()
    return chains


def extract_organizations(text: str) -> list[str]:
    """문장 속 조직 이름(…과·…팀·…계·…센터·…청·…실·…국·…소). 이어진 이름은 띄어 쓴 한 덩어리로."""
    return list(dict.fromkeys(" ".join(o.name for o in chain) for chain in _org_mentions(text)))


def _title_in_word(word: str) -> str | None:
    """낱말이 직책이면 그 직책. 앞에 조직 이름이 붙은 꼴("건축과장", "건축지도팀장")도 받고,
    "주차장"의 "차장"처럼 낱말 끝에 우연히 걸린 것은 받지 않는다."""
    for stripped in _strip_particle(word):
        base = stripped.removesuffix("님")
        for title in _TITLES:
            if base == title:
                return title
            prefix = base.removesuffix(title)
            if prefix != base and len(prefix) >= 2 and _title_takes_prefix(title):
                return title
    return None


def _title_takes_prefix(title: str) -> bool:
    """앞에 이름이 붙어도 직책인 꼴: 세 글자 직책(…주무관·…담당관)이거나 조직 끝 + "장"(팀장·과장)."""
    return len(title) >= 3 or (title.endswith("장") and title[0] in "팀과계국실소청")


def _is_person_name(word: str) -> bool:
    if word in _NOT_NAME_WORDS or word[-1] in _NOT_NAME_ENDINGS:
        return False
    if len(word) == 4:
        return word.startswith(_DOUBLE_SURNAMES)
    return len(word) == 3 and word[0] in _SURNAMES


def extract_titles(text: str) -> list[str]:
    """문장 속 직책(주무관·팀장·과장·계장 …)."""
    raw = _without_quotes(text)
    return list(
        dict.fromkeys(
            t for m in _KO_WORD.finditer(raw) if (t := _title_in_word(m.group(0))) is not None
        )
    )


def extract_titled_names(text: str) -> list[str]:
    """직함 바로 앞에 띄어 쓴 사람 이름("서지호 팀장", "김민수 주무관께")."""
    raw = _without_quotes(text)
    words = list(_KO_WORD.finditer(raw))
    names: list[str] = []
    for before, word in itertools.pairwise(words):
        if not raw[before.end() : word.start()].isspace() or _title_in_word(word.group(0)) is None:
            continue
        candidate = before.group(0)
        if _is_person_name(candidate) and _org_in_word(candidate) is None:
            names.append(candidate)
    return list(dict.fromkeys(names))


def extract_date_terms(text: str) -> list[str]:
    """숫자가 아닌 날짜·기간 말(요일, "첫째 주", 상반기, "두 달", "하루"). 숫자는 `extract_claims`가 본다."""
    raw = _without_quotes(text)
    found = [m.group(0) for m in (*_WEEKDAY.finditer(raw), *_DATE_WORDS.finditer(raw))]
    found.extend(m.group("core") for m in _COUNTED.finditer(raw))
    return list(dict.fromkeys(" ".join(t.split()) for t in found))


def _org_chain_grounded(chain: Sequence[_Org], pool: str) -> bool:
    if contains(pool, "".join(o.name for o in chain)):
        return True
    first, rest = chain[0], chain[1:]
    if first.stem and contains(pool, first.stem):
        return not rest or _org_chain_grounded(rest, pool)
    return False


def handover_fact_problems(text: str, sources: Iterable[str], what: str, where: str) -> list[str]:
    """`text`의 숫자·날짜·인용 용어·영어 낱말·부서명·직책·직함 붙은 이름이 `sources`에 있는지."""
    pool = "\n".join(s for s in sources if s)
    claims = extract_claims(text)
    numbers = (*claims.numbers, *(str(n) for n in claims.lines))
    missing: list[tuple[str, list[str]]] = [
        ("", [t for t in claims.quoted if not contains(pool, t)]),
        ("숫자 ", [n for n in numbers if not has_number(pool, n)]),
        ("용어 ", [t for t in (*claims.identifiers, *claims.terms) if not contains(pool, t)]),
        ("날짜·기간 ", [t for t in extract_date_terms(text) if not contains(pool, t)]),
        (
            "부서 ",
            [
                " ".join(o.name for o in chain)
                for chain in _org_mentions(text)
                if not _org_chain_grounded(chain, pool)
            ],
        ),
        ("직책 ", [t for t in extract_titles(text) if not contains(pool, t)]),
        ("사람 ", [n for n in extract_titled_names(text) if not contains(pool, n)]),
    ]
    problems = [
        f"{what}의 {label}'{term}'이(가) {where}에 없습니다"
        for label, terms in missing
        for term in terms
    ]
    return list(dict.fromkeys(problems))


def handover_sentence_problems(
    text: str, basis_texts: Sequence[str], document_texts: Sequence[str] = ()
) -> list[str]:
    """인수인계서 문장 하나: 사실(숫자·날짜·인용 용어·부서명·직책·직함 붙은 이름)은 근거 답이나 문서에."""
    return handover_fact_problems(text, (*basis_texts, *document_texts), "문장", "근거 답·문서")


def handover_follow_up_problems(
    prompt: str, quote: str, last_answer: str, context_texts: Sequence[str] = ()
) -> list[str]:
    """넘겨줘 꼬리질문: 인용은 직전 답 그대로, 질문 속 사실은 직전 답이나 맥락(짚은 문장·그 쪽 글자·
    앞선 답)에, 쪽·줄 번호 없음, 답을 미리 말하지 않음."""
    problems: list[str] = []
    if not quote.strip():
        problems.append("꼬리질문이 방금 한 말을 인용하지 않았습니다")
    elif not contains(last_answer, quote):
        problems.append(f"전임자가 하지 않은 말 '{quote[:40]}'을(를) 인용했습니다")
    known = (last_answer, *context_texts)
    problems.extend(handover_fact_problems(prompt, known, "꼬리질문", "답·문서"))
    if _PAGE_REF.search(prompt) or has_position_number(prompt) or _LINE_REF.search(prompt):
        problems.append("꼬리질문에 쪽·줄 번호가 들어 있습니다(화면이 위치를 보여 줍니다)")
    observed = stated_observations(prompt, known)
    if observed:
        problems.append(f"꼬리질문이 답을 미리 말했습니다: {', '.join(observed)}")
    leading = _LEADING_QUESTION.search(_without_quotes(prompt))
    if leading:
        problems.append(f"꼬리질문이 답을 미리 말했습니다: '{leading.group(0)}'")
    return problems


def successor_answer_problems(answer: str, sentence_texts: Sequence[str]) -> list[str]:
    """후임자 답: 사실은 근거로 든 인수인계서 문장에만 있어야 한다."""
    return handover_fact_problems(answer, sentence_texts, "답", "근거 문장")


def voice_edit_problems(
    text: str, before_texts: Sequence[str], answer_transcripts: Sequence[str]
) -> list[str]:
    """말로 고치기 결과 문장 하나: 사실(숫자·날짜·인용 용어·부서명·직책·직함 붙은 이름)은
    고치기 전 문장·근거 답 전사본·고치는 말 안에 있어야 한다."""
    return handover_fact_problems(
        text, (*before_texts, *answer_transcripts), "고친 문장", "고치기 전 글·근거 답"
    )


def handover_question_problems(
    prompt: str, anchor_excerpt: str = "", page_text: str = ""
) -> list[str]:
    """넘겨줘 질문: 숫자·인용 용어·부서명은 짚은 쪽 글자에 있어야 한다(원칙 3).

    `anchor_excerpt`와 `page_text` 모두 없으면(앵커 없는 질문) 검사를 건너뛴다."""
    if not anchor_excerpt and not page_text:
        return []
    return handover_fact_problems(prompt, (anchor_excerpt, page_text), "질문", "짚은 쪽 글자")
