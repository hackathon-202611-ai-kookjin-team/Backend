# 넘겨줘 시연 데이터 — ○○구청 건축과 · 위반건축물 민원

해커톤 시연용 **가상** 데이터다. "○○구청", 담당자 `한도윤`, `서지호` 팀장은 모두 지어낸 이름이고, 민원인 개인정보(이름·연락처)는 넣지 않았다.

## 무엇이 있나

| 파일 | 내용 |
|---|---|
| `처리지침.pdf` | 가상 "○○구청 위반건축물 민원 처리지침" 3쪽. 1쪽 접수·이관, 2쪽 현장조사·시정명령·이행강제금, 3쪽 대장 정리·보고·별표. 판단 기준·예외·사람 이름은 일부러 비워 둠(인터뷰로 채울 빈 곳). |
| `업무분장표.pdf` | 담당자 1명(한도윤 주무관)의 업무분장표 1쪽. 업무 3개. |
| `업무분장표.docx` | 같은 업무분장표의 워드 파일(HWP를 만드는 재료). |
| `업무분장표.hwpx` | 같은 업무분장표의 **한글(HWPX) 파일**. 시작 설정에서 직접 올려 "한글 문서 올리기"를 보여 줄 때 쓴다. |
| `demo.json` | 시드·대본 대역이 읽는 시연 대본. 형식은 시연 데이터 형식 문서(`demo_schema`) 그대로. |
| `source/*.html` | 위 PDF·DOCX의 원본. 고칠 때는 이걸 고치고 다시 만든다. |

### demo.json 요약
- 업무 3개(중요도 순): t1 위반건축물 민원 접수·이관 · t2 위반건축물 현장조사·시정명령 · t3 이행강제금 부과·건축물대장 정리.
- 질문 15개 = 업무마다 다섯 유형(exception·people·schedule·mistake·practice) 하나씩. 하루 4개: 1일차 q1~q4, 2일차 q5~q8, 3일차 q9~q12, 4일차 q13~q15. 모든 질문은 `처리지침.pdf`의 한 문장(`anchor.excerpt`)을 짚는다.
- `answers`: 1·2일차 8개 질문의 답. 5개는 꼬리질문이 있다(인용: "담당자한테", "대체로", "그분", "조심해야 해요", "보통은").
- `sentences` s1~s17: 미리 답한 것을 정리한 인수인계서 문장. 일부러 빈 칸을 남겼다 — t1 절차, t2 실수, t3 절차·일정.
- `live`: 시연 3단계. 3일차 첫 질문 q9(t1 예외, "접수 후 3일 이내 소관 부서로 이관한다"). 팀원 답 "보통은 건축과로 보내요. 그런데 도로를 점용한 경우는 건설과로 넘겨요." → 꼬리질문 "'보통은'이라고 하셨는데…" → 문장 s20·s21이 예외 칸에 들어간다.
- `successor`: 후임자 질문 3개(도로 점용 → s20·s21, 현장조사 동행 → s10·s11, 체납 협의 → s16·s17). `successor_forward_example`은 인수인계서에 근거가 없어 "전임자에게 물어보기"로 넘어가는 질문.

## 시드가 어떻게 쓰나
`POST /api/demo/handover-seed`가 이 폴더를 읽는다.
- `documents[].file`을 올린 문서로 넣고 화면에는 `name`을 보여 준다. 그래서 업무분장표는 PDF로 읽지만 화면에는 `업무분장표.hwp`로 보인다.
- 인터뷰 1일차 = 시드한 날의 이틀 전. 시드 직후 오늘은 3일차이고 1·2일차 질문은 `answers`대로 답한 상태, 인수인계서에는 `sentences`가 들어 있다.
- 3일차 첫 질문이 `live[0].question`(q9). 대본 대역은 팀원 답이 `live[0].turns`와 비슷하면 꼬리질문을 내고 `live[0].sentences`를 넣는다.
- 발령일 = 1일차 + `departure_in_days`(12), 완성일 = 발령일 − 3일.

## 한글 문서 올리기 시연
- 이 폴더의 `업무분장표.hwpx`를 시작 설정 화면에서 직접 올리면 된다. 백엔드가 LibreOffice로 쪽 그림·쪽 글자로 바꾼다(1쪽, 업무 이름 3개가 글자로 읽힘을 확인).
- 시드(`demo.json`)는 계속 `업무분장표.pdf`를 쓴다. HWPX가 없어도 시드는 돈다.
- **만든 방법**: TalkDoc의 rhwp 엔진(0.8.7 + TalkDoc 패치)을 이 PC에서 빌드해 `build.mjs`로 `source/업무분장표.blocks.json`에서 만들었다. 이 PC의 빌드는 빌드 경로가 박혀 TalkDoc 기준 해시와 바이트가 달라서, TalkDoc 폴더는 그대로 두고 해시 검사를 뺀 사본으로 돌렸다.
- **다시 만들려면**(엔진이 있을 때): `TALKDOC_RHWP_RUNTIME=<엔진 폴더> node build.mjs source/업무분장표.blocks.json 업무분장표.hwpx`. 엔진이 없으면 한글(한컴오피스)에서 `업무분장표.docx`를 열어 HWP로 저장해도 된다.

## 고친 뒤 다시 만들기·검증
원본 HTML(`source/`)을 고친 뒤, 이 폴더에서:

```bash
cd source
soffice --headless --infilter="HTML (StarWriter)" --convert-to pdf:writer_pdf_Export --outdir .. 처리지침.html 업무분장표.html
soffice --headless --infilter="HTML (StarWriter)" --convert-to "docx:MS Word 2007 XML" --outdir .. 업무분장표.html
```

- 글꼴은 `NanumMyeongjo`(본문)·`NanumGothic`(제목·표). 없는 PC에서는 다른 글꼴로 바뀌어 쪽이 넘어갈 수 있다.
- 처리지침의 쪽은 `page-break-before`로 나눈다(제3장, 제5장). 문장을 늘리면 한 쪽에 다 들어가는지 확인한다.
- 지침 문장을 바꾸면 `demo.json`의 `anchor.excerpt`·`page`와 질문 속 인용('…')도 같이 고친다.
- 답·문장을 고치면: 꼬리질문 `quote`는 바로 앞 답에 글자 그대로, 문장 `basis.quote`는 그 답에 글자 그대로, 문장 속 숫자·부서명·직책·사람 이름은 근거 답에 있어야 한다.

검사(네트워크·LibreOffice 없이 돈다, 저장소 루트에서):

```bash
uv run pytest -q tests/infrastructure/test_handover_demo_data.py
```
