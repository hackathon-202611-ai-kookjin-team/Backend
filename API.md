# 넘겨줘 API 계약서

프런트엔드(React)와 백엔드(FastAPI) 사이의 계약이다. 예시 JSON은 fake 모드 실제 응답을 줄여 옮긴 것이다.

- 기본 주소: `http://localhost:8000`, 모든 경로는 `/api`로 시작
- 자동 문서: `GET /docs`(Swagger), `GET /openapi.json`
- 접근 제어: 로그인은 없다(해커톤 범위). 인수인계마다 전임자·후임자 토큰이 있다(§8-1). `GET /api/health`와 만들기·시드만 토큰 없이 열린다.
- 시각 표기: 서버 시각(`created_at` 등)은 ISO 8601 UTC 문자열, 날짜는 `YYYY-MM-DD`(기관 현지 날짜, §8-2).
- 서버 설정 이름은 `NEOMGYEOJWO_*`다(`.env`). 예전 이름 `SEOLMYEONG_*`도 그대로 읽고, 둘 다 있으면 새 이름이 이긴다.
- 문서 번호: 경로는 §8에 있다(코드·화면 주석이 `API.md §8-4`처럼 가리킨다). §0은 모든 경로에 공통이다.

## 0. 공통

### 0-1. 오류 형식 (problem+json)

모든 오류는 `Content-Type: application/problem+json`, 같은 모양이다. 분기는 `code`로 하고, 사용자에게는 `message`(한국어)를 보여 준다.

```json
{
  "type": "/problems/handover-not-found",
  "title": "Handover not found",
  "status": 404,
  "code": "HANDOVER_NOT_FOUND",
  "message": "인수인계를 찾을 수 없어요. 링크를 다시 확인해 주세요.",
  "detail": "인수인계 nope을(를) 찾을 수 없습니다",
  "instance": "/api/handovers/nope"
}
```

`VALIDATION_ERROR`에는 `errors: [{loc, msg, type}]`가 추가된다. 넘겨줘에서만 쓰는 코드는 §8-8에 있다.

| status | code | 언제 |
|---|---|---|
| 400 | DOMAIN_ERROR | 기타 규칙 위반 |
| 404 | SPEECH_NOT_AVAILABLE | 질문을 읽어 주는 소리가 없음(음성 합성 꺼짐·실패, 아직 차례가 아닌 질문). 글로 진행한다 |
| 404 | QUESTION_NOT_FOUND / TURN_NOT_FOUND / AUDIO_NOT_FOUND / PAGE_NOT_FOUND / NOT_FOUND | 없음. `TURN_NOT_FOUND`는 이미 바뀌었거나 없는 차례 → 다시 조회 |
| 409 | TURN_NOT_ANSWERABLE | 이미 답한 차례, 끝난 질문의 지난 차례에 답함 |
| 409 | CONCURRENT_UPDATE / INVALID_TRANSITION | 동시 요청 충돌, 기타 상태 전이 위반 |
| 422 | VALIDATION_ERROR | 요청 형식 오류 |
| 422 | INVALID_ANSWER_INPUT | 녹음과 타자 답이 둘 다 없음, 녹음 형식·크기 |
| 422 | EMPTY_ANSWER | 인식된 내용 없음(다시 녹음 유도) |
| 422 | INVALID_SOURCE / EMPTY_SOURCE | 올린 문서 입력 문제(`message`에 구체적 사유) |
| 503 | SOURCE_UNAVAILABLE | 필요한 자료를 지금 쓸 수 없음(시연 데이터 `demo.json`이 없음 등) |
| 503 | TRANSCRIPTION_FAILED | 음성 인식 실패(답이 기록되지 않는다 — 같은 녹음을 다시 보낸다) |
| 500 | INTERNAL_ERROR | 서버 오류 |

### 0-2. `GET /api/health` — 상태 확인

토큰 없이 열린다.

```json
{
  "status": "ok",
  "ai": { "transcriber": "fake", "speech": "off", "handover": "fake" },
  "warnings": ["음성 인식 미설정: 서버가 녹음 답을 받아쓰지 못해 브라우저 받아쓰기(device_transcript)를 써요. …"]
}
```

- `ai.handover`: 넘겨줘의 업무 뽑기·질문 만들기·꼬리질문·인수인계서 정리·후임자 답·말로 고치기. `live`면 실제 Claude를 부르고, 그래도 시간 초과·실패·근거 검사 실패인 작업은 그때만 대본 대역으로 넘어간다(§8-9). `fake`면 늘 대본 대역(Anthropic 키가 없거나 `AI_MODE=fake`).
- `ai.transcriber`: `live`면 서버가 녹음 답을 받아쓴다(OpenAI `gpt-transcribe`). `fake`면 브라우저 받아쓰기(`device_transcript`)만 쓴다(§8-4 답하기).
- `ai.speech`: 질문 읽어 주기(음성 합성). `live`면 소리가 나오고, `off`면 읽어 주기 주소가 404다(§8-4).
- `warnings`: 운영자가 알아야 할 설정 문제(없으면 빈 배열). 예: `AI_MODE=live`인데 OpenAI 키가 없음.
- AI 사용량·비용은 API로 내보내지 않는다(서버에서 `uv run python -m app.usage_report`로 본다).

---

## 8. 넘겨줘 — 인수인계

무엇을 만드는지는 docs의 `design/넘겨줘_기획서.md`, 범위와 동작 규칙은 docs의 `design/SPEC.md`가 기준이다(기획서 "오늘" 전부 + 말로 고치기·내보내기·더 하기). 경로는 모두 `/api/handovers` 아래와 시연 시드 `/api/demo/handover-seed`다.

### 8-0. 원칙

