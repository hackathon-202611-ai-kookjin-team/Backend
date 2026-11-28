"""결정적 근거 검사의 기본 부품: 인용 대조·숫자 경계·주장 뽑기(환각 방지의 마지막 방어선).

넘겨줘 문장·질문·꼬리질문 검사는 `test_handover_grounding.py`에 있다.
"""

from __future__ import annotations

from app.domain.grounding import contains, extract_claims, has_number


def test_quotes_match_ignoring_spacing_case_and_quote_shapes() -> None:
    assert contains("환 자는  기침과 객담", "환자는 기침과 객담")
    assert contains("He said “Hello”", 'he said "hello"')
    assert not contains("13.5초", "")
    assert has_number("환자 9명", "9") and not has_number("환자 19명", "9")
    assert not has_number("113.5초", "13.5") and has_number("1,200원", "1200")


def test_claims_split_quotes_numbers_identifiers_and_line_refs() -> None:
    claims = extract_claims("count_words()가 12~18행에서 'TUG 13.5초'를 SpO2와 비교하나요? 2배")
    assert claims.quoted == ("TUG 13.5초",)
    assert "count_words" in claims.identifiers and "SpO2" in claims.identifiers
    assert claims.lines == (12, 18) and claims.numbers == ("2",)
