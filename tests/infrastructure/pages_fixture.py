"""쪽 제출물 테스트용 PDF·사진 만들기(PyMuPDF·Pillow)."""

from __future__ import annotations

import io

import pymupdf
from PIL import Image, ImageDraw

REPORT_HTML = """<style>td,th{border:1px solid black;padding:3px}table{border-collapse:collapse}</style>
<h1>폐렴 환자 간호과정 보고서</h1>
<p>본 보고서는 지역사회획득 폐렴으로 입원한 72세 남성 환자의 간호과정을 기록한 것이다.
환자는 기침과 객담, 발열을 호소하였고 산소포화도가 낮았다.</p>
<table><tr><th>진단</th><th>근거</th><th>우선순위</th></tr>
<tr><td>비효과적 기도청결</td><td>객담 배출 곤란, 수포음</td><td>1</td></tr>
<tr><td>가스교환 장애</td><td>SpO2 89%</td><td>2</td></tr>
<tr><td>감염 위험</td><td>백혈구 증가</td><td>3</td></tr></table>
<p>간호중재로 체위배액과 기침 격려, 산소요법을 시행하였으며 2일째부터 산소포화도가 94%로
회복되었다. 기도 청결이 가스교환에 영향을 주기 때문이다.</p>
"""


def _chart_png() -> bytes:
    image = Image.new("RGB", (400, 240), "white")
    draw = ImageDraw.Draw(image)
    for i, h in enumerate((50, 120, 180, 90)):
        draw.rectangle([40 + i * 90, 220 - h, 100 + i * 90, 220], fill=(60, 100, 200))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def report_pdf() -> bytes:
    """1쪽: 제목·문단·표·문단·그림(캡션)·쪽 번호. 2쪽: 벡터로 그린 막대그래프와 문단."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_htmlbox(pymupdf.Rect(50, 50, 545, 420), REPORT_HTML)
    page.insert_image(pymupdf.Rect(150, 470, 445, 650), stream=_chart_png())
    page.insert_text((200, 668), "Figure 1. SpO2 by day", fontsize=9)
    page.insert_text((290, 820), "- 1 -", fontsize=8)
    second = doc.new_page()
    second.insert_htmlbox(
        pymupdf.Rect(50, 50, 545, 160),
        "<p>평가 결과 단기 목표는 부분 달성으로 판단하였다. 따라서 체위배액을 하루 두 번으로"
        " 늘리고 수분 섭취를 격려하도록 계획을 수정하였다.</p>",
    )
    for i, h in enumerate((60, 110, 150)):
        second.draw_rect(
            pymupdf.Rect(150 + i * 80, 400 - h, 200 + i * 80, 400), fill=(0.2, 0.4, 0.8)
        )
    second.draw_line(pymupdf.Point(140, 400), pymupdf.Point(400, 400))
    data = doc.tobytes()
    doc.close()
    return bytes(data)


def slides_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=960, height=540)
    page.insert_htmlbox(
        pymupdf.Rect(60, 60, 900, 480),
        "<h1>가격 전략 제안</h1><p>점포당 매출이 26% 줄었기 때문에 사이즈업 전략을 제안합니다."
        " 고객 설문에서 62%가 가격보다 양을 중시한다고 답했습니다.</p>",
    )
    data = doc.tobytes()
    doc.close()
    return bytes(data)


def handwriting_png() -> bytes:
    """흰 종이에 굵은 선 다섯 줄(손풀이 흉내). 글자 층이 없어 쪽이 '글자 없음'이 된다."""
    image = Image.new("RGB", (900, 1200), "white")
    draw = ImageDraw.Draw(image)
    for row in range(5):
        y = 150 + row * 200
        for x in range(100, 760, 22):
            draw.line([(x, y), (x + 14, y + 40)], fill="black", width=5)
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


SHORT_PARAGRAPHS = (
    "본 보고서는 지역사회획득 폐렴으로 입원한 72세 남성 환자의 간호과정을 기록한 것이다. "
    "환자는 기침과 객담, 발열을 호소하였고 산소포화도가 낮았기 때문에 기도 청결을 1순위로 두었다.",
    "간호중재로 체위배액과 기침 격려, 산소요법을 시행하였으며 2일째부터 산소포화도가 94%로 "
    "회복되었다. 다만 환자 한 명의 경과라 다른 환자에게 일반화하기에는 한계가 있다.",
)


def short_pdf(paragraphs: int) -> bytes:
    """문단이 1~2개뿐인 아주 짧은 제출물(문단끼리 멀리 떨어뜨려 따로 잡히게 한다)."""
    doc = pymupdf.open()
    page = doc.new_page()
    for i, text in enumerate(SHORT_PARAGRAPHS[:paragraphs]):
        top = 60 + i * 260
        page.insert_htmlbox(pymupdf.Rect(50, top, 545, top + 200), f"<p>{text}</p>")
    data = doc.tobytes()
    doc.close()
    return bytes(data)


def blank_pdf() -> bytes:
    doc = pymupdf.open()
    doc.new_page()
    data = doc.tobytes()
    doc.close()
    return bytes(data)