- **AI는 질문만 한다.** 인수인계서 문장은 전임자의 답에서만 나온다. 문장마다 `basis`(근거 답)가 1개 이상 있어야 한다.
- **사실 확인은 코드가 한다.** 문장·질문에 나오는 숫자·부서명·사람·날짜는 근거 답이나 올린 문서에 있어야 한다(`app/domain/grounding.py`를 확장). 질문 속 숫자·용어는 문서에 있어야 한다.
- **검사에서 떨어지면**: AI가 정리한 문장은 버리고 한 번 다시 만든다. 그래도 떨어지면 그 답의 **원문을 그대로** 넣고 `raw: true`("정리 안 됨")로 표시한다. 노하우는 버리지 않는다.
- **개인정보**: 전사본과 AI가 정리한 문장에서 전화번호·주민등록번호·이메일은 서버가 가리고(`masked: true`, 예: `010-****-****`), 사람 이름으로 보이는 말은 가리지 않고 `pii_check: true`만 붙인다. 가린 뒤의 글로 근거 검사를 한다. 녹음은 가리지 못한다. 전임자가 직접 쓴 글은 가리지 않는다.
- **모르면 넘긴다.** 후임자 질문에 근거 문장이 없으면 답하지 않고 `forwarded`로 전임자에게 넘긴다.
- **시간 제한 없음.** 넘겨줘 답변에는 `time_limit_sec`가 없고 `ANSWER_TOO_LONG`도 내지 않는다(녹음 크기 제한 `NEOMGYEOJWO_MAX_AUDIO_BYTES`, 기본 15MB만 적용).
- 꼬리질문은 방금 한 말을 인용해 질문당 최대 2개, 한 번에 하나만 묻는다(물음표 하나). 답이 "없어요"류면 더 묻지 않는다.
- **내용 없는 답은 문장으로 남기지 않는다**: "네 그게 다예요"·"그 정도예요"·"그때그때 달라요"처럼 맺기만 하는 답(`is_closing_answer`)과, 꼬리질문에 한 "없어요"류 답(`is_none_answer`, 예: "딱히 정해진 건 없어요")은 원문(`raw`)으로도 넣지 않는다. 답 전체가 그 말일 때만이다("예외는 없어요. 다만 …"은 정리한다).

### 8-1. 접근 제어

로그인은 없다(해커톤 범위). 인수인계를 만든 응답에만 토큰 두 개가 실린다. 조회 응답에는 늘 `null`이다 — 화면이 받아서 보관한다.

| 토큰 | 누가 | 보내는 법 | 열 수 있는 것 |
|---|---|---|---|
| `owner_token` | 전임자 | `X-Handover-Token: <토큰>` | 이 인수인계의 전임자 경로 전부(§8-3~§8-6) |
| `successor_token` | 후임자 | `X-Handover-Token: <토큰>` | 후임자 경로(§8-7)만. **승인 전에는 409 `NOT_APPROVED_YET`** |

- 헤더를 실을 수 없는 요청(`<img>`, `<audio>`)은 `?token=<토큰>`.
- 토큰 없음 → 401 `HANDOVER_UNAUTHORIZED`, 다른 인수인계의 토큰이나 후임자 토큰으로 전임자 경로 → 403 `HANDOVER_FORBIDDEN`.
- 후임자에게 줄 링크는 `successor_url`(`/handover/{id}/successor?token=…`)로 응답에 함께 온다.

### 8-2. 날짜와 단계

- 날짜는 `YYYY-MM-DD`(기관 현지 날짜, Asia/Seoul). 서버 시각(`created_at` 등)은 이 문서 맨 위 "시각 표기"와 같다.
- **오늘(`today`)은 인수인계마다 따로 있다.** 실제 날짜 + 시연용으로 넘긴 날 수(`day_offset`). 질문 배분·진행률·단계는 모두 `today` 기준이다(시연에서 "다음 날로 넘기기"가 되게).
- `complete_by` = `departure_date` − 3일. 그날까지 인터뷰, 그 뒤 3일은 후임자 미리보기.

| `phase` | 언제 | 전임자 | 후임자 |
|---|---|---|---|
| `setup` | 인터뷰를 시작하기 전 | 발령일·문서·업무 목록·계획 | 못 엶 |
| `interview` | 시작 후 ~ `complete_by` 전날 | 오늘의 질문, 인수인계서 고치기 | 못 엶 |
| `review` | `complete_by`부터, 또는 모든 질문을 마쳤을 때 | 전체 확인·승인. **남은 질문도 승인 전까지 계속 답할 수 있다**(남은 것은 빈칸 경고) | 못 엶 |
| `preview` | 승인 후 ~ `departure_date` 전날 | 고치기, 후임자 질문에 답하기(바로 반영 + `changed_after_approval`) | 읽기·물어보기 |
| `moved` | `departure_date`부터 | 읽기만 | 읽기·물어보기(넘긴 질문은 쌓이기만 함) |

### 8-3. 시작 설정

#### `Handover`

```json
{
  "id": "hX3k9Qa2",
  "title": "○○구청 건축과 · 위반건축물 민원",
  "owner_name": "김지원",
  "departure_date": "2026-12-15",
  "complete_by": "2026-12-12",
  "today": "2026-12-03",
  "day_index": 1,
  "phase": "interview",
  "demo": true,
  "documents": [
    { "id": "d1", "name": "업무분장표.hwp", "kind": "duty_table", "pages": 1, "status": "ready" },
    { "id": "d2", "name": "위반건축물_처리지침.pdf", "kind": "manual", "pages": 3, "status": "ready" }
  ],
  "tasks_status": "ready",
  "tasks": [
    { "id": "t1", "name": "위반건축물 민원 접수·이관", "order": 1, "source": "document", "progress": 40 },
    { "id": "t2", "name": "이행강제금 부과", "order": 2, "source": "document", "progress": 0 }
  ],
  "plan": {
    "questions_per_day": 4, "suggested_per_day": 4,
    "total_questions": 36, "answered": 4, "days": 9, "finish_date": "2026-12-11"
  },
  "progress": 11,
  "owner_token": null, "successor_token": null, "successor_url": null,
  "created_at": "2026-12-03T00:10:00Z"
}
```

- `documents[].kind`: `duty_table`(업무분장표, 필수) · `manual`(매뉴얼·지침, 필수) · `previous_handover` · `memo_list`(공문 목록) · `complaint_log`(민원 대장) · `law` · `other`. 문서 없이 시작하면 `documents: []`.
- `documents[].status`: `ready | failed`. 변환은 쪽 그림 변환(PDF는 그대로, HWP·HWPX·DOCX·PPTX는 LibreOffice로 PDF, 사진은 한 쪽 PDF, 파일당 25MB)이고, 만들기 요청 안에서 끝난다(§8-9).
  - `ready`: 쪽 그림과 쪽마다 글자를 얻었다. `pages`는 실제 쪽 수(앞 30쪽까지, `NEOMGYEOJWO_MAX_PAGES`).
  - `failed`: 깨진 파일·지원 안 하는 형식·LibreOffice 없음 등으로 바꾸지 못했다. `pages: 0`, 쪽 그림 없음. **그 문서만 실패하고 만들기 요청은 201로 계속된다**(다른 문서는 그대로 변환·업무 뽑기). 화면은 "이 문서는 읽지 못했어요"를 보여 준다.
  - 시연 시드(§8-6)의 문서(PDF)도 같은 변환을 거친다.
- `tasks_status`: `ready` · `failed`(AI와 대본 대역 모두 업무를 뽑지 못함 → 빈 목록, 화면은 직접 입력을 권한다). 폴링하지 않는다(§8-9).
- `tasks[].source`: `document`(문서에서 뽑음) · `manual`(전임자가 직접 넣음). `progress`는 0~100, 그 업무에 배정된 질문 중 답했거나 "해당 없음"인 비율.
- `progress`는 전체 질문 기준 같은 비율.

#### `POST /api/handovers` → 201 `Handover` (토큰 포함)

`multipart/form-data`

| 필드 | 필수 | 설명 |
|---|---|---|
| `title` | ✔ | 자리 이름(예: "○○구청 건축과 · 위반건축물 민원"), 100자 이내 |
| `owner_name` | ✔ | 전임자 이름 |
| `departure_date` | ✔ | 발령일. `today` + 4일 이후여야 함(아니면 422 `DEPARTURE_TOO_SOON`) |
| `files` | | 업무 문서 여러 개. 없으면 `task_names`가 필요 |
| `kinds` | | `files`와 같은 순서의 `kind`. 빠지면 `other` |
| `task_names` | | 문서 없이 시작할 때 업무 이름 목록(JSON 문자열 배열) |

- 응답에만 `owner_token`·`successor_token`·`successor_url`이 실린다.
- 문서가 있으면 **변환과 업무 뽑기가 끝날 때까지 기다렸다가** 답한다(업무 뽑기 최대 25초, 넘으면 대본 대역, §8-9). 화면은 그동안 "문서를 읽고 있어요"를 보여 준다. 문서 없이 시작하면 `source: "manual"`.

#### `GET /api/handovers/{id}` → `Handover` (전임자)

#### `GET /api/handovers/{id}/documents/{document_id}/pages/{page}.png?w=1600` — 쪽 그림

PNG(`image/png`). `w`는 출력 너비(px, 360~2000, 생략하면 원본 긴 변 1600px), 목록 썸네일은 `?w=360`, `Cache-Control: private, max-age=86400, immutable`. `page`는 1부터.

- 전임자 토큰, 또는 **승인 뒤** 후임자 토큰(승인 전 후임자 토큰은 409 `NOT_APPROVED_YET`). `<img>`는 `?token=<토큰>`.
- 없는 문서·없는 쪽·변환에 실패한 문서(`status: "failed"`)는 404 `PAGE_NOT_FOUND`.
- 질문의 `anchor`(§8-4)가 짚는 곳은 이 그림 위에 `box`로 그린다.

#### `PUT /api/handovers/{id}/tasks` → `Handover` — 업무 목록 고치기·순서 정하기

```json
{ "tasks": [ { "id": "t2", "name": "이행강제금 부과" }, { "id": null, "name": "건축물대장 정정" } ] }
```

- 배열 순서가 곧 중요도 순서("후임자가 가장 헷갈릴 업무"가 1번)다. `id: null`은 새 업무, 빠진 업무는 지운다.
- `setup` 단계에서만. 그 뒤에는 409 `ALREADY_STARTED`.

#### `PUT /api/handovers/{id}/plan` → `Handover` — 하루 질문 수

```json
{ "questions_per_day": 4 }
```

- 1~10. `suggested_per_day`는 서버 제안값(남은 질문 ÷ `complete_by`까지 남은 날, 올림). 바꾸면 `days`·`finish_date`가 다시 계산된다. 어느 단계에서나 바꿀 수 있고 내일 배분부터 적용된다.

#### `POST /api/handovers/{id}/start` → `Handover` — 인터뷰 시작

- 업무마다 다섯 유형(§8-4 `kind`)으로 질문을 만들고 날짜별로 배분한다. 중요도가 높은 업무부터, 유형은 골고루.
- **질문을 다 만들 때까지 기다렸다가** 답한다(최대 35초, 넘으면 대본 대역, §8-9). `phase`가 `interview`로 바뀐다. 업무가 없으면 422 `NO_TASKS`.

### 8-4. 오늘의 질문

#### `GET /api/handovers/{id}/today` (전임자)

```json
{
  "today": "2026-12-03", "day_index": 1,
  "estimated_minutes": 8, "done": 1, "total": 4,
  "questions": [
    {
      "id": "q7", "task_id": "t1", "task_name": "위반건축물 민원 접수·이관",
      "kind": "exception",
      "status": "answered",
      "scheduled_date": "2026-12-03",
      "anchor": { "kind": "region", "document_id": "d2", "page": 1, "block": 4, "region_kind": "text",
                  "box": [0.1, 0.42, 0.9, 0.48], "label": "처리지침 1쪽", "excerpt": "접수 후 3일 이내 소관 부서로 이관한다." },
      "turns": [
        { "id": "q7-t1", "kind": "main",
          "prompt": "지침에는 '3일 이내 소관 부서로 이관한다'고 돼 있는데, 어느 부서로 보낼지 애매했던 민원이 있었나요?",
          "quote": null, "status": "answered", "transcript": "보통은 건축과로 보내요…",
          "speech_url": "/api/handovers/hX3k9Qa2/questions/q7/turns/q7-t1/speech?v=3f9a0c51e2" },
        { "id": "q7-t2", "kind": "follow_up",
          "prompt": "'보통은'이라고 하셨는데, 건축과로 보내지 않은 때는 어떤 경우였나요?",
          "quote": "보통은", "status": "pending", "transcript": null,
          "speech_url": "/api/handovers/hX3k9Qa2/questions/q7/turns/q7-t2/speech?v=b07d4e18a6" }
      ]
    }
  ]
}
```

- `kind`: `exception`(예외) · `people`(사람) · `schedule`(일정) · `mistake`(실수) · `practice`(실무) · `reask`(전임자가 "다시 묻게 하기"로 만든 것) · `successor`(후임자가 넘긴 질문, §8-7).
- `status`: `pending | answered | skipped`(나중에, 다음 날로 미룸) `| not_applicable`.
- `anchor`는 `{kind:"region", document_id, page, block, region_kind, box:[x0,y0,x1,y1], label, excerpt}`(`page`·`block`은 1부터). 문서 없이 시작한 업무와 `successor` 질문은 `null`.
  - 질문이 만들어질 때(시작 `start`, 시드) 서버가 그 문서 그 쪽에서 `excerpt`가 들어 있는 글 블록(문단·표)을 찾아 `box`(쪽 크기에 대한 0~1 비율, 왼쪽 위 원점)·`block`(1부터)·`region_kind`(`text`|`table`|`figure`)를 채운다. 띄어쓰기·줄바꿈 차이는 무시하고, 이어진 두세 블록에 걸치면 그 블록들을 합친 상자다. 화면은 쪽 그림(§8-3) 위에 이 상자를 그린다.
  - `label`은 "문서 이름(확장자 뺌) N쪽"(예: `처리지침.pdf` → "처리지침 1쪽"). 줄·문단 번호로 말하지 않는다.
  - 못 찾으면(문서 변환 실패, 글자가 없는 쪽, 인용이 문서에 없음) `box`·`block`은 `null`이고 질문은 그대로 나간다. 화면은 `label`과 `excerpt`만 보여 준다.
- `turns[].quote`: 꼬리질문이 인용한 직전 답의 표현. 서버가 직전 전사본에 그대로 있는지 확인한 것만 나간다.
- `turns[].speech_url`: 그 턴을 읽어 주는 소리(아래 "질문 읽어 주기"). 늘 실려 오고, 주소를 직접 조립하지 말고 이 값을 그대로 쓴다(`?v=`는 문장의 지문 — 문장이 바뀌면 주소가 바뀐다). 음성 합성이 꺼져 있으면 그 주소가 404다.
- 오늘 몫을 다 끝내면 `questions`는 오늘 답한 것만 담고 `done == total`.

#### `POST /api/handovers/{id}/questions/{qid}/turns/{turn_id}/answer` — 답하기

`multipart/form-data`. 녹음(`audio`)이나 타자 답(`transcript`) 중 하나를 보낸다.

| 필드 | 필수 | 설명 |
|---|---|---|
| `audio` | audio·transcript 중 하나 | 녹음 |
| `transcript` | 〃 | 타자로 답하기. **넘겨줘에서는 늘 허용** |
| `device_transcript` | | 브라우저 받아쓰기(서버 인식이 없거나 실패했을 때만 사용) |
| `client_attempt_id` | | 화면이 답 하나마다 만드는 id. 같은 id 재전송(응답을 못 받고 다시 보냄)은 같은 결과 |
| `duration_sec` | audio일 때 ✔ | 녹음 길이. 상한 없음 |

응답:
```json
{
  "question_id": "q7", "turn_id": "q7-t1",
  "answer_id": "a19",
  "transcript": "보통은 건축과로 보내요. 그런데 도로를 점용한 경우는 건설과로 넘겨요.",
  "masked": false, "pii_check": false,
  "next_turn": { "id": "q7-t2", "kind": "follow_up", "prompt": "…", "quote": "보통은", "status": "pending", "transcript": null, "speech_url": "…" },
  "question_done": false,
  "document_changes": { "task_id": "t1", "added": ["s31"], "updated": [], "dropped": 0, "raw": 0 },
  "progress": 13
}
```

- `transcript`는 개인정보를 가린 뒤의 글이다(§8-0). 가린 것이 있으면 `masked: true`, 이름으로 보이는 말이 있으면 `pii_check: true`.
- 답이 기록되면 그 업무 항목만 다시 정리한다(전체를 다시 쓰지 않음). `document_changes.dropped`는 유스케이스 마지막 관문에서 버린 AI 문장 수(발표용 측정치). 실제 Claude 감싸기 안에서 다시 만들며 버린 문장은 서버 로그에만 남는다. `raw`는 다시 만들어도 떨어져 원문으로 넣은 문장 수.
- 근거 검사(§8-0): 정리 문장의 숫자·날짜·인용 용어·부서명·직책·직함 붙은 이름은 그 근거 답이나 올린 문서의 쪽 글자에 있어야 한다. 꼬리질문(`next_turn`)은 인용이 방금 답에 그대로 있고, 질문 속 사실이 방금 답·앞선 답·짚은 문장과 그 쪽 글자에 있으며, 쪽·줄 번호와 답을 미리 말하는 꼴("~때문이죠?")이 없을 때만 낸다. 걸리면 꼬리질문 없이 `next_turn: null`.
- 내용 없는 답(§8-0): 본 질문의 "없어요"류 → 꼬리질문 없이 끝, 그 칸에 "없음(전임자 답)". 본 질문을 맺기만 한 답("그때그때 달라요") → 문장 없이 사례를 묻는 꼬리질문은 낸다. 꼬리질문의 답이 "없어요"류·맺기만 한 답 → `question_done: true`, 문장 없음(`added: []`, `raw: 0`). 끝내 내용이 없으면 그 칸은 빈칸으로 남는다.
- 실제 Claude가 정리 결과로 빈 목록을 내면 그대로 믿는다. 다만 답에 숫자·부서·직책 이름이 있거나 40자(공백·문장부호 뺌)를 넘으면 대본 대역(원문 `raw`)으로 넘겨 노하우를 버리지 않는다.
- 정리가 늦으면 `document_changes: null`로 먼저 답하고, 인수인계서 조회에 나중에 반영된다.
- **녹음 답의 글자는 서버 음성 인식이 기준이다**(`GET /api/health`의 `ai.transcriber: "live"`일 때 — OpenAI `gpt-transcribe`. 침묵·소음에서 지어내지 않는 모델이라 고른 것이다). 응답의 `transcript`가 서버가 들은 말이고 화면은 이것을 보여 준다(브라우저 받아쓰기와 다를 수 있다). 받아쓸 때 그 업무 이름과 질문이 짚은 문장의 낱말을 용어 힌트(`keywords`)로 준다.
  - 서버 인식이 실패하거나 `NEOMGYEOJWO_STT_TIMEOUT_SEC`(8초)를 넘기면: `device_transcript`가 있으면 그것으로 이어 가고(200), 없으면 503 `TRANSCRIPTION_FAILED`(답이 기록되지 않는다 — 같은 녹음을 다시 보낸다).
  - 침묵·소음·알아들을 수 없는 녹음은 지어내지 않고 422 `EMPTY_ANSWER`다(`device_transcript`가 있어도 — 브라우저가 주운 소리가 읽어 준 질문일 수 있다).
  - 서버에 음성 인식이 없으면(`ai.transcriber: "fake"`) `device_transcript`가 유일한 글자다: 빠지면 503 `TRANSCRIPTION_FAILED`, 비어 있으면 422 `EMPTY_ANSWER`.
  - 받은 녹음은 답이 기록될 때 함께 보관된다(§8-5 녹음 듣기). 근거의 녹음 위치(`start_ms`·`end_ms`)는 지금은 녹음 전체(0 ~ 녹음 길이)다.
  - 같은 `client_attempt_id` 재전송은 음성 인식을 다시 부르지 않고 그때의 결과를 그대로 준다.
- 타자 답(`transcript`)이 함께 오면 타자 답이 먼저다.
- 오류(형식은 §0-1): 침묵 422 `EMPTY_ANSWER`, 인식 실패 503 `TRANSCRIPTION_FAILED`, 녹음·타자 답이 둘 다 없거나 녹음 형식·크기가 맞지 않음 422 `INVALID_ANSWER_INPUT`, 이미 답한 차례에 다른 답 409 `TURN_NOT_ANSWERABLE`.

#### `POST /api/handovers/{id}/questions/{qid}/skip` → 질문 — 나중에 · 해당 없음

```json
{ "reason": "later" }
```
- `later`: 다음 날 몫 맨 앞으로 옮긴다(`status: "skipped"`, `scheduled_date`가 바뀜).
- `not_applicable`: "해당 없음"으로 기록하고(`status: "not_applicable"`) 진행률에 넣는다. 인수인계서에는 "○○ 업무에는 예외가 없음 (전임자 답)"처럼 근거가 붙은 문장으로 남는다.

#### `POST /api/handovers/{id}/questions/pull` → `today` 응답 — 더 하기

본문 없음. 다음 날 몫의 맨 앞 질문 하나를 **오늘**로 당겨 온다.

- 오늘 몫(`done == total`)을 다 끝낸 뒤에만 된다. 아니면 409 `TODAY_NOT_DONE`. 당길 질문이 없으면 409 `NOTHING_TO_PULL`.
- 응답은 `GET /today`와 같은 모양에 당겨 온 질문이 더해지고, `plan`이 함께 온다. 뒷날 몫이 앞으로 당겨져서 `plan.finish_date`가 앞당겨질 수 있다(하루 몫 수는 그대로).
- `interview`·`review` 단계에서만.

#### 질문 읽어 주기 — `GET /api/handovers/{id}/questions/{qid}/turns/{turn_id}/speech`

전임자 토큰. 응답은 `audio/mpeg`(MP3) 바이트, 헤더 `X-Speech-Duration-Ms`(길이), `Cache-Control: private, max-age=86400`. 주소는 `turns[].speech_url`을 그대로 쓴다(`<audio>`라 `?token=`을 붙인다).

- **읽는 말은 그 턴의 `prompt` 그대로다**(낱말을 더하지 않는다). 같은 문장은 한 번만 만들어 두고 다시 쓴다(서버의 소리 보관소, `.data/speech`). 꼬리질문은 만들어지는 순간, 오늘 몫 질문은 인터뷰를 시작할 때 뒤에서 미리 만들기 시작한다.
- **404 `SPEECH_NOT_AVAILABLE`**(화면은 소리 없이 글로 진행한다):
  - 음성 합성이 꺼져 있다(`GET /api/health`의 `ai.speech: "off"` — OpenAI 키가 없거나 `NEOMGYEOJWO_TTS_ENABLED=false`).
  - 합성 실패·시간 초과(10초). 실패한 문장은 30초 동안 다시 만들지 않는다.
  - 아직 차례가 오지 않은 질문(`scheduled_date`가 오늘 뒤이거나 아직 배정되지 않음). 오늘과 지난날 질문은 들을 수 있다.
- 없는 질문은 404 `QUESTION_NOT_FOUND`, 없는 턴은 404 `TURN_NOT_FOUND`.

### 8-5. 자라는 인수인계서

#### `GET /api/handovers/{id}/document` (전임자)

```json
{
  "handover_id": "hX3k9Qa2", "today": "2026-12-03", "progress": 13, "approved_at": null,
  "approval_notes": { "gaps": 4, "raw_sentences": 0, "pii_check_sentences": 0, "audio_pii_notice": true },
  "tasks": [
    {
      "task_id": "t1", "name": "위반건축물 민원 접수·이관", "progress": 40,
      "sections": {
        "procedure": [],
        "exceptions": [
          { "id": "s31", "text": "도로를 점용한 위반건축물 민원은 건축과가 아니라 건설과로 이관한다.",
            "basis": [ { "answer_id": "a19", "question_id": "q7", "turn_id": "q7-t1",
                         "quote": "도로를 점용한 경우는 건설과로 넘겨요", "start_ms": 2100, "end_ms": 5400 } ],
            "edited": false, "original_text": null,
            "raw": false, "masked": false, "pii_check": false,
            "changed_after_approval": false,
            "added_on": "2026-12-03", "is_new_today": true }
        ],
        "people": [], "schedule": [], "mistakes": []
      },
      "gaps": ["procedure", "people", "schedule", "mistakes"]
    }
  ]
}
```

- `sections` 다섯 칸: `procedure`(절차 요약) · `exceptions`(예외와 판단 기준) · `people`(협의할 사람) · `schedule`(연간 일정) · `mistakes`(자주 하는 실수).
- `basis[]`: 근거 답. `start_ms`·`end_ms`는 그 녹음 안의 위치(타자 답이면 `null`). 문장마다 1개 이상.
- `gaps`: 아직 문장이 없는 칸. 화면의 "빈 곳 경고"에 쓴다.
- `is_new_today`: `added_on == today`. 화면의 "변경 표시"에 쓴다.
- `raw`: 근거 검사를 끝내 통과하지 못해 답 원문을 그대로 넣은 문장("정리 안 됨", §8-0). 직접 고치기·말로 고치기를 하면 `false`가 된다.
- `masked`·`pii_check`: §8-0의 개인정보 표시.
- `changed_after_approval`: 승인한 뒤에 새로 생기거나 바뀐 문장("승인 후 바뀜"). 승인 전에는 늘 `false`.

#### `PATCH /api/handovers/{id}/document/sentences/{sid}` → 문장 — 직접 고치기

```json
{ "text": "도로를 점용한 위반건축물 민원은 건설과 도로관리팀으로 이관한다." }
```
- `edited: true`, `original_text`에 AI가 정리한 문장이 남는다. `basis`는 그대로 유지한다.
- 전임자가 쓴 글이라 근거 검사와 개인정보 가림을 하지 않는다(`raw`·`masked`·`pii_check`가 `false`가 된다). 화면은 "전임자 수정"으로 표시한다.
- 빈 글이면 그 문장을 지운다(204).

#### 말로 고치기 (범위 선택 + 전/후 확인)

3단계로 진행한다. 제안(propose) → 확인 후 반영(apply) 또는 버리기(discard).

##### `POST /api/handovers/{id}/document/voice-edit` → 201 `VoiceEditProposal` — 제안 만들기

`multipart/form-data`. 1~5개 문장을 선택하고 말하면 AI가 고친 뒤 초안(제안)을 만든다. 문서는 아직 바뀌지 않는다.

| 필드 | 필수 | 설명 |
|---|---|---|
| `sentence_ids` | ✔ | 고칠 문장 id 목록(JSON 배열 문자열, 같은 업무 1~5개) |
| `audio` | | 고치는 말 녹음(예: "교통과가 아니라 주차관리과야") |
| `device_transcript` | | 타자 입력 또는 브라우저 받아쓰기(audio 없을 때 필수) |
| `client_attempt_id` | | 같은 id 재전송은 같은 결과(멱등) |
| `duration_sec` | | 녹음 길이(초). audio가 있을 때 필수 |

응답:
```json
{
  "proposal_id": "ve-…",
  "task_id": "t-…",
  "instruction": "교통과가 아니라 주차관리과야",
  "before": [{ "id": "s-…", "section": "procedure", "text": "교통과로 이관한다." }],
  "after":  [{ "section": "procedure", "text": "주차관리과로 이관한다." }],
  "fallback": false
}
```
- `before`: 선택한 문장의 현재 스냅샷. `after`: AI가 제안한 고친 문장 목록.
- `fallback: true`이면 고친 안을 만들지 못했다 — `after`는 `before`와 같다. 화면은 다시 말하기나 직접 고치기를 권한다.
- 대본 모드(`AI_MODE=fake`)와 실제 AI가 실패했을 때는 "A(이/가) 아니라 B"·"A 말고 B"·"A를 B로 바꿔" 꼴의 말만 코드가 A→B로 바꾼다(바뀌면 `fallback: false`). 그 밖의 말은 `fallback: true`.
- 오류: 422 `VALIDATION_ERROR`(문장 0개·6개 이상·다른 업무 섞임·받아쓰기 없음), 503 `TRANSCRIPTION_FAILED`, 404 `SENTENCE_NOT_FOUND`, 409 `MOVED_READ_ONLY`, 401/403.

##### `POST /api/handovers/{id}/document/voice-edit/{proposal_id}/apply` → `VoiceEditApply` — 반영

제안을 인수인계서에 반영한다.

응답:
```json
{
  "document_changes": { "task_id": "t-…", "added": [], "updated": ["s-…"], "dropped": 0, "raw": 0 },
  "sentences": [ /* 해당 업무의 현재 문장 전체 */ ]
}
```
- 반영하면 첫 번째 선택 문장의 id를 이어 쓰고(`edited: true`, `original_text`에 원래 문장), 나머지는 교체된다.
- 근거(`basis`)는 선택 문장들의 근거 합 + 고친 말(`answer_id`가 `ve-a…`). 고친 말 녹음은 다른 답과 같은 `GET …/answers/{answer_id}/audio`로 들린다(전임자 언제나, 후임자 승인 뒤). 녹음 없이 받아쓰기만 보냈으면 404 `AUDIO_NOT_FOUND`.
- 같은 녹음을 `GET /api/handovers/{id}/voice-edit-audio/{audio_id}`(`audio_id` = 근거의 `answer_id`)로도 받을 수 있다. 권한·오류는 위와 같다. 화면은 답 녹음 주소를 쓰면 된다.
- 오류: 404 `PROPOSAL_NOT_FOUND`, 409 `PROPOSAL_STALE`(제안 이후 문장이 바뀜 — 다시 제안하게 한다), 401/403.

##### `DELETE /api/handovers/{id}/document/voice-edit/{proposal_id}` → 204 — 버리기

제안을 버린다. 문서는 바뀌지 않는다.
- 오류: 404 `PROPOSAL_NOT_FOUND`, 401/403.

#### `POST /api/handovers/{id}/document/sentences/{sid}/reask` → 201 질문 — 다시 묻게 하기

```json
{ "note": "부서 이름이 틀렸어요" }
```
- 그 문장과 근거 답을 바탕으로 꼬리질문을 하나 만들어 **오늘** 몫 맨 앞에 넣는다(`kind: "reask"`). 답하면 그 문장이 다시 정리된다.

#### 녹음 듣기 — `GET /api/handovers/{id}/answers/{answer_id}/audio`

`audio/*` 바이트. 전임자·후임자 토큰 모두 열 수 있다(후임자는 승인 후). 타자 답이면 404 `AUDIO_NOT_FOUND`.

#### `POST /api/handovers/{id}/approve` → `Handover` — 후임자에게 넘기기

```json
{ "accept_gaps": false }
```
- 빈 칸(`gaps`)이 있는데 `accept_gaps: false`면 409 `GAPS_REMAIN`, `detail`에 업무별 빈 칸 목록. 화면이 경고를 보여 주고 전임자가 확인하면 `true`로 다시 보낸다.
- 승인하면 `phase: "preview"`, `approved_at`이 채워진다.
- 승인 화면용 알림은 `GET /document`의 `approval_notes`로 미리 본다: `{ "gaps": 4, "raw_sentences": 1, "pii_check_sentences": 2, "audio_pii_notice": true }`. `audio_pii_notice`는 녹음에 개인정보가 남아 있을 수 있음을 알리는 표시(늘 `true`, 화면이 문구를 보여 준다).
- **승인 뒤에도** 고치기·말로 고치기·후임자 질문에 답하기를 할 수 있다. 바뀐 문장은 후임자 화면에 바로 반영되고 `changed_after_approval: true`가 붙는다. 다시 승인할 필요는 없다.

#### 내보내기 — `GET /api/handovers/{id}/export.hwpx`

`application/hwp+zip` 바이트, `Content-Disposition: attachment; filename="handover.hwpx"; filename*=UTF-8''<퍼센트 인코딩된 파일명>`. 전임자는 항상, 후임자는 승인 후에만.

- 승인 전후 언제나 된다(전임자 토큰). 승인 전이면 문서 맨 위에 "초안 — 전임자 승인 전".
- 사무인계인수서 서식(A4). 1쪽: 제목 "사 무 인 계 인 수 서", 기본 정보 표(업무·인계자·인수자·발령일·인계인수일·작성일·상태), "1. 업무 현황" 표(순번·업무·정리된 내용·빈 칸). 2쪽부터: "2. 업무별 인수인계 사항" — 업무마다 `구분 | 내용` 표에 다섯 칸을 순서대로, 끝에 "위와 같이 인계인수합니다."·날짜·서명 표(인계자·인수자·입회자).
- 내용 칸은 문장마다 한 줄("• "). "정리 안 됨"·"전임자 수정"·"승인 후 바뀜" 표시는 글로 남기고, 빈칸은 "(아직 답 없음)". 인수자 이름은 저장하지 않으므로 빈칸으로 둔다.
- 엔진 파일(`tools/hwpx_engine/build.mjs`)이 없으면 503 `EXPORT_UNAVAILABLE`. 엔진 실패·타임아웃이면 503 `EXPORT_FAILED`.
- 후임자 토큰으로 승인 전에 부르면 409 `NOT_APPROVED_YET`. 토큰 없으면 401 `HANDOVER_UNAUTHORIZED`.

```
GET /api/handovers/{id}/export.hwpx
X-Handover-Token: <owner_token>  (또는 ?token=<token>)

→ 200 application/hwp+zip
Content-Disposition: attachment; filename="handover.hwpx"; filename*=UTF-8''%EC%9D%B8%EC%88%98%EC%9D%B8%EA%B3%84%EC%84%9C.hwpx
<hwpx 바이트>
```

### 8-6. 시연

#### `POST /api/demo/handover-seed?reset=false` → 201 | 200 `Handover` (토큰 포함)

- 가상의 "○○구청 건축과 · 위반건축물 민원" 업무분장표 1장 + 처리지침 2~3쪽으로 인수인계를 하나 만들고, 1~2일차 답을 미리 채운다. 실존 기관·인물이 아니다.
- 이미 있으면 그대로 돌려준다(200). `reset=true`면 시드가 만든 것만 바꿔 끼운다.

#### `POST /api/handovers/{id}/demo/next-day` → `Handover` — 다음 날로 넘기기

- `day_offset`을 1 늘린다. 답하지 않은 오늘 질문은 다음 날로 밀린다. `complete_by`에 닿으면 `phase: "review"`.
- `demo: true`인 인수인계에서만. 아니면 403 `DEMO_ONLY`.
- AI·음성 API가 없거나 끊기면 시연 대역(대본, `sample_data/handover_demo/demo.json`)이 같은 흐름을 낸다.

### 8-7. 후임자

#### `GET /api/handovers/{id}/successor/document` (후임자, 승인 후)

§8-5와 같은 모양에서 `original_text`와 `approval_notes`를 뺀다. `edited`("전임자 수정")·`raw`("정리 안 됨")·`changed_after_approval`("승인 후 바뀜")·`masked`는 남긴다.

#### `POST /api/handovers/{id}/successor/ask` — 인수인계서에 물어보기

```json
{ "question": "불법 주차 민원은 어디로 보내요?" }
```

근거가 있으면:
```json
{ "status": "answered",
  "answer": "도로를 점용한 위반건축물 민원은 건설과로 이관합니다.",
  "sentences": ["s31"],
  "basis": [ { "answer_id": "a19", "quote": "도로를 점용한 경우는 건설과로 넘겨요", "start_ms": 2100, "end_ms": 5400 } ],
  "forwarded_question_id": null }
```

근거가 없으면(지어내지 않는다):
```json
{ "status": "forwarded",
  "answer": null, "sentences": [], "basis": [],
  "forwarded_question_id": "q88" }
```

- `answered`의 `answer`는 인용한 문장(`sentences`)에서만 만든다. 그 문장의 숫자·부서명·사람·날짜가 아닌 것이 들어가면 버리고 `forwarded`로 바꾼다.
- `forwarded`면 전임자 쪽에 `kind: "successor"` 질문이 **오늘** 몫으로 생긴다. 전임자가 답하면 인수인계서에 반영되고, 후임자는 같은 질문을 다시 물으면 답을 받는다.
- `moved` 단계에서는 넘긴 질문이 쌓이기만 하고 답을 기다린다.

#### `GET /api/handovers/{id}/successor/asked` — 내가 넘긴 질문

`[{ "question_id": "q88", "question": "…", "status": "pending" | "answered", "asked_at": "…" }]`

### 8-8. 오류 코드 (넘겨줘에서 새로 생김)

| status | code | 언제 |
|---|---|---|
| 401 | HANDOVER_UNAUTHORIZED | 토큰이 없거나 틀림 |
| 403 | HANDOVER_FORBIDDEN | 다른 인수인계의 토큰, 후임자 토큰으로 전임자 경로 |
| 403 | DEMO_ONLY | 시연용이 아닌 인수인계에서 다음 날로 넘기기 |
| 404 | HANDOVER_NOT_FOUND | 인수인계가 없음 |
| 404 | SENTENCE_NOT_FOUND | 문장이 없음 |
| 409 | ALREADY_STARTED | 시작한 뒤 업무 목록을 고치려 함 |
| 409 | NOT_APPROVED_YET | 승인 전에 후임자 경로 |
| 409 | MOVED_READ_ONLY | 발령일 이후(moved 단계)에 전임자가 쓰기를 시도함(답하기·나중에·고치기·승인·계획 바꾸기·다시 묻기) |
| 409 | GAPS_REMAIN | 빈 칸이 있는데 `accept_gaps` 없이 승인 |
| 409 | TODAY_NOT_DONE | 오늘 몫을 끝내기 전에 더 하기 |
| 409 | NOTHING_TO_PULL | 더 하기로 당길 질문이 없음 |
| 503 | EXPORT_UNAVAILABLE | HWPX 내보내기 엔진(`tools/hwpx_engine`)이나 런타임이 없음 |
| 503 | EXPORT_FAILED | HWPX 내보내기 엔진 실패·시간 초과 |
| 422 | DEPARTURE_TOO_SOON | 발령일이 너무 가까워 인터뷰 기간이 없음 |
| 422 | NO_TASKS | 업무 없이 시작 |

그 밖의 공통 오류(`VALIDATION_ERROR`, `EMPTY_ANSWER`, `TRANSCRIPTION_FAILED`, `SPEECH_NOT_AVAILABLE`, `PAGE_NOT_FOUND` 등)는 §0-1의 표에 있다.

### 8-9. 결정 (2026-11-28)

- **토큰**: 헤더 하나 `X-Handover-Token`. 서버가 토큰을 보고 전임자인지 후임자인지 가린다(§8-1).
- **오래 걸리는 AI 작업은 동기로 기다린다.** 문서 변환·업무 뽑기(`POST /api/handovers`)와 질문 만들기(`POST …/start`)는 요청 하나가 끝날 때까지 기다렸다가 결과를 준다. 상태 폴링은 없다. 화면은 그동안 기다림 표시만 한다.
- **대본 대역으로 넘어가는 시간**: 아래 시간 안에 실제 AI가 답하지 않거나 실패하면 그 작업만 대본 대역으로 넘어간다. 값은 설정(`.env`)으로 바꿀 수 있고, 리허설하며 다듬는다.

| AI 작업 | 기본값 | 설정 이름 |
|---|---|---|
| 업무 뽑기 | 25초 | `NEOMGYEOJWO_HANDOVER_TASKS_TIMEOUT_SEC` |
| 질문 만들기 | 35초 | `NEOMGYEOJWO_HANDOVER_QUESTIONS_TIMEOUT_SEC` |
| 꼬리질문 | 6초 | `NEOMGYEOJWO_FOLLOW_UP_TIMEOUT_SEC` |
| 인수인계서 정리 | 15초 | `NEOMGYEOJWO_HANDOVER_SUMMARY_TIMEOUT_SEC` |
| 후임자 답 | 15초 | `NEOMGYEOJWO_HANDOVER_ANSWER_TIMEOUT_SEC` |

- 실제 AI가 붙었는지는 `GET /api/health`의 `ai.handover`(`live`/`fake`, §0-2). 모델은 업무 뽑기·질문 만들기 = `NEOMGYEOJWO_QUESTION_MODEL`, 꼬리질문·후임자 답 = `NEOMGYEOJWO_FOLLOW_UP_MODEL`, 정리 = `NEOMGYEOJWO_EVALUATION_MODEL`, 말로 고치기 = `NEOMGYEOJWO_HANDOVER_VOICE_EDIT_MODEL`.
- 꼬리질문·정리는 근거 검사에 걸리면 문제를 알려 주고 한 번 다시 만든다. 또 걸리거나 제한 시간의 절반이 지나면 대본 대역(정리는 대본 문장 또는 답 원문 `raw: true`, 내용 없는 답이면 빈 목록). 꼬리질문은 물음표가 둘 이상이어도 다시 만든다.
- 질문 만들기에서 실제 AI가 일부 업무·유형을 못 만들면 그 자리만 대본 대역의 질문으로 채운다. 실제 AI 질문의 `anchor.excerpt`는 서버가 그 쪽 글자에 실제로 있는지 확인하고, 없으면 `anchor: null`(질문은 남긴다).
