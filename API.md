# 넘겨줘 API 계약서

프런트엔드(React)와 백엔드(FastAPI) 사이의 계약이다. 예시 JSON은 fake 모드 실제 응답을 줄여 옮긴 것이다.

- **넘겨줘(인수인계) 경로는 §8**(초안, 아직 구현 전). §0~§7은 설명해봐에서 가져온 지금 코드 기준이다.
- 기본 주소: `http://localhost:8000`, 모든 경로는 `/api`로 시작
- 자동 문서: `GET /docs`(Swagger), `GET /openapi.json`
- 접근 제어는 토큰 두 가지다(§0-1): 교수용 API는 **교수 토큰**, 학생 API는 **그 응시의 세션 토큰**. 측면 카메라 업로드는 업로드 토큰으로 인증한다. 로그인은 없다(해커톤 범위).
- 시각 표기
  - 서버 시각(`created_at` 등): ISO 8601 UTC 문자열
  - 클라이언트 시각(`*_ms`): **`Date.now()` epoch ms**. PC와 휴대폰이 각자 시계를 쓰지만 보통 수백 ms 이내로 맞으므로 증거 구간(±10초) 정렬에 충분하다.
  - 리포트 `timeline`의 값은 그 턴에서 **질문이 보인 순간을 0**으로 한 상대 ms다.

## 0. 원칙과 경계

| 구분 | 엔드포인트 | 들어가는 것 | 절대 들어가지 않는 것 |
|---|---|---|---|
| 학생용 | 세션 시작·조회, 턴 답변, 탭, 완료, 페어링, 프레임, 관찰 | 질문·앵커·턴·탭 보기·끼어들기·채널 상태 | **확인 신호, 탭 정답, AI 판정** |
| 교수용 | 목록, 리포트, 판정, 대면 확인, 녹음·프레임, 증거 구간 | 판정 근거, 신호, 타임라인, 증거 | — |
| 응시 녹화(§5-2) | 학생: 동의·조각 올리기·마무리 / 교수: 목록·재생·삭제 | 학생에게는 올린 결과(번호·바이트 수)만 | 학생에게 **녹화 영상·표시(마커)** |

- AI는 근거만 낸다. 점수 없음. 판정은 `understood | partial | not_explained` 제안이며 교수 판정(`professor_verdict`)이 따로 저장된다.
- 확인 신호는 관찰 사실이다. **서로 다른 신호 코드가 2개 이상**일 때만 `needs_check=true`, 표시는 "대면 확인 권장". "부정행위" 같은 표현은 어디에도 쓰지 않는다. `rerecorded`는 참고용이라 개수에 세지 않는다.

## 0-1. 접근 제어

토큰은 두 가지다. `GET /api/health`의 `auth`가 지금 서버의 상태를 알려 준다: `{ "professor_token_required": true, "session_token_required": false }`. `warnings`에는 운영자가 알아야 할 설정 문제가 온다(예: 교수 토큰 미설정).

### 교수 토큰 — 서버의 `SEOLMYEONG_PROFESSOR_TOKEN`

- 보내는 법: `Authorization: Bearer <교수 토큰>`. `Bearer`는 대소문자를 구분하지 않으며 토큰과 사이는 공백을 한 칸 이상 허용한다. 헤더 앞뒤 공백은 제거하며, 비ASCII 토큰은 UTF-8 바이트로 비교한다.
- 헤더를 실을 수 없는 요청(`<img>`·`<audio>`의 `src`)은 주소에 `?professor_token=<토큰>`을 붙여도 된다. **교수 토큰만 켠 서버에서는 그림·소리 주소(쪽 그림·녹음·프레임)가 토큰 없이 열리므로 붙일 필요가 없다** — 세션 토큰 강제를 켰을 때만 필요하다(아래 "미디어").
- 헤더가 없거나 형식이 틀리거나 토큰이 비었거나 다르면 **401 `PROFESSOR_UNAUTHORIZED`**(problem+json, `WWW-Authenticate: Bearer`, 메시지 `교수 인증이 필요해요.`).
- 확인용: `GET /api/auth/professor` → 맞으면 204(본문 없음), 아니면 401(토큰 입력 화면이 쓴다). 토큰을 설정하지 않은 서버는 늘 204.
- **토큰을 비워 두면(빈 값·공백 포함) 교수용 API가 이전처럼 열려 있다**(개발 편의). 켤 때 경고 로그가 남고 `/api/health`의 `warnings`에도 보인다. 밖에 공개하기 전에 반드시 넣는다.

교수 토큰 보호 경로:

- 세션: `GET /api/sessions`, `GET /api/sessions/{id}/report`, `POST /api/sessions/{id}/reevaluate`, `PUT /api/sessions/{id}/questions/{qid}/judgment`, `POST /api/sessions/{id}/check`, `GET /api/sessions/{id}/evidence`, `POST /api/sessions/{id}/questions/{qid}/regenerate`, `PATCH /api/sessions/{id}/questions/{qid}`.
- 응시 녹화(§5-2): `GET /api/sessions/{id}/recordings`, `GET /api/sessions/{id}/recordings/{source}/media`, `DELETE /api/sessions/{id}/recordings`.
- 과제: `POST /api/assignments`, `GET /api/assignments`, `GET /api/assignments/{id}`, `PUT /api/assignments/{id}`, `POST /api/assignments/rubric-draft`, `POST /api/assignments/goals`, `POST /api/assignments/{id}/preview`, `GET /api/assignments/{id}/review`, `POST /api/assignments/{id}/review/approve`, `GET /api/assignments/{id}/map`.
- 기타: `GET /api/auth/professor`, `PUT /api/profile`, `POST /api/demo/seed`.
- `GET /api/usage`는 따로다: 기본으로 꺼져 있고(404), 켜도 교수 토큰이 **설정돼 있고 맞아야** 열린다(§3).

### 세션 토큰 — 세션을 만든 요청의 응답에만 실리는 `session_token`

- `POST /api/sessions`, `POST /api/assignments/{id}/submissions`(동기 201·비동기 202·같은 멱등 키의 재전송 모두), `POST /api/assignments/{id}/preview`의 응답에 `"session_token": "wqviO_vOMs3E…"`가 온다. **조회(`GET /api/sessions/{id}`)에는 늘 `null`**이다 — 화면이 받아서 보관한다.
- 보내는 법: `X-Session-Token: <토큰>`. 헤더를 실을 수 없는 요청(쪽 그림 `<img>`, 질문 읽어 주기 `<audio>`)은 `?session_token=<토큰>`.
- `SEOLMYEONG_REQUIRE_SESSION_TOKEN=true`일 때만 강제한다(기본 `false` — 화면이 토큰을 보내기 시작한 뒤에 켠다). 강제 중에는 아래 "학생 세션 경로" 전부가 확인한다.
  - 토큰 없음 → **401 `SESSION_UNAUTHORIZED`**, 다른 응시의 토큰 → **403 `SESSION_FORBIDDEN`**.
  - 교수 토큰이 있으면 학생 세션도 볼 수 있다(리포트 화면이 `/submission`·`/pages`를 쓴다). 반대로 세션 토큰으로는 교수용 API(리포트 등)를 열 수 없다.
  - 교수 토큰 없이 세션 토큰만 강제하면 교수 화면이 제출물·쪽 그림을 열 수 없으므로 `warnings`에 알린다. 두 토큰은 함께 켠다.
- 토큰 비교는 시간 차로 값이 새지 않게 한다.

학생 세션 경로(강제 중에는 그 세션의 토큰 또는 교수 토큰):

- `GET /api/sessions/{id}`, `POST /api/sessions/{id}/generation/retry`, `GET /api/sessions/{id}/submission`, `GET /api/sessions/{id}/pages/{page}.png`, `POST /api/sessions/{id}/questions/{qid}/turns/{turn_id}/answer`, `POST /api/sessions/{id}/questions/{qid}/tap`, `POST /api/sessions/{id}/complete`, `GET /api/sessions/{id}/questions/{qid}/turns/{turn_id}/speech`, `GET /api/sessions/{id}/questions/{qid}/speech`.
- 원격 시험 채널: `POST /api/sessions/{id}/pairing`, `POST /api/sessions/{id}/frames`, `POST /api/sessions/{id}/screen-surface`, `POST /api/sessions/{id}/observations`.
- 응시 녹화(§5-2): `POST /api/sessions/{id}/recordings/consent`, `POST /api/sessions/{id}/recordings/{source}/chunks`, `POST /api/sessions/{id}/recordings/{source}/finish`.
- `POST /api/sessions/{id}/side-frames`(휴대폰)는 세션 토큰이 아니라 업로드 토큰(`Authorization: Bearer <upload_token>`)만 본다.

미디어(`<img>`·`<audio>`가 여는 주소 — 헤더를 실을 수 없다):

| 주소 | 교수 토큰만 켬 | 세션 토큰 강제도 켬 |
|---|---|---|
| 쪽 그림 `GET /api/sessions/{id}/pages/{page}.png`, 질문 읽어 주기 `…/speech` | 열림 | `?session_token=`(학생) 또는 `?professor_token=`(교수 화면) |
| 녹음 `GET /api/sessions/{id}/questions/{qid}/turns/{turn_id}/audio`, 증거 프레임 `GET /api/frames/{frame_id}` | 열림 | `?professor_token=`(또는 `Authorization` 헤더). 세션 토큰으로는 열리지 않는다 |
| 녹화 영상 `GET /api/sessions/{id}/recordings/{source}/media`(§5-2) | `?professor_token=`(또는 `Authorization` 헤더) — **열려 있지 않다** | 같다. 세션 토큰으로는 열리지 않는다 |

- 교수 토큰만 켠 서버에서 미디어가 열려 있는 이유: 주소는 추측할 수 없는 id로만 열리고, 그 id가 실리는 목록·리포트·증거 구간이 교수 전용이다. 주소가 밖으로 새는 경우까지 막으려면 세션 토큰 강제를 켠다.

공개 경로(토큰 없음):

- `GET /api/health`, `GET /api/samples`, `GET /api/profile`, `GET /api/speech/lines`, `GET /api/speech/lines/{name}`, `GET /api/assignments/{id}/public`.
- 세션을 만드는 요청: `POST /api/sessions`, `POST /api/assignments/{id}/submissions`. QR 토큰 교환 `POST /api/pair/{pair_token}`(주소의 토큰이 곧 인증).
- 학생 참여 화면(`/a/{id}`)은 `GET /api/assignments/{id}/public`을 쓴다. `GET /api/assignments/{id}`는 루브릭의 수준 문장·출제 틀·반 통계가 들어 있어 교수 전용이다.

## 1. 학생 흐름

```
POST /api/sessions ─▶ 질문 3개(과제 제출이면 루브릭 기준 수 1~4개, 각: 본 턴 + 탭 과제 + 끼어들기 2~4개)
  └ 검수 후 응시 과제(review_mode=review)면 status=awaiting_review → 교수 승인(§5-2) 뒤 in_progress
  └ 질문마다
      ├ 질문 표시 = 녹음 시작(읽기 시간 없음)
      ├ POST .../turns/{본 턴}/answer        (90초)  ─▶ next_turn = 꼬리질문 1 (항상)
      ├ POST .../turns/{꼬리 1}/answer       (60초)  ─▶ next_turn = 꼬리질문 2 (모호·불일치이거나 질문의 핵심이 아직 안 나왔을 때) | null
      ├ POST .../turns/{꼬리 2}/answer       (60초)  ─▶ next_turn = null, question_done = true
      ├ (선택) 같은 turn_id로 다시 보내면 재녹음 — 질문당 1번, 가장 최근 턴만, 두 녹음 모두 보관
      └ POST .../tap                         (20초)  질문당 1번
POST /api/sessions/{id}/complete ─▶ { report_ready: true }
```

PC + 측면 카메라 방식(`exam_mode=pc_side_camera`)은 여기에 더해:

```
PC:  POST /api/sessions/{id}/pairing ─▶ pair_url을 QR로 표시
폰:  POST /api/pair/{pair_token}     ─▶ upload_token
폰:  POST /api/sessions/{id}/side-frames   (2초마다, Authorization: Bearer upload_token)
PC:  POST /api/sessions/{id}/frames?channel=screen  (3초마다, 첫 프레임에 screen_surface)
PC:  POST /api/sessions/{id}/frames?channel=webcam  (2초마다)
PC:  POST /api/sessions/{id}/observations  (온디바이스 감지 결과, 생길 때마다)
PC:  GET  /api/sessions/{id}  ─▶ channels 상태로 연결 끊김 표시
```

## 2. 오류 형식 (problem+json)

모든 오류는 `Content-Type: application/problem+json`, 같은 모양이다. 분기는 `code`로 하고, 사용자에게는 `message`(한국어)를 보여 준다.

```json
{
  "type": "/problems/session-not-found",
  "title": "Session not found",
  "status": 404,
  "code": "SESSION_NOT_FOUND",
  "message": "확인 세션을 찾을 수 없어요.",
  "detail": "세션 nope을(를) 찾을 수 없습니다",
  "instance": "/api/sessions/nope"
}
```

`VALIDATION_ERROR`에는 `errors: [{loc, msg, type}]`가 추가된다.

| status | code | 언제 |
|---|---|---|
| 400 | DOMAIN_ERROR | 기타 규칙 위반 |
| 401 | PROFESSOR_UNAUTHORIZED | 교수 토큰이 설정됐는데 교수용 API에 토큰이 없거나 틀림(§0-1). 응답에 `WWW-Authenticate: Bearer` |
| 401 | UPLOAD_UNAUTHORIZED | 측면 카메라 업로드 토큰이 없거나 틀림 |
| 401 | SESSION_UNAUTHORIZED | 학생 API에 세션 토큰이 없음(강제 중일 때, §0-1) |
| 403 | SESSION_FORBIDDEN | 세션 토큰이 이 응시의 것이 아님 |
| 403 | TYPED_ANSWER_NOT_ALLOWED | live 모드에서 타이핑 답변(붙여넣기 방지). 세션의 `typed_answers_allowed`가 `false`면 타이핑 칸을 보이지 않는다 |
| 404 | SPEECH_NOT_AVAILABLE | 질문을 읽어 주는 소리가 없음(음성 합성 꺼짐·실패, 검수 대기, 아직 차례가 아닌 질문). 글로 진행한다 |
| 404 | SESSION_NOT_FOUND / QUESTION_NOT_FOUND / TURN_NOT_FOUND / SOURCE_NOT_FOUND / AUDIO_NOT_FOUND / FRAME_NOT_FOUND / ASSIGNMENT_NOT_FOUND / PAGE_NOT_FOUND / NOT_FOUND | 없음. `TURN_NOT_FOUND`는 재녹음으로 꼬리질문이 새로 만들어져 옛 id가 사라진 경우도 포함 → 세션을 다시 조회 |
| 409 | QUESTION_OUT_OF_ORDER | 앞 질문을 끝내지 않고 다음 질문 시작 |
| 409 | ANSWER_IN_PROGRESS | 같은 턴의 답을 처리하는 중에 다른 답변 요청이 옴(두 번 누름). 잠시 뒤 세션을 다시 조회 |
| 409 | TURN_NOT_ANSWERABLE | 지난 턴 재녹음, 다음 질문 시작 후 재녹음 |
| 409 | RERECORD_LIMIT_EXCEEDED | 질문당 재녹음 1번 초과 |
| 409 | TAP_ALREADY_RECORDED | 탭 과제 두 번째 |
| 409 | SESSION_NOT_READY | 끝나지 않은 질문이 있는데 완료 요청 |
| 409 | SESSION_COMPLETED | 완료된 세션에 답변 |
| 409 | AWAITING_REVIEW | 교수 검수 전(`status: "awaiting_review"`) 세션에 답변·탭 |
| 409 | QUESTION_LOCKED | 미리 보기(첫 답·탭 전) 또는 검수 대기가 아닌 세션에서 질문 다시 만들기·고치기. 바로 응시(자동 응시)·과제 없는 세션은 첫 답 전에도 잠김 |
| 409 | REPORT_NOT_READY | 완료 전 리포트·판정·증거 조회 |
| 409 | CONCURRENT_UPDATE / INVALID_TRANSITION | 동시 요청 충돌, 기타 상태 전이 위반 |
| 404 | RECORDING_NOT_FOUND | 저장된 녹화가 없음(올린 조각이 없거나 지워짐, §5-2) |
| 409 | RECORDING_NOT_ENABLED | 과제가 전체 녹화(`recording.mode: "full"`)가 아니거나, 그 대상(`camera`·`screen`)을 녹화하도록 정하지 않음 |
| 409 | RECORDING_CONSENT_REQUIRED | 학생이 녹화에 동의하기 전에 조각을 보냄 |
| 409 | RECORDING_OUT_OF_ORDER | 조각 번호를 건너뜀, 또는 이미 받은 번호에 다른 내용이 옴(새로 고침 뒤). 본문에 `expected_seq`(다음에 보낼 번호)가 추가된다 — 같은 조각을 그 번호로 다시 보낸다 |
| 409 | RECORDING_CLOSED | `finish`로(또는 서버가 스스로) 마무리한 녹화에 조각을 더 보냄. 응시 완료만으로는 닫히지 않는다 |
| 410 | PAIRING_TOKEN_INVALID | QR 토큰 만료(10분)·재사용 |
| 413 | RECORDING_TOO_LARGE | 조각 하나(8MB)·응시 하나(400MB)·서버 전체(20GB) 녹화 한도 초과. 더 보내지 않는다 |
| 415 | RECORDING_UNSUPPORTED_TYPE | 녹화 조각의 `Content-Type`이 `video/webm`·`video/mp4`가 아니거나 같은 녹화에 다른 형식을 섞음 |
| 416 | RANGE_NOT_SATISFIABLE | 녹화 영상의 없는 구간을 `Range`로 요청. 응답에 `Content-Range: bytes */<크기>` |
| 422 | VALIDATION_ERROR | 요청 형식 오류 |
| 422 | INVALID_ANSWER_INPUT | audio와 transcript 중 정확히 하나가 아님, 녹음 형식·크기 |
| 422 | ANSWER_TOO_LONG | `duration_sec` > 제한 + 3초 |
| 422 | EMPTY_ANSWER | 인식된 내용 없음(다시 녹음 유도, 시도 횟수 소모 안 함) |
| 422 | INVALID_TELEMETRY / INVALID_TAP_SELECTION / INVALID_OBSERVATION / INVALID_FRAME | 각 입력 형식 오류 |
| 422 | INVALID_SOURCE / EMPTY_SOURCE / UNSUPPORTED_SOURCE / INVALID_SESSION / ANCHOR_NOT_FOUND | 제출물·세션 입력 문제(`message`에 구체적 사유: 형식, 25MB 초과, 변환기 없음 등) |
| 422 | INVALID_ASSIGNMENT | 과제 입력 문제(제목 없음, 루브릭 기준 1~4개 아님, 빈 기준 제목, 글자 수 초과, 빈 안내문) |
| 502 | QUESTION_GENERATION_FAILED | 정한 수(3개 또는 기준 수)만큼 질문을 만들지 못함. 짚을 곳이 기준 수보다 적은 짧은 제출물은 여기에 걸리지 않는다(같은 곳을 다른 기준·다른 각도로 다시 묻는다). 내용이 아예 없는 파일(빈 쪽)은 422 `EMPTY_SOURCE`("제출물에서 글이나 풀이를 찾지 못했어요. 내용이 보이는 파일로 다시 올려 주세요.") |
| 503 | SOURCE_UNAVAILABLE | GitHub 접속 불가·요청 한도 |
| 503 | GENERATION_INTERRUPTED | 비동기 시작에서만: 질문을 만드는 중 서버가 다시 켜졌거나 제한 시간을 넘김(`generation_error.code`로 온다) → `generation/retry` |
| 503 | TRANSCRIPTION_FAILED | 음성 인식 실패(시도 횟수 소모 안 함) |
| 500 | INTERNAL_ERROR | 서버 오류 |

---

## 3. 메타

### `GET /api/health`

```json
{
  "status": "ok",
  "ai": {
    "question_generator": "fake",
    "follow_up": "fake",
    "evaluator": "fake",
    "transcriber": "fake",
    "style_detector": "rules",
    "speech": "off",
    "handover": "fake"
  },
  "typed_answers_allowed": { "live": true, "demo": true },
  "demo_answers": "scripted",
  "auth": { "professor_token_required": false, "session_token_required": false },
  "warnings": ["교수 토큰 미설정: 교수용 API(리포트·판정·과제 관리)가 누구에게나 열려 있어요. …"]
}
```
`ai.handover`는 넘겨줘(§8)의 업무 뽑기·질문 만들기·꼬리질문·인수인계서 정리: `live`면 실제 Claude를 부르고, 그래도 시간 초과·실패·근거 검사 실패인 작업은 그때만 대본 대역으로 넘어간다(§8-9). `fake`면 늘 대본 대역(키가 없거나 `AI_MODE=fake`). `ai.speech`는 질문 읽어 주기(음성 합성): `live`면 턴마다 `speech_url`이 오고, `off`면 모두 `null`이다(§4 "질문 읽어 주기"). `ai.*`는 실제로 붙은 어댑터(`live`/`fake`). `typed_answers_allowed`로 타이핑 입력칸 노출 여부를 정한다 — **실제 시험(`SEOLMYEONG_AI_MODE=live`)의 live 세션은 기본 `false`**이고 `SEOLMYEONG_TYPED_FALLBACK=true`로 명시할 때만 `true`다(음성 인식 키가 없다고 열리지 않는다). 개발 서버(`AI_MODE=fake`)와 대본으로 도는 체험 세션(`demo` 칸)은 `true`. **세션마다의 참값은 그 세션 응답의 `typed_answers_allowed`다** — 답을 실제로 다루는 demo 세션(`answers: "live"`, 아래)은 `live` 칸의 규칙을 따른다. 음성 인식 키 없이 live로 뜨면 `warnings`에 "음성 인식 미설정…"이 오고, 답은 브라우저 받아쓰기(`device_transcript`)로만 받는다. `ai.transcriber: "live"`면 서버가 녹음을 받아쓴다(OpenAI `gpt-transcribe` — 침묵·소음에서 지어내지 않는 모델. `gpt-4o-transcribe`는 지어내므로 쓰지 않는다).

`demo_answers`: 시연(demo) 과제에 사람이 새로 응시했을 때 그 답을 어떻게 다루나. `live`면 실제로 받아쓰고·그 말로 이어 묻고·평가한다(질문만 대본에서 온다 — §4 "질문의 출처와 답 처리 방식"). `scripted`면 서버에 실제 AI가 없어(`AI_MODE=fake`이거나 키가 없음) 대본으로 돈다. `ai.follow_up` 또는 `ai.transcriber`가 `live`면 `live`다.

### `GET /api/usage` — AI 사용량·추정 비용 (기본으로 꺼져 있음)

**AI 사용량(호출 수·추정 비용·남은 금액)은 밖에 보이지 않는다.** 이 경로는 기본으로 **404 `NOT_FOUND`**다. `SEOLMYEONG_USAGE_API_ENABLED=true`로 켰을 때만 있고, 그때도 교수 토큰(`Authorization: Bearer …`)이 있어야 200이다(없거나 틀리면 401 `PROFESSOR_UNAUTHORIZED` — 교수 토큰을 설정하지 않은 서버에서는 켜도 열리지 않는다). 다른 응답(health·프로필·과제·목록·리포트)에는 사용량·비용이 실리지 않는다. 장부 파일은 늘 쓰며, 평소에는 서버에서 `uv run python -m app.usage_report`로 용도별 합계를 본다. 켰을 때의 응답:
```json
{ "calls": 14, "failed_calls": 1, "estimated_spend_usd": 0.8123, "credit_start_usd": 200.0, "estimated_remaining_usd": 199.1877,
  "by_purpose": [ { "key": "질문 생성", "calls": 4, "input_tokens": 61000, "output_tokens": 18000,
                    "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "cost_usd": 0.604,
                    "failed_calls": 1 } ],
  "by_model": [ { "key": "claude-opus-5-5", "...": "…" } ],
  "first_at": "2026-11-26T03:01:00Z", "last_at": "2026-11-26T04:12:00Z",
  "note": "추정치입니다. …",
  "speech": { "calls": 42, "failed_calls": 0, "audio_seconds": 512.0, "estimated_spend_usd": 0.0497,
              "by_purpose": [ { "key": "음성 인식", "calls": 30, "audio_seconds": 410.0, "cost_usd": 0.0308, "...": "…" },
                              { "key": "음성 합성", "calls": 12, "audio_seconds": 102.0, "cost_usd": 0.0255, "...": "…" } ] } }
```
음성 합성은 `gpt-4o-mini-tts`(목소리 `marin`, 설정 `SEOLMYEONG_TTS_MODEL`·`SEOLMYEONG_TTS_VOICE`)를 쓴다. `speech`는 OpenAI 음성(받아쓰기 `음성 인식`·읽어 주기 `음성 합성`) 사용량이다. **위의 `calls`·`estimated_spend_usd`·`estimated_remaining_usd`·`by_purpose`·`by_model`은 Anthropic만 센다**(잔액 계산이 섞이지 않게). 음성 단가: `gpt-transcribe` 들어간 소리 1분당 $0.0045, `gpt-4o-mini-tts` 만든 소리 1분당 약 $0.015(토큰 과금의 어림값).
서버가 한 Anthropic 호출의 `usage`를 `backend/.usage/ledger.jsonl`(설정 `SEOLMYEONG_USAGE_LEDGER_PATH`, 비우면 메모리만)에 쌓아 단가표(Opus 5.5 $4/$20, Sonnet 5.5 $2/$10, Haiku 5.5 $0.10/$0.50 per 1M, 캐시 읽기 Opus $0.20, 캐시 쓰기 = 입력 × 1.25)로 계산한다. `by_purpose.key`는 용도(`질문 생성`·`질문 검증`·`꼬리질문`·`답변 평가`·`루브릭 초안`·`손글씨 읽기` …, 재시도 번호는 묶음). `failed_calls`는 `calls` 가운데 쓸 수 없었던 호출(한도 429·과부하 529·시간 초과·연결 끊김·거절·잘림) 수다 — 응답이 없던 실패는 토큰 0으로 적힌다. 장부 한 줄에는 `error`(예외 이름 또는 `refusal`·`max_tokens`)와 `duration_ms`도 남는다. Claude 호출은 한곳에서 동시 호출 수(`SEOLMYEONG_ANTHROPIC_MAX_CONCURRENCY`, 기본 8, 차선 둘: 생성·검증·평가 / 꼬리질문)를 제한하고, 한도·과부하·시간 초과는 최대 3번까지 다시 보낸다(꼬리질문은 재시도 없음). **추정치**: 계정 잔액은 일반 API 키로 읽을 수 없어 `SEOLMYEONG_CREDIT_START_USD`(기본 200)에서 뺀 값이다. 장부 이전 호출과 같은 키로 다른 곳에서 한 호출은 빠진다.

### `GET /api/samples`

```json
[
  { "id": "nursing-care", "title": "폐렴 환자 간호과정 보고서", "kind": "pages", "major": "간호학",
    "description": "성인간호학실습 — 폐렴 환자 사례 간호과정 보고서",
    "assignment": { "course": "성인간호학실습", "title": "…", "instructions": "…", "goals": ["…", "…", "…"],
                    "criteria": [ { "index": 0, "title": "…", "levels": { "…": "…" }, "blueprint": { "…": "…" } } ] } },
  { "id": "chem-lab", "kind": "pages", "major": "화학", "...": "..." },
  { "id": "biz-case", "kind": "pages", "major": "경영학", "...": "..." },
  { "id": "calc-handwriting", "kind": "pages", "major": "수학", "...": "..." },
  { "id": "word-count", "title": "단어 빈도 세기 (Python)", "kind": "code", "major": "컴퓨터공학",
    "description": "텍스트 파일의 단어를 딕셔너리로 세어 상위 N개를 출력하는 파이썬 과제", "assignment": null }
]
```
- `kind`: `pages`(쪽 그림) | `code`. 예전 글 과제 `sleep-report`는 목록에서 내렸다(하위 호환으로 `sample_id`로는 아직 열린다).
- `assignment`: 시연 과제에 딸린 과제 안내(과제 만들기 화면 미리 채우기용). 코드 샘플은 `null`. `criteria`는 수준 문장·출제 틀까지 갖춘 루브릭(§5-1 `Criterion` 모양).
- 쪽 과제는 폴더가 완성돼 있을 때만 목록에 나온다.

### `GET /api/profile` · `PUT /api/profile` — 교수 프로필

교수 첫 화면 머리띠에 보이는 값. 메모리에 하나만 둔다(교수 한 명).

```json
{ "school": "한빛대학교", "department": "교수학습개발센터", "professor_name": "김지원 교수", "semester": "2026학년도 2학기" }
```

- `GET`: 정하기 전에는 네 칸 모두 `""`(화면은 "학교 정보를 아직 넣지 않았어요"처럼 안내한다). 시연 데이터를 불러오면 시연 프로필이 채워진다.
- `PUT`: 같은 모양으로 보낸다. 칸마다 60자까지(넘으면 422 `VALIDATION_ERROR`), 앞뒤 공백은 걷는다. 응답은 저장된 값.

### `POST /api/demo/seed?reset=false` → 201(새로 만듦) | 200(이미 있어 그대로 둠)

시연 과제 5개와 반 학생들을 만든다(모두 `mode: "demo"`·`answers: "scripted"`, 실제 유스케이스를 거쳐 약 5초). 서버에 실제 AI가 붙어 있어도 시드가 만드는 반 학생은 대본으로 재생한다(AI를 부르지 않는다 — 판정·신호 분포가 늘 같다). 이 과제에 **그 뒤 사람이 응시하면** 질문은 대본 그대로 바로 나오고 답은 실제로 다룬다(§4 "질문의 출처와 답 처리 방식").
**이미 시연 데이터가 있으면 아무것도 바꾸지 않고 그대로 돌려준다**(200, `created: false`, 과제·세션 id가 같다) — 수업 중에 버튼을 또 눌러도 나눠 준 QR 링크와 진행 중인 응시가 끊기지 않는다. 지우고 새로 만들려면 `?reset=true`(201, `created: true`, id가 새로 생긴다).

| 과제 | 학생 | 메모 |
|---|---|---|
| 코드(`word-count`) | 4명: `김민준`, `이서연`(낭독), `정하준`, `윤지아`(응시 중) | `pc_side_camera`, 김민준·이서연은 3채널 증거 프레임 |
| 간호(`nursing-care`) | 29명(사본 6개를 돌려 씀): 22명 완료·2명 응시 중·**5명 검수 대기**(그중 `오지후`·`차서진`은 출제 틀에서 벗어난 질문 → `flags`) | **`review_mode: "review"`**, 기준 3개(수준 문장·출제 틀 완비). 앞의 24명은 교수가 승인한 뒤 응시한 것으로 만든다. goal 0은 대부분 이해함, goal 1은 절반 넘게 부분·설명 못함, goal 2는 섞임. 낭독 시연 3명(`최도윤`, `오세린`, `문지환`) → 대면 확인 권장. 교수 판정 3건, 대면 확인 일정 1건 |
| 화학(`chem-lab`) | 8명(1명 응시 중, 낭독 1명 `차윤서`) | |
| 경영(`biz-case`) | 6명(1명 응시 중) | 16:9 슬라이드 |
| 수학 손풀이(`calc-handwriting`) | 6명(낭독 1명 `길태오`) | 사진 제출 |

학생 이름에는 꼬리표가 없다. 낭독 대본(`scenario: "relayed"`)으로 도는 학생은 이름이 아니라 시드가 직접 정하고, 교수 화면에는 신호(`signals`·`integrity.reasons`)로만 드러난다(원칙 2 — 이름이 결론을 먼저 말하지 않게).
예전 시드가 이름 끝에 붙여 저장한 ` (시연-낭독)`은 서버를 켤 때 한 번 떼어 낸다(다시 채우지 않는다 — id·신호·판정은 그대로). 시드 과제에서 시드가 만든 낭독 응시(시드 정의의 이름 + 꼬리표, `relayed`·`scripted`, 과제보다 앞선 제출 시각)만 고치고, 사람이 그 이름을 직접 적어 낸 응시는 그대로 둔다.

모든 과제의 기준에 수준 문장·출제 틀이 채워져 있고(간호 외에는 `review_mode: "auto"`), 시연 대본 질문은 그 틀(lens·focus)과 맞는다. 미리 보기 세션은 만들지 않는다. 네트워크를 쓰지 않는다(체험 모드 대본).
시연 과제 폴더가 아직 없으면 그 과제는 건너뛴다.
**`?reset=true`는 바꿔 끼운다**: 앞서 시드가 만든 과제와 그 과제의 시연(`demo`) 세션을 지우고 새로 만든다(id는 새로 생긴다). 교수가 직접 만든 과제·세션과 실제(`live`) 세션은 어느 쪽이든 그대로 둔다. 저장소는 기본이 디스크(`SEOLMYEONG_STORE=file`, `backend/.data/`)라 서버를 다시 켜도(`--reload` 포함) 과제·응시·답·녹음·쪽 그림·프로필이 남는다. `memory`로 두면 켤 때마다 비어 있다.
교수 프로필(`GET /api/profile`)이 비어 있으면 가상의 시연 프로필로 채운다: `한빛대학교` · `교수학습개발센터` · `김지원 교수` · `2026학년도 2학기`(실존하지 않는 학교·인물). 손으로 고친 프로필은 덮어쓰지 않는다.
응답: `{ "assignments": [Assignment × n], "sessions": [SessionListItem …], "created": true }`(과제 순서, 그 안에서 학생 순서). `created: false`로 그대로 돌려줄 때는 시연 과제에 그 뒤로 들어온 응시(미리 보기 제외)도 `sessions`에 함께 온다.

---

## 4. 학생용

### `POST /api/sessions` → 201 세션 시작

**JSON** (GitHub 또는 샘플):
```json
{
  "student_name": "홍길동",
  "source": { "kind": "sample", "sample_id": "word-count" },
  "mode": "demo",
  "exam_mode": "pc_side_camera",
  "scenario": null
}
```
- `source`: `{ "kind": "github", "url": "https://github.com/owner/repo" }`(공개 저장소, `/tree/<ref>/<하위경로>` 가능) 또는 `{ "kind": "sample", "sample_id": "..." }`
- `mode`: `live`(설정된 AI 사용, 기본) | `demo`(체험: 항상 오프라인 — 대본·규칙 기반, 타이핑 허용). 이 엔드포인트에서 `demo`를 고르는 것은 "네트워크 없이"를 고르는 것이라 답도 대본으로 다룬다(`answers: "scripted"`). 시연 **과제**에 응시하는 경우는 다르다(아래 "질문의 출처와 답 처리 방식").
- `exam_mode`: `voice_only`(기본) | `pc_side_camera` | `classroom` — 필수 채널이 달라진다
- `scenario`: demo 전용 `honest` | `relayed`. 비우면 이름에 `(시연-낭독)`이 있을 때 `relayed`

**multipart** (파일): `student_name`, `file`, 선택 `mode`, `exam_mode`, `scenario`. 파일은 25MB 이하.
- PDF는 그대로, 한글(hwp·hwpx)·워드(docx)·발표(pptx)는 서버의 LibreOffice로 PDF로 바꾸고(최대 60초), 사진(jpg·png·webp)은 한 쪽짜리로 만든다.
- 결과는 항상 쪽 그림(`material: "pages"`)이다. 쪽마다 긴 변 1600px 그림을 그리고, 글 문단·표·그림 상자를 뽑아 `"1쪽 표 1"`, `"2쪽 셋째 문단"`, `"1쪽 그림 1"`, 가로 쪽은 `"3번 슬라이드 …"`로 이름표를 붙인다.
- 글자가 거의 없는 쪽(손풀이 사진·스캔)은 `demo`에서 가로 띠 3~6개(`handwriting`, `"풀이 2번째 줄"`), `live`에서는 비전 모델이 줄 상자를 정한다.
- 변환할 수 없으면 422 `INVALID_SOURCE`(예: "한글(hwpx) 파일을 바꿀 변환기(LibreOffice)가 서버에 설치되어 있지 않아요. PDF로 저장해 올려 주세요.").
- `submission.source_kind`: PDF는 `pdf`, 그 밖의 파일은 `file`.

과제에 낸 제출은 §5-1 `POST /api/assignments/{id}/submissions`를 쓴다(이 엔드포인트는 과제 없이 바로 응시할 때).

**응답**: `Session`(아래 `GET /api/sessions/{id}`와 같음).

#### 오래 걸리는 시작을 안전하게: 멱등 키와 비동기 시작(선택, 두 시작 엔드포인트 공통)

질문 생성은 live에서 수십 초가 걸린다. 아래 둘은 **보내지 않으면 예전과 똑같이 동작**한다(추가 기능).
`POST /api/sessions`와 `POST /api/assignments/{id}/submissions`에 똑같이 쓴다.

**① 멱등 키 — 헤더 `Idempotency-Key: <클라이언트가 만든 값, 200자 이내>`**
- 같은 키로 다시 보낸 요청은 **새 세션을 만들지 않고 처음 것을 그대로** 돌려준다(첫 요청이 아직 도는 중이면 그 결과를 함께 기다린다). 질문도 한 번만 만든다.
- 키는 "제출 시도 한 번"마다 새로 만든다(예: `crypto.randomUUID()`를 제출 버튼을 누를 때 만들어, 응답을 받을 때까지 재시도에 같은 값을 쓴다). 과제가 다르면 같은 키도 다른 요청이다.
- 첫 요청이 오류(4xx·5xx)로 끝났으면 키는 풀린다 — 같은 키로 다시 보내면 새로 시도한다.

**② 비동기 시작 — 쿼리 `?async=1`**
```
POST /api/assignments/{id}/submissions?async=1   ─▶ 202  { "id": "aB3dE9xy", "status": "generating", "questions": [], … }
GET  /api/sessions/aB3dE9xy   (2초마다)           ─▶ 200  status: "generating"
                                                 ─▶ 200  status: "in_progress" | "awaiting_review"  ← 여기부터 평소의 Session
                                실패하면          ─▶ 200  status: "generation_failed", generation_error: {…}
POST /api/sessions/aB3dE9xy/generation/retry     ─▶ 202  status: "generating"   (파일을 다시 올리지 않는다)
```
- 접수 응답(202)과 그 뒤의 `GET /api/sessions/{id}`는 `Session`과 **같은 모양**이다. `generating`·`generation_failed` 동안에는 `questions: []`, `current_question_id`·`current_turn_id`는 `null`, `progress`는 `{ "done": 0, "total": 질문 수 }`, `submission`은 `{ "title": 파일 이름, "source_label": 파일 이름, "source_kind", "material" }`(읽기 전의 잠정값)이다.
- 생성이 끝나면 **같은 id**의 세션이 되고 `status`는 `in_progress`(검수 후 응시 과제면 `awaiting_review`)다.
- `generation_failed`면 `generation_error`가 채워진다:
  ```json
  { "status": "generation_failed",
    "generation_error": { "status": 422, "code": "EMPTY_SOURCE",
                          "message": "제출물에서 글이나 풀이를 찾지 못했어요. 내용이 보이는 파일로 다시 올려 주세요." } }
  ```
  `generation_error.status`·`code`·`message`는 동기 시작이었다면 받았을 오류(§2)와 같다. `status`가 4xx면 파일 문제이니 다시 올리게 하고, 5xx(`QUESTION_GENERATION_FAILED`·`SOURCE_UNAVAILABLE`·`GENERATION_INTERRUPTED`·`INTERNAL_ERROR`)면 `POST /api/sessions/{id}/generation/retry`로 다시 돌린다.
- `POST /api/sessions/{id}/generation/retry`: `generation_failed` → 202 + `generating`. 이미 돌고 있으면 그대로 202, 이미 세션이 됐으면 200 + 그 세션, 없는 id는 404 `SESSION_NOT_FOUND`.
- `GENERATION_INTERRUPTED`(503): 질문을 만드는 중에 서버가 다시 켜졌거나 제한 시간(`SEOLMYEONG_GENERATION_TIMEOUT_SEC`, 기본 240초)을 넘겼다. 접수 기록과 제출물은 디스크(`.data/starts/`)에 남아 있어 다시 시도할 수 있다 — `generating`인 채로 영원히 멈추지 않는다.
- 접수 중(`generating`·`generation_failed`)인 id는 **아직 세션이 아니다**: `/submission`·`/pages`·답변·탭은 404 `SESSION_NOT_FOUND`, 교수 목록(`GET /api/sessions`)·지도·통계에도 나오지 않는다.
- 멱등 키와 함께 쓰면 같은 키의 재전송은 같은 접수(202)를, 끝난 뒤에는 그 세션(201)을 돌려준다.
- 미리 보기(`/preview`)는 동기 시작만 한다.

#### 질문의 출처와 답 처리 방식 — `mode`와 `answers`는 다른 축이다

| 칸 | 값 | 뜻 |
|---|---|---|
| `mode` | `live` | AI가 제출물을 읽고 질문을 만든다(수십 초) |
| | `demo` | 시연 대본의 **검수된 질문**(시연 과제) 또는 규칙 기반 — 생성 호출 없이 바로 나온다 |
| `answers` | `live` | 녹음을 **실제로 받아쓰고**, 그 말로 꼬리질문을 만들고, 평가한다. 어느 어댑터인지는 `/api/health`의 `ai`(키가 빠진 쪽은 실제 시험과 똑같이 대체: 받아쓰기 → 브라우저 받아쓰기, 꼬리질문·평가 → 규칙 기반). 근거 검사·답 미리 말하기 검사·실패 시 규칙 기반 대체도 실제 시험과 같다 |
| | `scripted` | 시연 대본: 녹음을 받아쓰지 않고 **준비된 답**·이어 묻기·판정을 쓴다. 타이핑도 된다 |

`answers`는 세션이 만들어질 때 정해져 바뀌지 않는다.

| 어떻게 연 세션인가 | `mode` | `answers` |
|---|---|---|
| 실제 과제·`mode: live` 세션 | `live` | `live` |
| **demo 과제(시연 과제)에 사람이 응시** — `POST /api/assignments/{id}/submissions`·`/preview`, `scenario`가 없거나 `honest`("직접 설명") | `demo` | 서버에 실제 AI가 있으면 **`live`**, 없으면 `scripted` |
| 같은 과제에 `scenario: "relayed"`("화면 보고 읽기") 또는 이름에 `(시연-낭독)` | `demo` | `scripted`(일부러 고른 흉내) |
| 시드(`POST /api/demo/seed`)가 만든 반 학생 | `demo` | `scripted` |
| 과제 없이 `POST /api/sessions`에 `mode: "demo"`("네트워크 없이"를 고름) | `demo` | `scripted` |

- `answers: "live"`인 demo 세션은 `scenario`가 `null`이고(흉내 낼 학생이 없다), `typed_answers_allowed`는 실제 시험의 값이다(기본 `false`, `SEOLMYEONG_TYPED_FALLBACK=true`일 때만 `true`). 질문 읽어 주기(`speech_url`)는 `answers`와 상관없이 `ai.speech: "live"`면 나온다.
- 화면은 `mode`로 "질문이 바로 나오는가"를, `answers`로 "내가 한 말이 그대로 받아쓰이는가"를 안다. `answers: "scripted"`인 응시에서는 전사본이 학생이 한 말이 아니라 대본의 답이라는 점을 알려 준다.
- **비용**: 시연 과제에 사람이 한 번 응시하면(질문 3개) 꼬리질문 3~6회 + 답변 평가 3회 + 받아쓰기 6~9턴 + 질문 읽어 주기(본 질문은 한 번 만든 뒤 보관, 꼬리질문은 매번)가 든다 — 기본 모델 구성(꼬리질문 Haiku·평가 Sonnet)으로 한 번에 약 $0.1~0.15, 모든 호출을 Opus로 둔 서버에서는 실측 약 $0.27(꼬리질문 6회 $0.11 + 평가 3회 $0.15 + 받아쓰기·읽어 주기 $0.02). 질문 생성(실제 과제에서 가장 큰 몫)은 들지 않는다. 대본으로 도는 세션(`scripted`)과 시드는 0이다.

### `GET /api/sessions/{id}` — 학생 화면 상태(새로고침 복구)

```json
{
  "id": "yRgT9Yuf",
  "assignment_id": null,
  "student_name": "홍길동",
  "session_token": null,
  "status": "in_progress",
  "preview": false,
  "mode": "demo",
  "answers": "scripted",
  "exam_mode": "pc_side_camera",
  "scenario": "honest",
  "created_at": "2026-11-24T06:21:59.675527Z",
  "submission": { "title": "단어 빈도 세기 (Python 과제 3)", "source_kind": "sample",
                  "source_label": "단어 빈도 세기 (Python 과제 3)", "material": "code" },
  "rules": { "main_time_limit_sec": 90, "follow_up_time_limit_sec": 60,
             "max_rerecords_per_question": 1, "min_follow_ups": 1, "max_follow_ups": 2,
             "tap_time_limit_sec": 20 },
  "channels": {
    "screen":      { "status": "missing", "required": true, "last_seen_at": null },
    "webcam":      { "status": "missing", "required": true, "last_seen_at": null },
    "side_camera": { "status": "missing", "required": true, "last_seen_at": null },
    "screen_surface": null,
    "last_seen_at": null
  },
  "typed_answers_allowed": true,
  "progress": { "done": 0, "total": 3 },
  "current_question_id": "jUR4Rgwx",
  "current_turn_id": "jUR4Rgwx-t1",
  "can_complete": false,
  "questions": [
    {
      "id": "jUR4Rgwx",
      "order": 1,
      "prompt": "19번째 줄의 lower()를 지우면 결과가 어떻게 달라질까요?",
      "topic": "소문자로 바꾸는 이유",
      "intent": null,
      "anchor": {
        "kind": "code", "path": "word_count.py",
        "line_start": 19, "line_end": 19, "highlight_line": 19, "label": "19행",
        "snippet_lines": [
          { "number": 17, "text": "def normalize(word):" },
          { "number": 18, "text": "    word = word.strip(string.punctuation)" },
          { "number": 19, "text": "    return word.lower()" }
        ]
      },
      "status": "pending",
      "turns": [
        { "id": "jUR4Rgwx-t1", "kind": "main",
          "prompt": "19번째 줄의 lower()를 지우면 결과가 어떻게 달라질까요?",
          "time_limit_sec": 90, "status": "pending", "attempts_used": 0, "transcript": null,
          "speech_url": "/api/sessions/yRgT9Yuf/questions/jUR4Rgwx/turns/jUR4Rgwx-t1/speech?v=3f9a1c07be",
          "speech_duration_ms": 6264 }
      ],
      "speech_url": "/api/sessions/yRgT9Yuf/questions/jUR4Rgwx/turns/jUR4Rgwx-t1/speech?v=3f9a1c07be",
      "speech_duration_ms": 6264,
      "current_turn_id": "jUR4Rgwx-t1",
      "rerecords_left": 1,
      "rerecordable_turn_id": null,
      "tap_task": {
        "prompt": "단어 앞뒤의 문장 부호를 떼어 내는 줄을 눌러 보세요",
        "time_limit_sec": 20,
        "choice_kind": "line",
        "choices": [
          { "id": "17", "label": "17행", "text": "def normalize(word):" },
          { "id": "18", "label": "18행", "text": "    word = word.strip(string.punctuation)" }
        ],
        "done": false
      },
      "goal_index": 0,
      "goal": "단어를 정규화(대소문자·문장 부호)한 이유를 설명할 수 있다",
      "lens": "바꿔 보기",
      "review": { "flags": [], "approved": true },
      "edits": [],
      "interjections": [
        { "id": "jUR4Rgwx-i1", "trigger_terms": ["소문자", "lower", "lowercase"],
          "prompt": "방금 말한 '소문자'가 19행에서 실제로 어떻게 쓰이는지 이어서 말해 주세요." },
        { "id": "jUR4Rgwx-i2", "trigger_terms": ["word"],
          "prompt": "잠깐요, 'word'를 쓰지 않으면 19행의 동작이 어떻게 달라지는지도 말해 주세요." }
      ]
    }
  ]
}
```

필드 메모
- **학생에게 나가는 이름표에는 위치 번호가 없다**(원칙 6): 학생이 응시하는 세션(`preview: false`, 완료 전)의 `questions[].anchor.label`, `tap_task.choices[].label`, `/submission`의 `sheets[].blocks[].label`은 쪽·문단·슬라이드·줄 번호를 뺀 **그것의 이름**이다 — `"표 3 · 간호진단 우선순위"`, `"대상자 소개"`, `"5 Forces 표"`, `"풀이 줄"`, 이름이 없는 문단은 `"문단"`. 학생이 직접 붙인 표·그림 번호(캡션의 "표 3")는 남고, 서버가 센 번호는 빠진다. 코드의 줄 번호(`"19행"`)는 화면에 보이므로 그대로다. 교수용 응답(리포트 `items[].anchor.label`, 목록 `anchor_label`, 검수 묶음, 지도, 미리 보기 세션, 완료된 세션의 `/submission`)은 `"2쪽 표 3 · 간호진단 우선순위"`처럼 쪽 정보를 그대로 가진다. 화면은 이름표를 그대로 보여 주면 된다(쪽·문단 번호를 덧붙이지 않는다).
- `submission.source_label`: 사람이 읽는 출처 — 올린 파일 이름, GitHub 주소, 시연 과제는 **제목**(예전에는 내부 id `"nursing-care"`가 나갔다).
- 질문 `intent`(이 질문으로 확인하려는 것 = 기대하는 답의 방향): **학생이 응시하는 세션에서는 항상 `null`**이다(네트워크 탭으로 답의 방향을 볼 수 없게). 교수의 미리 보기 세션(`preview: true`)과 그 세션의 `regenerate`·`PATCH` 응답에서만 문자열로 온다. 교수용 리포트(§5 `items[].intent`)에는 그대로 있다. 예전에는 학생 세션에도 문자열이 왔다 — 학생 화면은 이 값을 쓰지 않는다.
- `anchor`는 `kind`로 구분: 코드 `{kind:"code", path, line_start, line_end, highlight_line, label, snippet_lines}`, 글 `{kind:"document", page, paragraph, label:"2쪽 3문단", excerpt}`, 쪽 그림 `{kind:"region", page, block, region_kind:"text"|"table"|"figure"|"handwriting", box:[x0,y0,x1,y1], label:"1쪽 표 1", excerpt}`. `box`는 쪽 크기에 대한 0~1 비율(왼쪽 위 원점), `page`·`block`은 1부터.
- `goal_index`·`goal`·`lens`: 과제에 낸 세션이면 질문이 겨냥한 "확인하고 싶은 것"(0부터)과 그 문장, 묻는 각도(`근거`·`과정`·`바꿔 보기`·`연결`·`대안`). 과제 없는 세션은 `goal_index`·`goal`이 `null`. 코드 `snippet_lines`는 `line_start`~`line_end` 앞뒤 **8줄씩**(파일 경계에서 잘림)이며, 강조할 줄은 `highlight_line`이다(위 예시는 줄임).
- 세션 `status`: (`generating` → 실패하면 `generation_failed` — 비동기 시작 `?async=1`을 쓴 경우만, 위 "멱등 키와 비동기 시작") → `awaiting_review`(검수 후 응시 과제에서 교수 승인 전) → `in_progress` → `completed`. `generation_error`는 `generation_failed`일 때만 채워지고 나머지는 `null`. **`awaiting_review`일 때는 `questions: []`, `current_question_id`·`current_turn_id`는 `null`, `progress.total`만 질문 수**(학생에게 질문을 미리 보여 주지 않는다). 답변·탭은 409 `AWAITING_REVIEW` — 학생 화면은 몇 초마다 다시 조회한다.
- `preview`: 교수의 미리 보기 세션이면 `true`(§5-1, 학생 이름 `"미리 보기"`).
- 질문 `review`: `approved`는 응시가 열렸는지 나타낸다(검수 대기면 `false`). `flags`에는 교수의 출제 틀 등 검수 정보가 담기므로 학생 화면용 `Session`(`preview: false`)에서는 항상 `[]`이다. 미리 보기(`preview: true`)와 교수용 질문 응답(질문 손보기 응답·검수 묶음·리포트의 `review_flags`)에는 검수할 점이 표시된다(빈 배열이면 문제 없음) — 예: `{ "flags": ["틀에서 벗어남: '용량 계산'을(를) 물음"], "approved": false }`. 출제 틀 위반(Claude 자기 점검 + 규칙 검사: focus 종류 다름·avoid 낱말·고정 질문과 다름)과 품질·근거 표시이고, 고정 문자열 네 개를 더 쓴다: **`"근거 확인 필요"`**(질문·탭 과제의 근거가 짚은 곳에서 확인되지 않음 — 결정적 검사 또는 검증 단계), **`"지엽적일 수 있음"`**(이름·서식·한 줄 문법 같은 유형이거나 자기 평가가 약함), **`"기준과 맞지 않을 수 있음"`**(검증 단계가 루브릭 기준·`ask`·`avoid`와 맞지 않는다고 보았거나, 그 기준용 질문을 만들지 못해 다른 기준용 질문을 끌어다 씀), **`"답을 미리 말할 수 있음"`**(질문 문장이 학생이 스스로 말해야 할 것 — 그 자리가 하는 일·관찰·방향·원인·결론 — 을 먼저 말함. 아래 "질문이 답을 미리 말하지 않게"). 검증 단계는 기준 제목·`ask`·`avoid`를 함께 보고 판단하므로, 교수가 `ask`로 시킨 질문을 지엽적이라고 표시하지 않는다(고정 질문은 지엽·기준 여부를 따지지 않는다).
- **바로 응시(`review_mode: "auto"`·과제 없는 세션)에는 `"근거 확인 필요"`가 붙은 질문이 나가지 않는다**: 검증을 통과한 다른 후보로 바꾸고, 없으면 같은 곳·같은 각도의 인용 없는 문장("표시한 표에 정리한 자료 가운데 …")으로 바꾼다(탭 과제는 그 자리를 다시 찾기, `evidence`는 짚은 곳의 글에서 그대로). 교수가 먼저 보는 경우(검수 후 응시 `review`, 미리 보기)는 표시를 단 채 그대로 보여 준다. 고정 질문(`fixed_question`)은 문장을 바꾸지 않는다(교수의 문장 자체가 걸리면 표시가 남는다).
- 질문 `edits: { kind: "prompt" | "regenerate", original_prompt: string, edited_at: string }[]`는 교수의 질문 수정 기록이다. 수정 전 문장은 교수용 정보이므로 학생 화면용 `Session`(`preview: false`)에서는 항상 `[]`이다. 미리 보기(`preview: true`)와 교수용 질문 응답에서는 `original_prompt`에 수정 직전 문장, `edited_at`에 ISO 8601 서버 시각을 담고 오래된 순서대로 반환한다. 기록이 없으면 `[]`이다.
- **질문이 답을 미리 말하지 않게**(실제 생성 경로): ① 결정적 검사 — 이 질문의 핵심 개념(기대 개념의 첫째)에 달린 단서 낱말(네 글자 이상)이 질문 문장에 있는데 짚은 곳에도 제출물에도 그대로 없으면, 또 질문이 그 자리가 무엇을 가르는지 먼저 말하면(`"…영어인지 한글인지 가려 답을 정하는 방식"` — 가르는 두 가지가 짚은 곳에 그대로 적혀 있지 않을 때) 그 후보는 깨끗하지 않은 후보가 된다: 같은 자리의 다른 후보가 먼저 뽑히고, 뽑힐 수밖에 없으면 이유를 알려 한 번 다시 만든다. ② 검증 단계(질문 검증과 같은 호출, 호출 수는 늘지 않는다)가 기대하는 답을 함께 보고 `gives_away`를 판정한다 — 걸리면 검증을 통과한 같은 자리의 다른 후보로 바꾼다. 둘 다 거치고도 남으면 `"답을 미리 말할 수 있음"`을 붙여 교수에게 보인다(질문을 버리지는 않는다). 교수가 정한 말(기준 제목·`ask`·고정 질문·과제 안내문)에 있는 낱말은 문제 삼지 않고, 고정 질문은 판정하지 않는다. 대본·규칙 기반 질문에는 붙지 않는다.
- **코드의 줄 번호는 문장의 첫 줄**: 여러 줄에 걸친 호출·대입(`x = f(` … `)`)의 가운데 줄을 가리킨 문장(질문·탭 과제·예비 꼬리질문·끼어들기·꼬리질문·평가 요약)은 그 문장이 시작하는 줄로 고쳐 적는다(`"28행에서 뽑은 cash_d"` → `"27행에서 뽑은 cash_d"`). 줄 번호에 이름을 붙여 말하면 그 이름은 그 줄이 속한 문장 안에 있어야 한다 — 없으면 근거 검사에 걸린다(질문 후보는 버리고, 꼬리질문은 다시 만들고, 평가 요약은 보수적으로 고쳐 쓴다). 탭 과제의 정답 자리 글도 그 문장 전체다. 문장의 범위는 파이썬 파일을 통째로 구문 분석할 수 있을 때만 쓴다(그 밖의 언어·조각난 파일은 줄 번호를 그대로 두고, 이름은 앞뒤 두 줄까지 본다).
- 질문 `evidence: string[]`: 질문이 기대는 **제출물 속 원문 인용**(짚은 상자·줄 범위·문단에 글자 그대로 있음이 서버에서 확인된 것만, 0~3개). 비어 있으면 교수용 검수 표시에 `"근거 확인 필요"`가 있다. 손풀이 상자의 원문은 비전 읽기 결과다. 설계: `design/질문_품질_근거_설계.md`.
- 코드 앵커는 함수·블록 범위를 짚을 수 있다(`line_start`~`line_end` 최대 60줄, `snippet`은 최대 80줄 창).
- 과제 세션의 질문 수는 루브릭 기준 수(기준마다 하나, `goal_index` = 기준 번호, 순서도 기준 순서). 제출물이 짧아 짚을 곳(상자·문단)이 기준 수보다 적으면 **두 질문이 같은 `anchor`를 가리킬 수 있다**(기준과 `lens`는 서로 다르다). `goal`은 질문이 만들어질 때의 기준 제목(과제를 나중에 고쳐도 그대로).
- 질문 `status`: `pending → in_progress → done`. `current_turn_id`가 지금 답할 턴, `rerecordable_turn_id`가 지금 재녹음할 수 있는 턴(없으면 null).
- `tap_task.choice_kind`: `line`(id = 줄 번호 문자열) | `paragraph`(id = `"쪽-문단"`) | `region`(id = `"쪽-블록"`). **정답은 내려가지 않는다.** PC에서는 "줄 클릭"으로 쓴다(같은 API).
- **탭 과제는 그 질문이 묻는 것을 짚게 한다.** 정답은 질문이 짚은 곳 안에서 질문의 핵심이 걸린 줄(코드), 또는 질문 상자 자체이거나 질문이 기대는 자료가 적힌 같은 쪽의 상자(글·표·그림·손풀이)다 — 같은 곳에 있어도 질문이 묻지 않는 것(준비 동작, 반복의 시작, 머리글)을 짚게 하지 않는다. 결정적 검사: 코드의 정답 줄은 `anchor.line_start`~`line_end` 안에 있어야 하고, 과제 문장이 정답 줄의 글자를 그대로 읽어 주면 안 되며, 쪽 제출물의 정답 상자는 질문 상자와 같은 쪽이어야 한다. 검증 단계(질문 검증과 같은 호출)도 탭 과제가 질문과 이어지는지 본다. 걸리면 질문은 그대로 두고 탭 과제만 바꾼다: 코드는 `"방금 질문에서 강조해 보여 준 줄을 다시 찾아 눌러 보세요"`(정답 = `highlight_line`), 그 밖은 `"방금 질문이 가리킨 곳을 다시 찾아 눌러 보세요"`(정답 = 질문 상자·문단). 코드의 `choices`는 정답 줄의 앞뒤 줄들(빈 줄 제외, 최대 12줄)이다. 글·쪽 제출물의 과제 문장에는 여전히 위치 번호가 없다.
- 보기 `choices[]`: `{ id, label, text, page, box }`. `page`·`box`는 `region`일 때만 채우고 나머지는 `null`. region 보기는 질문 상자와 다른 쪽의 상자를 포함할 수 있다(보기마다 `page`를 본다).
- `interjections`: 학생이 `trigger_terms` 중 하나를 말하면(브라우저 음성 인식 키워드 감지) 서버 왕복 없이 `prompt`를 띄우고, 띄운 시각을 다음 답변의 `interjections_shown`으로 보고한다.
- `channels.*.status`: 최근 10초 안에 프레임(또는 페어링)이 들어왔으면 `connected`. 화면은 `screen_surface`가 `monitor`일 때만 인정. `required`는 시험 방식에 따른 필수 여부.
- `recording`: 이 응시의 녹화 방식(과제 설정 그대로, §5-1 `recording`). 과제 없는 세션은 늘 `{ "mode": "evidence", "sources": [], "retention_days": 30 }`. `recording_consent_at`: 학생이 녹화에 동의한 시각(ISO), 아직이면 `null`. `mode: "full"`이면 화면은 안내를 보여 주고 동의를 받은 뒤에 녹화를 시작한다(§5-2). 비동기 시작의 `generating` 응답에도 실린다.

### `GET /api/sessions/{id}/submission` — 제출물 본문 전체

학생·교수 화면이 "학생이 낸 종이" 위에 질문이 짚은 곳을 표시할 때 쓴다. 응시 중에 바뀌지 않는다.

```json
{
  "title": "대학생의 수면 시간과 학업 성취도의 관계",
  "material": "document",
  "pages": [
    { "page": 1, "paragraphs": [{ "paragraph": 1, "text": "본 보고서는 …" }, { "paragraph": 2, "text": "조사 결과 …" }] },
    { "page": 2, "paragraphs": [{ "paragraph": 1, "text": "다만 이 결과만으로 …" }] }
  ],
  "files": []
}
```
- 글(`document`): `pages`에 쪽·문단이 순서대로 담긴다. 질문의 `anchor.page`·`anchor.paragraph`와 같은 번호다.
- 코드(`code`): `pages`는 비고, `files`에 **질문이 짚은 파일만** `{ path, first_line, lines[] }`로 담긴다(저장소 전체를 보내지 않는다). `lines[n - first_line]`이 n번째 줄이다.
- 쪽 그림(`pages`): `pages`·`files`는 빈 배열이고 `sheets`가 채워진다.
  ```json
  { "title": "폐렴 환자 간호과정 보고서", "material": "pages", "pages": [], "files": [],
    "sheets": [ { "page": 1, "width": 595.3, "height": 841.9,
                  "image_url": "/api/sessions/{id}/pages/1.png",
                  "blocks": [ { "block": 6, "kind": "table", "box": [0.1, 0.3186, 0.9095, 0.487],
                                "label": "1쪽 표 1 · 활력징후", "text": "표 1. 활력징후 …" } ] } ] }
  ```
  `width`·`height`는 쪽 크기(PDF pt, 사진 시연 과제는 원본 px). 상자는 겹치지 않는다(표·그림 안의 글은 그 상자에 흡수).
- 정답·판정·신호는 들어가지 않는다.

### `GET /api/sessions/{id}/pages/{page}.png?w=1600` — 쪽 그림

PNG. `w`는 출력 너비(px, 360~2000, 생략하면 원본 긴 변 1600px). 목록 썸네일은 `?w=360`. `Cache-Control: private, max-age=86400, immutable`. 없는 쪽은 404 `PAGE_NOT_FOUND`. 같은 파일을 낸 학생들은 같은 그림을 나눠 쓴다(내용 해시 키).

### `POST /api/sessions/{id}/questions/{qid}/regenerate` — 질문 하나 다시 만들기(교수: 미리 보기·검수)

`{ "instruction": "그래프 말고 표를 짚어 줘" }`(선택, 200자 이내; 본문을 비워도 됨) → 바뀐 `Question`(위 `questions[]` 항목과 같은 모양, 같은 `id`·`order`·`goal_index`).
- 같은 기준·출제 틀 안에서만 다시 만든다(고정 질문이면 문장은 그대로, 짚는 곳만 바뀐다). 지시가 위치를 말하지 않으면 지금과 다른 곳을 고른다.
- live는 Claude(지시·지금 질문을 함께 보냄), demo는 규칙 기반(지시에서 "표·그래프·글·풀이"와 "말고"를 읽는다). 시연 대본은 쓰지 않는다.
- **교수가 보는 세션에서만 된다**: 미리 보기 세션(`preview: true`, 첫 답·탭 전) 또는 검수 대기(`awaiting_review`) 세션. 바로 응시(`review_mode: "auto"`)·과제 없는 세션은 만들어지는 순간 학생에게 공개되므로 첫 답 전이라도 409 `QUESTION_LOCKED`다. 승인해 열렸거나 완료된 세션도 409 `QUESTION_LOCKED`. 교수 토큰이 있어도 같다(공개된 질문은 누구도 바꾸지 않는다).
- 손본 흔적은 질문의 `edits`에 쌓인다(아래 `PATCH`도 같다). 응답과 검수 묶음·리포트 항목의 `edits`로 보인다(손대지 않은 질문은 `[]`).
- 미리 보기에서 고친 것은 과제의 출제 틀을 바꾸지 않는다(틀은 `PUT /api/assignments/{id}`).

### `PATCH /api/sessions/{id}/questions/{qid}` — 질문 문장 고치기

`{ "prompt": "…" }`(1~200자) → `Question`. 짚은 곳·탭 과제는 그대로, 본 턴 문장도 바뀌고 `review.flags`는 새 문장으로 다시 계산한다. 조건은 위와 같다(미리 보기·검수 대기 세션만, 아니면 409 `QUESTION_LOCKED`).

### `POST /api/sessions/{id}/questions/{qid}/turns/{turn_id}/answer` — 턴 답변 / 재녹음

`multipart/form-data`

| 필드 | 필수 | 설명 |
|---|---|---|
| `audio` | audio·transcript 중 하나 | MediaRecorder 결과(webm/ogg/mp4/wav/mpeg, 15MB 이하) |
| `transcript` | 〃 | 타이핑 답변. 그 세션의 `typed_answers_allowed`일 때만(실제 시험과, 답을 실제로 다루는 demo 세션은 기본 차단) |
| `device_transcript` | | 녹음(`audio`)과 함께 보내는 브라우저 받아쓰기(SpeechRecognition 최종 결과, 4000자 이내). 서버 음성 인식이 **없거나 실패했을 때만** 쓴다 |
| `client_attempt_id` | | **녹음(또는 타이핑 답)마다** 클라이언트가 만든 id(예: `crypto.randomUUID()`, 100자 이내). 같은 id로 다시 보낸 요청은 같은 답의 재전송으로 본다(아래) |
| `duration_sec` | ✔ | 녹음 길이. 그 턴의 `time_limit_sec`(본 턴 90초·꼬리 60초) + 유예 3초 초과 시 422 `ANSWER_TOO_LONG` |
| `shown_at_ms` | | 질문이 보인 시각(=녹음 시작 직전) |
| `record_started_ms` | | 녹음 시작 시각 |
| `speech_onset_ms` | | 첫 발화(클라이언트 VAD) |
| `speech_segments` | | JSON `[[start_ms,end_ms], ...]` 시간순, 겹침 없음 |
| `visibility_events` | | JSON `[{"type":"hidden"|"visible","at_ms":...}]` |
| `interjections_shown` | | JSON `[{"id":"jUR4Rgwx-i1","at_ms":...}]` |

**같은 답을 두 번 보내도 한 번만 처리한다**(두 번 누름·네트워크 재시도):
- 같은 `client_attempt_id`가 이미 기록돼 있으면 **그때의 결과를 그대로** 돌려준다(200, 같은 `attempt`·`rerecords_left`·`next_turn`). 음성 인식·꼬리질문을 다시 부르지 않고 재녹음으로 세지도 않는다.
- 같은 턴을 처리하는 중에 또 오면: 같은 `client_attempt_id`면 그 결과를 함께 기다려 같은 응답을 주고, 다르거나 없으면 **409 `ANSWER_IN_PROGRESS`**로 바로 돌려보낸다(AI 호출 전에 거른다). 화면은 전송 중에 버튼을 잠그고, 409를 받으면 잠시 뒤 세션을 다시 조회한다.
- 재시도할 때는 **같은 id**를, 재녹음(새 녹음)에는 **새 id**를 쓴다. id를 보내지 않으면 예전처럼 같은 `turn_id`의 두 번째 요청은 재녹음이다.

같은 `turn_id`로 (새 `client_attempt_id`로) 다시 보내면 **재녹음**(질문당 1번, 가장 최근에 답한 턴만, 다음 질문을 시작하기 전까지). 두 녹음 모두 보관되고 평가는 마지막 녹음으로 한다. 재녹음하면 그 답을 근거로 만든 다음 꼬리 턴은 **새 id로 다시 만들어진다**.

응답:
```json
{
  "question_id": "jUR4Rgwx",
  "turn_id": "jUR4Rgwx-t1",
  "transcript": "음, 딕셔너리는 해시라서요, 키로 바로 찾을 수 있어요. 리스트면 하나씩 봐야 하거든요.",
  "attempt": 1,
  "rerecords_left": 1,
  "next_turn": {
    "id": "jUR4Rgwx-t2", "kind": "follow_up",
    "prompt": "방금 '딕셔너리'라고 하셨는데, 19행에서 그게 실제로 어떻게 일어나는지 예를 들어 주세요.",
    "time_limit_sec": 60, "status": "pending", "attempts_used": 0, "transcript": null,
    "speech_url": "/api/sessions/yRgT9Yuf/questions/jUR4Rgwx/turns/jUR4Rgwx-t2/speech?v=a41c9e02d3",
    "speech_duration_ms": null
  },
  "question_done": false,
  "next_question_id": "jUR4Rgwx"
}
```
- **전사본은 서버 음성 인식이 기준이다**(`GET /api/health`의 `ai.transcriber: "live"`일 때). 응답의 `transcript`가 서버가 들은 말이고, 화면에는 이것을 보여 준다(브라우저 받아쓰기와 다를 수 있다).
  - 서버 인식이 실패하거나 8초(`SEOLMYEONG_STT_TIMEOUT_SEC`)를 넘기면: `device_transcript`가 있으면 그것으로 이어 가고(200), 리포트의 그 시도에 `"기기 받아쓰기 사용"` 표시가 붙는다. 없으면 503 `TRANSCRIPTION_FAILED`(시도 횟수를 쓰지 않는다 — 같은 턴으로 같은 녹음을 다시 보낸다). 어느 쪽이든 받은 녹음은 답이 기록될 때 함께 보관된다.
  - 침묵·소음·알아들을 수 없는 녹음은 지어내지 않고 422 `EMPTY_ANSWER`다(`device_transcript`가 있어도 — 브라우저가 주운 소리가 읽어 준 질문일 수 있다). 다시 녹음하게 한다.
  - 서버에 음성 인식이 없으면(`ai.transcriber: "fake"`, live 모드) `device_transcript`가 유일한 글자다: 없으면 422 `EMPTY_ANSWER`.
- 꼬리질문은 **방금 전사된 학생의 말**에서 표현을 인용해 만든다(미리 전달해 둘 수 없음). live는 Haiku로 짧게(목표 2초), 실패·지연 시 규칙 기반으로 대체.
- `next_turn == null && question_done == true`면 다음 질문(`next_question_id`)으로.

### 질문 읽어 주기 — `GET /api/sessions/{id}/questions/{qid}/turns/{turn_id}/speech`

면접관이 질문과 꼬리질문을 소리 내어 읽는다. 응답은 `audio/mpeg`(MP3) 바이트, 헤더 `X-Speech-Duration-Ms`(길이), `Cache-Control: private, max-age=86400`.

- **주소는 응답에 실려 온다**: 턴마다 `speech_url`·`speech_duration_ms`(세션의 `questions[].turns[]`, 답변 응답의 `next_turn`), 질문에도 본 턴의 것이 `questions[].speech_url`·`speech_duration_ms`로 한 번 더 온다. 주소를 직접 조립하지 말고 이 값을 그대로 쓴다(`?v=`는 문장의 지문 — 교수가 문장을 고치면 주소가 바뀐다). `GET /api/sessions/{id}/questions/{qid}/speech`는 본 턴의 줄임 주소다.
- **읽는 말은 `prompt` 그대로다**(낱말을 더하지 않는다). 기호 몇 개만 읽는 법을 정한다: `dy/dx` → "dy dx", `y²` → "y 제곱", `count_words` → "count words", `36.5~37.5` → "36.5에서 37.5".
- **`speech_url: null`**: 음성 합성이 꺼져 있다(`GET /api/health`의 `ai.speech: "off"` — OpenAI 키가 없거나 `SEOLMYEONG_TTS_ENABLED=false`) 또는 검수 대기 세션. 글로만 진행한다.
- **`speech_duration_ms: null`**: 아직 소리를 만들지 않았다(만드는 중일 수 있다). 소리의 `ended` 이벤트나 응답 헤더 `X-Speech-Duration-Ms`로 길이를 안다. 한 번 만든 뒤에는 세션을 다시 조회하면 채워져 있다.
- **미리 만들기**: 세션이 시작되면(동기·비동기 모두) 모든 본 질문을, 검수 승인 때 그 세션의 질문을, 꼬리질문은 만들어지는 순간 뒤에서 만들기 시작한다. 요청이 먼저 오면 그 요청이 완성을 기다린다(보통 1.5~2.5초). 같은 문장은 한 번만 만들어 `.data/speech/`에 둔다(고정 질문·시연 과제는 학생이 달라도 한 번).
- **보이는 것만 들을 수 있다**: 검수 대기(`awaiting_review`) 세션과 아직 차례가 오지 않은 질문(앞 질문을 끝내지 않음)은 404 `SPEECH_NOT_AVAILABLE`. 없는 턴은 404 `TURN_NOT_FOUND`.
- **실패는 시험을 막지 않는다**: 합성 실패·시간 초과(10초)는 404 `SPEECH_NOT_AVAILABLE`("질문을 읽어 주는 소리를 준비하지 못했어요. 글로 진행해 주세요."). 화면은 소리 없이 곧바로 녹음을 시작한다. 실패한 문장은 30초 동안 다시 만들지 않는다.
- 끼어들기(`interjections`)는 읽어 주지 않는다(학생이 말하는 중에 뜨므로 마이크에 섞인다).

#### 고정 문장 — `GET /api/speech/lines` · `GET /api/speech/lines/{id}`
```json
[ { "id": "practice", "text": "오늘 아침에 무엇을 먹었는지, 생각나는 대로 말해 주세요.",
    "speech_url": "/api/speech/lines/practice?v=8c1d2e4f90", "speech_duration_ms": 4296 },
  { "id": "follow_up_lead", "text": "이어서 물을게요.",
    "speech_url": "/api/speech/lines/follow_up_lead?v=51ab09c3d7", "speech_duration_ms": 1320 } ]
```
학생이 듣는 고정 문장(연습 질문, 꼬리질문 앞의 "이어서 물을게요.")과 그 소리. 화면의 문구는 이 `text`와 글자까지 같아야 한다. 음성 합성이 꺼져 있으면 `speech_url: null`. 없는 id는 404 `SPEECH_NOT_AVAILABLE`.

### `POST /api/sessions/{id}/questions/{qid}/tap` — 탭(클릭) 과제

```json
{ "selected": "18", "elapsed_ms": 3100 }
```
`selected`는 문자열·숫자 하나 또는 배열. 응답 `{ "question_id": "...", "recorded": true }` — 정답 여부는 학생에게 주지 않는다. 시간 제한(`tap_task.time_limit_sec`, 20초 — 여러 쪽을 넘기며 찾을 시간) + 1초 유예 초과는 `timed_out`으로 기록된다.

### `POST /api/sessions/{id}/complete`

모든 질문이 `done`이어야 한다(탭은 선택). 평가와 확인 신호 계산을 돌려 리포트를 고정한다(멱등). 학생 화면용이라 리포트 본문은 주지 않는다. 전체 녹화 과제의 녹화는 여기서 닫히지 않는다 — 완료 뒤에도 `finish` 전까지 조각을 받는다(§5-2).
```json
{ "session_id": "yRgT9Yuf", "status": "completed", "report_ready": true }
```

### 원격 시험 채널

#### `POST /api/sessions/{id}/pairing` → 201
```json
{ "pair_token": "PxjeHt_7ICY8p2mC-28CGrl1ejwHAKOH",
  "pair_url": "http://localhost:5173/pair/PxjeHt_7ICY8p2mC-28CGrl1ejwHAKOH",
  "expires_at": "2026-11-24T06:31:59.967560Z" }
```
`pair_url`을 QR로 띄운다. 10분, 일회용. 주소 앞부분은 이 순서로 정한다.
1. 서버 설정 `SEOLMYEONG_PAIR_URL_BASE`가 있으면 그 값.
2. 없으면(기본) 이 요청을 보낸 **PC 화면의 주소**(`Origin` 헤더) + `/pair`. 휴대폰은 https(또는 localhost)에서만 카메라를 켤 수 있어서 `https://*.ts.net`(Tailscale), `localhost`·`127.0.0.1`, `SEOLMYEONG_CORS_ORIGINS`에 있는 주소만 쓴다. 예: PC를 `https://pc.tail6f4863.ts.net`으로 열었으면 `https://pc.tail6f4863.ts.net/pair/<토큰>`.
3. 그 밖(Origin 없음·믿지 않는 주소)이면 `http://localhost:5173/pair`.

화면은 바뀔 게 없다. 브라우저가 `Origin`을 알아서 보내고, Vite 프록시도 그대로 넘긴다.

#### `POST /api/pair/{pair_token}` (휴대폰)
```json
{ "session_id": "yRgT9Yuf", "device_id": "Xtqm5xHG",
  "upload_token": "wqviO_vOMs3E1EhMw3fUiD6-3oC_Loe4", "frame_interval_ms": 2000 }
```
재사용·만료 시 410 `PAIRING_TOKEN_INVALID`.

#### `POST /api/sessions/{id}/side-frames` → 201 (휴대폰, 약 2초마다)
헤더 `Authorization: Bearer <upload_token>`, multipart `frame`(jpeg 권장·png·webp, 2MB 이하), `captured_at_ms`.
```json
{ "frame_id": "IDJpmCQ8", "channel": "side_camera", "captured_at_ms": 1764000011000 }
```

#### `POST /api/sessions/{id}/frames?channel=screen|webcam` → 201 (PC)
multipart `frame`, `captured_at_ms`, 선택 `screen_surface`(`monitor|window|browser`, 화면 채널 첫 프레임에 한 번). 화면 약 3초·웹캠 약 2초 간격. 프레임 업로드가 곧 하트비트다. 응답은 위와 같은 모양.

#### `POST /api/sessions/{id}/screen-surface` → 204
```json
{ "surface": "monitor" }
```
`getDisplayMedia` 트랙의 `displaySurface`. `monitor`가 아니면 `channels.screen.status = "missing"`.

#### `POST /api/sessions/{id}/observations` (PC·휴대폰 온디바이스 감지)
```json
[
  { "channel": "side_camera", "at_ms": 1764000011000, "kind": "second_device", "detail": "휴대폰 화면" },
  { "channel": "webcam", "at_ms": 1764000013000, "kind": "gaze_off_while_speaking", "detail": "" }
]
```
`kind`: `second_device | extra_person | face_missing | gaze_off_while_speaking | window_switch | overlay_suspect`. 한 번에 200건까지. 응답 `{ "accepted": 2 }`. 해석은 완료 시 확인 신호로 정리된다(답변 시간 안이면 해당 턴, 밖이면 세션 단위 신호).

---

## 5. 교수용

### `GET /api/sessions?assignment_id=` — 학생 × 질문 목록

`assignment_id`를 주면 그 과제의 세션만.

```json
[
  {
    "id": "s2bjI4Ez",
    "assignment_id": "Ab12Cd34",
    "student_name": "이서연",
    "title": "단어 빈도 세기 (Python 과제 3)",
    "source_kind": "sample",
    "status": "completed",
    "mode": "demo",
    "answers": "scripted",
    "exam_mode": "pc_side_camera",
    "created_at": "2026-11-24T06:22:00.997934Z",
    "completed_at": "2026-11-24T06:22:02.256611Z",
    "progress": { "done": 3, "total": 3 },
    "verdict_counts": { "understood": 0, "partial": 3, "not_explained": 0 },
    "reviewed_count": 0,
    "needs_check": true,
    "face_check_status": null,
    "questions": [
      { "id": "7Xqj1NMV", "order": 1, "topic": "소문자로 바꾸는 이유", "anchor_label": "19행",
        "ai_verdict": "partial", "professor_verdict": null, "professor_adjust": 0,
        "goal_index": 0, "lens": "바꿔 보기" },
      { "id": "qZfxyo7U", "order": 2, "topic": "딕셔너리를 쓴 이유", "anchor_label": "23행",
        "ai_verdict": "partial", "professor_verdict": null, "professor_adjust": 0 },
      { "id": "cuh01qKu", "order": 3, "topic": "get 기본값 0의 의미", "anchor_label": "30행",
        "ai_verdict": "partial", "professor_verdict": null, "professor_adjust": 0 }
    ],
    "paper": {
      "material": "code",
      "pages": [[26, 0, 38, 3]],
      "indents": [[0, 0, 0, 0]],
      "marks": [{ "question_id": "7Xqj1NMV", "page": 0, "start": 18, "span": 1 }]
    }
  }
]
```
최근 세션이 먼저. 완료 전에는 `verdict_counts`·`needs_check`·`ai_verdict`가 `null`. `questions[].professor_adjust`는 교수 판정의 세부 조정(-1·0·1, 판정이 없으면 0 — 아래 `PUT …/judgment`). `status`는 `awaiting_review | in_progress | completed`(지도 `students[].status`도 같다). 미리 보기 세션은 목록에 나오지 않는다.

`paper`는 목록에 그리는 작은 종이 그림용 윤곽이다. **본문 글자는 없고 길이만 있다.**
- 글: `pages[쪽][문단]` = 그 문단의 글자 수, `indents`는 빈 배열.
- 코드: 질문이 짚은 파일마다 한 쪽. `pages[파일][줄]` = 그 줄의 길이, `indents[파일][줄]` = 들여쓰기 칸 수. 파일당 앞 160줄까지만.
- `marks`: 질문이 짚은 자리. `page`·`start`는 0부터 세고, `span`은 덩어리(문단·줄) 개수다. 160줄 밖을 짚은 질문은 빠진다.
- 쪽 그림(`material: "pages"`): `pages`·`indents`는 빈 배열, `sheets: [{ page, aspect, thumb_url }]`(`aspect` = 세로÷가로, `thumb_url` = `/api/sessions/{id}/pages/1.png?w=360`), `marks[]`에 `box`가 붙는다(`page`는 `sheets` 안 순서로 0부터, `start` = 블록 번호 - 1, `span` = 1). 다른 종류는 `sheets: []`, `box: null`.

### `GET /api/sessions/{id}/report`

```json
{
  "session_id": "s2bjI4Ez",
  "assignment_id": "Ab12Cd34",
  "student_name": "이서연",
  "submission": { "title": "단어 빈도 세기 (Python 과제 3)", "source_kind": "sample",
                  "source_label": "단어 빈도 세기 (Python 과제 3)", "material": "code" },
  "created_at": "2026-11-24T06:22:00.997934Z",
  "completed_at": "2026-11-24T06:22:02.256611Z",
  "overall": { "understood": 0, "partial": 3, "not_explained": 0 },
  "reviewed_count": 0,
  "integrity": {
    "needs_check": true,
    "label": "대면 확인 권장",
    "reasons": ["글을 읽는 듯한 문어체", "질문 문장을 소리 내어 그대로 읽음", "다른 기기 화면이 보임"]
  },
  "face_check": null,
  "exam_mode": "pc_side_camera",
  "session_signals": [],
  "items": [
    {
      "question_id": "7Xqj1NMV",
      "order": 1,
      "question": "19번째 줄의 lower()를 지우면 결과가 어떻게 달라질까요?",
      "topic": "소문자로 바꾸는 이유",
      "intent": "대소문자 정규화가 집계 결과에 주는 영향을 이해하는지",
      "anchor": { "kind": "code", "path": "word_count.py", "line_start": 19, "line_end": 19,
                  "highlight_line": 19, "label": "19행", "snippet_lines": [ ... ] },
      "verdict": "partial",
      "verdict_label_ko": "부분 이해",
      "professor_verdict": null,
      "professor_verdict_label_ko": null,
      "professor_adjust": 0,
      "professor_comment": "",
      "summary": "대소문자 통일, 집계가 갈라지는 문제는 설명, 꼬리질문에서의 재설명은 설명 못함",
      "summary_flags": [],
      "evidence_quotes": ["첫째, 대소문자 통일의 측면에서 대소문자를 활용할 수 있습니다."],
      "evidence": ["word = word.strip(string.punctuation)"],
      "review_flags": [],
      "edits": [],
      "concepts_explained": ["대소문자 통일", "집계가 갈라지는 문제"],
      "concepts_missing": [],
      "concepts_unasked": [],
      "main_coverage": 1.0,
      "follow_up_coverage": 0.0,
      "transcript": "19번째 줄의 lower()를 지우면 … 적절한 선택입니다.",
      "answer_audio_url": null,
      "answer_duration_sec": 30.0,
      "turns": [
        {
          "id": "7Xqj1NMV-t1", "kind": "main",
          "prompt": "19번째 줄의 lower()를 지우면 결과가 어떻게 달라질까요?", "time_limit_sec": 90,
          "attempts": [
            {
              "number": 1,
              "transcript": "…",
              "duration_sec": 30.0,
              "channel": "typed",
              "recorded_at": "2026-11-24T06:22:01.001466Z",
              "audio_url": null,
              "label": null,
              "is_counted": true,
              "timeline": {
                "shown_at_ms": 0, "record_started_ms": 40, "speech_onset_ms": 1800,
                "speech_segments": [[1800, 6500], [11400, 15600], [15720, 19920]],
                "end_ms": 30040, "visibility_events": [], "interjections_shown": []
              }
            }
          ]
        },
        {
          "id": "7Xqj1NMV-t2", "kind": "follow_up",
          "prompt": "방금 말씀하신 '대소문자'가 이 코드 19행에서는 구체적으로 무엇을 뜻하나요?",
          "time_limit_sec": 60,
          "attempts": [ { "number": 1, "transcript": "그냥 그렇게 하는 게 좋다고 해서요.", "...": "..." } ]
        }
      ],
      "tap": {
        "prompt": "단어 앞뒤의 문장 부호를 떼어 내는 줄을 눌러 보세요", "time_limit_sec": 20,
        "choice_kind": "line", "choices": [ { "id": "18", "label": "18행", "text": "..." } ],
        "correct": ["18"], "done": true, "selected": ["14"], "elapsed_ms": 9600,
        "is_correct": false, "timed_out": true
      },
      "interjections": [ { "id": "7Xqj1NMV-i1", "trigger_terms": ["소문자", "lower", "lowercase"], "prompt": "…" } ],
      "signals": [
        { "code": "question_echo", "label_ko": "질문 문장을 소리 내어 그대로 읽음",
          "detail_ko": "답변 앞부분에서 질문 문장을 그대로 읽음 (0:01–0:05)", "weight": 1.5,
          "turn_id": "7Xqj1NMV-t1", "at_ms": 1795500714798 },
        { "code": "second_device", "label_ko": "다른 기기 화면이 보임",
          "detail_ko": "측면 카메라 · 본 답변 0:11 — 책상 위 휴대폰 화면이 켜져 있음", "weight": 2.0,
          "turn_id": "7Xqj1NMV-t1", "at_ms": 1795500723998 },
        { "code": "tap_miss", "label_ko": "말한 위치를 화면에서 짚지 못함",
          "detail_ko": "말로는 잘 설명했지만 탭 과제 시간 초과 (9.6초)", "weight": 2.0,
          "turn_id": null, "at_ms": null }
      ]
    }
  ],
  "disclaimer": "AI는 근거만 제시합니다. 최종 판단은 교수님이 합니다.",
  "recordings_available": false
}
```

- `recordings_available`: 이 응시의 녹화 영상이 있으면 `true`(전체 녹화 과제에서 학생이 동의하고 올린 경우만, §5-2).
- 항목마다 `goal_index`·`goal`·`lens`(§4 질문과 같음)가 더 있다.
- 항목 `edits`는 해당 질문의 수정 기록이며 §4 질문 `edits`와 같다(기본 `[]`).
- 항목 `evidence`(질문이 기대는 확인된 제출물 인용)·`review_flags`(질문의 검수 표시, §4 `review.flags`와 같음)·`summary_flags`(평가에 붙는 표시. `"규칙 기반 평가"`: AI 평가 호출이 실패해 낱말 맞추기로 대신함 → `POST /reevaluate`로 다시 평가. 평가 요약 사후 검사: 요약이 전사본·제출물에 없는 사실을 말하거나 제출물에 있는 것을 "없다"고 쓰면 요약을 "설명한 개념 / 빠진 개념"으로 보수적으로 고쳐 쓰고 `"요약 근거 확인 필요"`). `evidence_quotes`는 여전히 학생 전사본에서 그대로 따온 구절만.
- **묻지 않은 것은 빠진 것이 아니다.** `concepts_missing`에는 **물었는데 설명하지 못한 것만** 들어간다 — 본 질문·꼬리질문·답하는 도중 실제로 뜬 끼어들기 문장(루브릭이 있는 질문은 기준 제목·수준 문장 포함)이 물은 것. AI는 빠진 것마다 그것을 물은 구절을 대야 하고, 서버가 그 구절이 학생이 받은 질문 문장에 글자 그대로 있는지 대조한다(결정적 검사). 대지 못한 것은 `concepts_unasked: string[]`로 옮긴다. `concepts_unasked`는 질문이 짚은 곳이나 기대 개념에는 있지만 아무도 묻지 않은 것으로, **참고일 뿐 흠이 아니다**(화면에 보여 준다면 "묻지 않은 내용(참고)"처럼 중립으로). 제안 판정과 `main_coverage`·`follow_up_coverage`도 물은 것만 놓고 정한다. 서버가 옮긴 것이 하나라도 있으면 `summary_flags`에 **`"질문 범위 확인 필요"`**가 붙는다(제안 판정이 그것 때문에 낮아졌을 수 있으니 교수가 확인). 루브릭이 있으면 수준 문장이 그대로 잣대다.
- `summary`는 학생이 실제로 한 말을 따라 쓴다: 일부를 말했으면 말한 데까지 적고 빠진 단계 하나를 구체적으로 짚는다(넓은 이름으로 "…는 설명 못함"이라고 뭉뚱그리지 않는다).
- 질문의 기대 개념(평가의 참고 자료)은 **그 질문 문장이 묻는 것만** 담는다: 질문을 만들 때 개념마다 그것이 답하는 질문 문장의 구절을 대게 하고, 질문 문장에 없는 구절을 댄 개념은 뺀다.
- 항목 `basis`: 판단 근거(새 AI 호출 없이 평가가 낸 것을 학생 말·질문 문장에 잇는다) — `{ "level": "partial", "level_sentence": "효과는 말하지만 기전의 중간 단계가 빠지거나 뒤섞인다", "said": [ { "concept": "분비물 점도 감소", "quote": "물을 많이 마시면 가래가 묽어지니까요.", "turn_id": "q2-t1" } ], "missing": [ { "concept": "섬모·기침으로 배출", "asked_quote": "몸속에서 일어나는 순서대로", "asked_turn_id": "q2-t1" } ], "unasked": [] }`. `level`은 AI 제안 판정, `level_sentence`는 그 수준에 해당하는 교수의 수준 문장(질문이 든 기준 사본, 없거나 비면 `null`). `said[]`는 `concepts_explained`마다 그 개념을 말한 학생 문장 — `evidence_quotes`와 평가에 쓰인 답(턴마다 마지막 시도)의 문장 가운데 개념의 낱말(2글자 이상, 앞 두 글자로 견줘 조사 차이는 무시)이 가장 많이 겹치는 것을 **전사본 글자 그대로**, 겹치는 낱말이 없으면 `quote`·`turn_id` 모두 `null`. `missing[]`는 `concepts_missing`마다 평가가 댄, 그것을 물은 질문 구절(질문 문장 그대로)과 그 구절이 든 본 질문·꼬리질문의 턴(끼어들기·수준 문장에만 있으면 `asked_turn_id: null`). 규칙 기반·대본 평가와 이 칸이 생기기 전 저장된 평가는 `asked_quote: null`. `unasked`는 `concepts_unasked` 그대로(참고일 뿐 흠이 아님).
- 항목 `professor_verdict`·`professor_adjust`·`professor_comment`: 교수 판정과 같은 수준 안의 세부 조정(-1 조금 덜 · 0 그대로 · +1 조금 더), 학생에게 보낼 한마디(없으면 `""`). 아래 `PUT …/judgment`로 기록한다.
- 항목 `criterion`: `{ "index": 0, "title": "…", "levels": { "understood": "…", "partial": "…", "not_explained": "…" }, "weight": 34 }` — 질문이 겨냥한 루브릭 기준(질문이 만들어질 때의 사본). 단 `weight`는 **과제의 지금 기준 배점**이다(배점을 고치면 따라 바뀐다). 과제 없는 세션은 `null`. 평가기는 이 수준 문장 중 어느 것에 가장 맞는지로 `verdict`를 제안하고, `summary`는 그 수준 문장과 학생 말을 잇는 한 줄이다.
- 턴 `reason`: 꼬리질문이면 왜 이어 물었나(한 줄, 예: `"'연구 기준'이라고만 해서 출처를 확인"`), 본 턴은 `null`. 꼬리질문은 같은 기준 안에서만 묻는다(기준 제목·수준 문장·`avoid`를 받는다).
- **마지막 꼬리질문은 질문의 핵심 가운데 아직 설명하지 않은 것을 겨냥한다.** 꼬리질문은 늘 학생이 방금 한 말을 인용해 거기서 출발하지만(미리 받아 둔 답을 읽지 못하게), 학생의 말만 따라가다 본 질문이 물은 핵심을 한 번도 묻지 못하고 끝나지 않게 한다. 서버는 꼬리질문을 만드는 같은 호출에 "본 질문이 물은 것(중요한 순)과 학생 답에 아직 나오지 않은 것"을 함께 싣는다(추가 호출 없음 — 지연은 그대로). 꼬리질문은 그 지점이 **있는 자리**만 가리키고(코드의 줄·화면에 보이는 이름, "표시한 표의 그 값") 답은 말하지 않는다: 기대 개념의 단서 낱말 가운데 학생이 아직 말하지 않았고 제출물·앞선 질문에도 없는 낱말이 꼬리질문에 나오면 결정적 검사가 버리고 다시 만든다. 기존 근거 검사(학생 말 인용·제출물에 없는 사실·위치 번호)도 그대로 돈다. 꼬리질문이 **그 자리에서 일어나는 일을 먼저 풀어 말한 뒤** 묻는 것도 막는다: `"…14행과 25행의 반복에서 같은 i로 채우는 건 짝짓기와 어떻게 이어지나요?"`처럼 관찰을 담은 구절(같은·반대로·먼저…)을 주어로 삼았는데 그 말이 학생의 답·앞선 질문·짚은 곳에 없으면 버리고 다시 만든다(`"…14행과 25행의 두 반복은 서로 어떤 관계인가요?"`). 코드의 줄 번호는 문장의 첫 줄로 고쳐 적고, 줄에 붙여 말한 이름이 그 문장에 없으면 버린다(§4 "코드의 줄 번호는 문장의 첫 줄"). 규칙 기반 경로는 아래와 같이 돌려 묻는다.
- **규칙 기반 꼬리질문(대체 경로)**: 실제 생성이 실패하거나 근거 검사에 걸렸을 때, 그리고 실제 AI가 없는 서버에서 쓰인다. 낱말을 틀에 끼우는 방식이라 무엇을 끼우는지를 좁게 잡는다(응답 모양은 그대로, 문장만 달라진다).
  - 학생의 말을 인용하는 것은 그 낱말이 **이 질문과 이어져 있을 때만**이다: 기대 개념의 단서를 담은 낱말이거나, 짚은 곳·제출물에 실제로 있는 말. 질문과 상관없는 낱말, 어디에나 붙는 말(`수치`·`결과`·`원인`…), 질문 문장을 되받은 말은 인용하지 않는다 — 예전의 `"방금 말씀하신 '가래'가 표시한 그래프에서는 구체적으로 무엇을 가리키나요?"` 같은 문장은 나오지 않는다.
  - 인용할 말이 없으면 **질문 자신의 문장**에서 만든다: 처음 질문이 물은 것 가운데 지금까지의 답에 단서가 나오지 않은 물음을, 끝맺음만 바꿔 가리킨다. 예: `"방금 답만으로는 곡선의 어떤 모양을 보고 거기라고 정했는지가 잘 드러나지 않았어요. 그 부분을 표시한 그래프에서 짚어 가며 말해 주세요."` 질문에 이미 있던 말만 쓰므로 답을 알려 주지 않는다. 인용할 말이 있으면 `"방금 '…'라고 하셨는데, 그것만으로는 …가 잘 드러나지 않았어요. …"`.
  - 모르겠다고 했거나 답이 거의 비었으면 캐묻지 않고 범위를 좁혀 다시 권한다: `"괜찮아요. 한 번에 다 말하지 않아도 돼요. 표시한 그래프를 다시 보면서, …부터 하나만 말해 볼까요?"`
  - 마지막 꼬리질문인데 남은 것을 물음 하나로 떼어 가리킬 수 없으면(물음이 하나뿐인 질문) `"… 처음 질문에서 아직 말하지 않은 부분을 … 짚어 가며 설명해 주세요."`. 앞에서 한 꼬리질문과 같은 문장은 다시 쓰지 않는다.
  - 근거 검사(인용은 학생의 직전 답 그대로, 숫자·이름은 제출물에, 글·쪽 제출물은 위치 번호 금지)는 그대로 거친다. 걸리면 그 문장을 버리고 다음 문장으로, 남는 것이 없으면 `"방금 설명하신 내용을 표시한 부분과 연결해 조금 더 구체적으로 말씀해 주세요."`
- `attempts[].label`: 재녹음이면 `"질문을 이미 본 뒤 다시 녹음"`, 전사본이 브라우저 받아쓰기에서 왔으면 `"기기 받아쓰기 사용"`(둘 다면 `" · "`로 이음). `attempts[].transcript_source`: `server`(서버 음성 인식) · `device`(브라우저 받아쓰기 — 서버 인식이 없거나 실패) · `typed`. `is_counted`: 평가에 쓰인 시도.
- `audio_url`: 음성 답변만(타이핑이면 null). `GET`하면 원본 오디오(업로드한 content-type 그대로).
- `signals[].at_ms`: 근거 시각(클라이언트 epoch ms) — 증거 구간·타임라인 이동용.

#### 확인 신호 코드

| code | label_ko | 근거 |
|---|---|---|
| slow_onset | 답변 시작까지 긴 침묵 | 질문 표시 후 첫 발화까지 > 8초 **그리고** 본인의 다른 턴보다 확연히 느림(×1.5 & +3초) |
| fluent_after_silence | 긴 침묵 뒤 막힘없는 답변 | 5초 이상 침묵 뒤 쉼 비율 ≤ 8% 또는 본인 평소의 절반 이하 |
| written_style | 글을 읽는 듯한 문어체 | '~니다' 연속·따라서·첫째 등(본인 다른 답보다 +0.25) |
| followup_drop | 꼬리질문에서 설명이 급격히 줄어듦 | 본 답변 개념 설명 ≥ 60%인데, 꼬리 답변이 모두 기대 개념을 전혀 다루지 않고 짧거나 얼버무림("잘 모르겠어요"). 꼬리 답변이 더 짧거나 개념을 덜 다룬 것만으로는 잡지 않는다(꼬리질문은 좁은 것 하나를 묻는다) |
| left_app | 답변 중 화면 이탈 | visibility hidden 구간 |
| tap_miss | 말한 위치를 화면에서 짚지 못함 | 답은 강했는데 탭 오답·시간 초과 |
| question_echo | 질문 문장을 소리 내어 그대로 읽음 | 질문 길이 창 유사도 ≥ 0.7(핵심어 몇 개 반복은 제외) |
| stall_after_interjection | 끼어들기 질문 뒤 긴 멈춤 | 막힘없이 말하다 끼어들기 뒤 8초 이상 & 본인 평소 쉼의 3배 이상 |
| second_device / extra_person / face_missing / gaze_off_while_speaking / window_switch / overlay_suspect | 다른 기기 화면이 보임 / 다른 사람이 보임 / 얼굴이 카메라에서 벗어남 / 말하는 동안 시선이 화면 밖 / 다른 창으로 전환 / 화면 위에 겹친 창이 있는 듯함 | 클라이언트 관찰 |
| rerecorded | 재녹음 사용 | 참고용 — `needs_check` 개수에 세지 않음 |

### `GET /api/sessions/{id}/evidence?question_id=` — 증거 구간

신호의 `at_ms` ±10초를 구간으로 만든다. 가까운 신호는 한 구간으로 합치되 **한 구간은 30초를 넘지 않는다**(넘으면 그 신호부터 새 구간 — 앞 구간과 조금 겹칠 수 있다). 그래서 답이 이어지는 응시도 구간이 여러 개로 나뉘어, 어느 장면이 어느 신호의 근거인지 보인다. 채널마다 고르게 최대 8장의 프레임을 준다(전체 녹화를 볼 필요 없음). `question_id`를 빼면 세션 전체 — 화면은 질문별(`?question_id=`)로 부르는 것을 권한다.
```json
{
  "session_id": "s2bjI4Ez",
  "question_id": "7Xqj1NMV",
  "windows": [
    {
      "start_ms": 1795500712798,
      "end_ms": 1795500743998,
      "reason_codes": ["written_style", "question_echo", "second_device", "gaze_off_while_speaking"],
      "reason_labels_ko": ["글을 읽는 듯한 문어체", "질문 문장을 소리 내어 그대로 읽음",
                           "다른 기기 화면이 보임", "말하는 동안 시선이 화면 밖"],
      "frames": {
        "screen": [ { "id": "4O01JKD5", "at_ms": 1795500720998, "url": "/api/frames/4O01JKD5" } ],
        "webcam": [ { "id": "J4GKYRn9", "at_ms": 1795500720998, "url": "/api/frames/J4GKYRn9" } ],
        "side":   [ { "id": "efVK1LNr", "at_ms": 1795500720998, "url": "/api/frames/efVK1LNr" } ]
      }
    }
  ]
}
```
완료 전에는 409 `REPORT_NOT_READY`.

### `GET /api/frames/{frame_id}` — 프레임 이미지(교수용)
이미지 바이트(`image/jpeg` 등). 세션·채널마다 최근 600장만 보관하므로 오래된 프레임은 404 `FRAME_NOT_FOUND`.

### `GET /api/sessions/{id}/questions/{qid}/turns/{turn_id}/audio?attempt=n`
녹음 원본. `attempt`를 빼면 유효한(마지막) 시도. 타이핑 답변·없는 시도는 404 `AUDIO_NOT_FOUND`.

### `PUT /api/sessions/{id}/questions/{qid}/judgment` — 교수 판정
```json
{ "verdict": "partial", "adjust": 1, "comment": "가래가 묽어지는 데까지는 좋았어요." }
```
`verdict`가 `null`이면 판정·세부 조정·한마디를 모두 지운다. AI 판정은 덮어쓰지 않는다. 완료 후에만.
- `adjust`(선택): 같은 수준 안에서 `-1` 조금 덜 · `0` 그대로 · `1` 조금 더(상대평가용 — 7점인지 8점인지). 빼면 판정이 바뀔 때 `0`으로, 같으면 그대로 둔다. 다른 값은 422 `VALIDATION_ERROR`.
- `comment`(선택): 학생에게 보낼 한 줄(앞뒤 공백 정리, 300자 이내 — 넘으면 422 `VALIDATION_ERROR`). 빼면 그대로, `""`이면 지운다.
- 예전 본문 `{ "verdict": "partial" }`도 그대로 동작한다.
```json
{ "question_id": "7Xqj1NMV", "professor_verdict": "partial",
  "professor_verdict_label_ko": "부분 이해", "professor_adjust": 1,
  "professor_comment": "가래가 묽어지는 데까지는 좋았어요.", "reviewed_count": 1 }
```
점수는 AI가 매기지 않는다. 서버가 "교수 판정(없으면 AI 제안) × 교수가 정한 배점"을 계산할 뿐이다: 이해함 1.0 · 부분 이해 `partial_percent`/100 · 설명 못함 0, `adjust` 한 칸 = ±0.1(0~1로 자름). 배점은 과제의 지금 기준 값(`criteria[].weight`), 설정은 `PUT /api/assignments/{id}/grading`.

### `POST /api/sessions/{id}/reevaluate` — AI 평가 다시 돌리기
```json
{ "question_id": "7Xqj1NMV", "only_rule_based": true }
```
본문은 선택이다(비우면 모든 질문). `question_id`: 그 질문만, `only_rule_based: true`: `summary_flags`에 `"규칙 기반 평가"`가 있는 질문만. 응답은 `GET /report`와 같은 리포트.
- AI 평가 호출이 실패(한도·시간 초과)하면 그 질문은 낱말 맞추기로 대신 평가되고 `summary_flags`에 **`"규칙 기반 평가"`**가 붙는다. 이 엔드포인트로 그 질문들을 다시 평가한다.
- 답·녹음·교수 판정(`professor_verdict`)·대면 확인 기록·`completed_at`은 그대로다. AI 제안(`verdict`·`summary`·`evidence_quotes`)과 확인 신호는 새 평가로 다시 계산한다.
- 완료 전이면 409 `REPORT_NOT_READY`, 없는 질문이면 404 `QUESTION_NOT_FOUND`.

### `POST /api/sessions/{id}/check` — 3분 대면 확인 기록
```json
{ "status": "scheduled", "note": "금요일 3시 연구실" }
```
응답 `{ "status": "scheduled", "note": "금요일 3시 연구실", "updated_at": "..." }`. `status`: `scheduled | done`. 목록의 `face_check_status`, 리포트의 `face_check`에 반영.

---

## 5-1. 과제(반 전체)

교수가 과제 하나를 만들고 링크(QR) 하나를 반 전체에 보낸다. 학생은 `/a/{id}`에서 이름을 적고 자기 파일을 올린다.

### `Assignment`
```json
{ "id": "Ab12Cd34", "course": "성인간호학실습", "title": "폐렴 환자 사례 간호과정 보고서",
  "instructions": "학생에게 준 안내문", "goals": ["…", "…", "…"],
  "criteria": [
    { "index": 0, "title": "사정 자료를 근거로 간호진단의 우선순위를 설명할 수 있다",
      "levels": { "understood": "사정 자료 두 개 이상을 진단과 연결해 우선순위 이유를 말한다",
                  "partial": "우선순위는 말하지만 근거 자료를 하나만 대거나 연결이 약하다",
                  "not_explained": "교과서 원칙(ABC)만 말하고 이 환자 자료와 잇지 못한다" },
      "blueprint": { "ask": "학생이 1순위로 둔 진단을 짚어, 그 순위를 정한 근거가 된 사정 자료를 묻는다",
                     "lens": "근거", "focus": "table", "avoid": "약물 용량 계산은 묻지 않는다",
                     "fixed_question": null },
      "weight": 100 } ],
  "review_mode": "review",
  "exam_mode": "pc_side_camera", "mode": "demo", "created_at": "2026-11-26T01:00:00Z",
  "sample_id": "nursing-care", "join_path": "/a/Ab12Cd34",
  "accepts": ["pdf", "hwp", "hwpx", "docx", "pptx", "image", "github"],
  "stats": { "students": 24, "completed": 22, "reviewed": 3, "needs_check": 3 },
  "grading": { "partial_percent": 50, "cuts": { "A": 80, "B": 50 }, "max_score": 100 } }
```
- `stats.reviewed`: 교수가 한 질문이라도 판정한 학생 수, `needs_check`: 대면 확인 권장 학생 수, `awaiting_review`: 검수 대기 학생 수. 통계·목록·지도에서 미리 보기 세션은 빠진다.
- `goals`는 `criteria[].title` 목록(하위 호환).
- `grading`: 채점 설정. `partial_percent`(부분 이해가 받는 배점 비율 %, 기본 50), `cuts`(등급 경계 백분율 — `A` 이상 A, `B` 이상 B, 그 밑 C. 기본 80·50), `max_score`(기준 `weight` 합). `PUT /api/assignments/{id}/grading`으로만 바꾼다(`POST`·`PUT /api/assignments` 본문은 받지 않는다). 이 필드가 없던 때 저장된 과제는 기본값으로 읽힌다.
- `results`: 학생에게 결과 보내기 — `{ "released": false, "released_at": null, "ready": 3, "show": { "comment": true, "answers": true, "review_points": true, "score": false } }`(`ready`: 응시가 끝났고 모든 질문에 교수 판단이 있는 학생 수, 미리 보기 제외). `PUT /api/assignments/{id}/results`로만 바꾼다(§5-4). 이 필드가 없던 때 저장된 과제는 공개 전(기본값)으로 읽힌다.
- `recording`: 응시를 어떻게 남길지. 위 예시에는 줄였지만 모든 `Assignment` 응답에 있다(기본값 `{ "mode": "evidence", "sources": [], "retention_days": 30 }`).

#### `recording`(응시 녹화 방식)
```json
{ "mode": "full", "sources": ["camera", "screen"], "retention_days": 30 }
```
| 필드 | 값 |
|---|---|
| `mode` | `evidence`(기본): 지금까지처럼 근거 사진 몇 장 — 새로 저장하는 것이 없다. `full`: 응시 전체를 영상으로 남긴다(학생이 동의한 뒤에만, §5-2) |
| `sources` | `full`일 때 녹화할 대상(하나 이상). `camera`(정면 카메라 + 마이크)는 모든 `exam_mode`에서, `screen`(공유 화면)은 화면을 공유하는 `pc_side_camera`에서만. `evidence`면 무시하고 `[]`로 돌려준다. 응답은 늘 `camera` → `screen` 순서 |
| `retention_days` | 1~180, 기본 30. 마지막 조각을 받은 때부터 이 날 수가 지나면 서버가 녹화를 지운다 |

맞지 않는 값은 다른 입력 오류처럼 422 `VALIDATION_ERROR`이고 `errors[].loc`가 자리를 알려 준다 — `full`인데 `sources`가 비었거나 `screen`을 쓸 수 없는 `exam_mode`면 `["body","recording","sources"]`, 날 수가 범위를 벗어나면 `["body","recording","retention_days"]`. 이 필드가 없던 때 저장된 과제는 기본값(`evidence`)으로 읽힌다.

#### `Criterion`(루브릭 기준 = 질문 하나)
| 필드 | 값 |
|---|---|
| `index` | 0부터(요청에서는 생략 가능, 보낸 순서로 다시 매김) |
| `title` | 1~120자 |
| `weight` | 배점 1~100(정수). 요청에서는 선택 — **모든 기준에 적거나 모두 비운다**. 모두 비우면 100을 고르게 나눈다(나머지는 앞 기준부터 1씩: 3개 → 34·33·33, 4개 → 25×4). 일부만 적었거나 범위 밖이면 422 `INVALID_ASSIGNMENT`(`"배점은 모든 기준에 적거나 모두 비워 주세요."`). `goals`만 보낸 과제·루브릭 초안·배점이 생기기 전 저장된 과제도 같은 규칙으로 채워진다. 응답에는 늘 있다 |
| `levels.understood` · `.partial` · `.not_explained` | 수준 문장(각 300자 이내, 빈 문자열 가능 → 평가기는 일반 기준) |
| `blueprint.ask` | 무엇을 묻는지(300자 이내) |
| `blueprint.lens` | `근거`·`과정`·`바꿔 보기`·`연결`·`대안` \| `null`(AI가 고름) |
| `blueprint.focus` | `any`·`table`·`figure`·`text`·`handwriting`·`code` — 어디를 짚을지 |
| `blueprint.avoid` | 묻지 않을 것(빈 문자열 가능) |
| `blueprint.fixed_question` | 문자열이면 모든 학생에게 이 문장 그대로(학생 과제의 값으로 바꾸지 않음), AI는 `focus`에 맞는 곳만 고른다. `null`이면 AI가 학생마다 문장을 쓴다 |

### `POST /api/assignments` → 201 `Assignment`
```json
{ "course": "성인간호학실습", "title": "…", "instructions": "…", "goals": ["…", "…"],
  "exam_mode": "voice_only", "mode": "demo", "sample_id": null }
```
본문에 `criteria`(위 모양, 1~4개), `review_mode: "auto" | "review"`(기본 `auto`), `recording`(위 모양, 빼면 `evidence`)을 더 받는다. 예전처럼 `goals`(1~4개, 각 120자 이내)만 보내면 goal마다 수준·출제 틀이 빈 기준을 만든다(둘 다 보내면 `criteria`). 개수·글자 수가 맞지 않으면 422 `INVALID_ASSIGNMENT`. `mode` 기본 `live`. `sample_id`는 시연 과제에서 만들었을 때(체험 모드 대본을 쓴다).

### `PUT /api/assignments/{id}` → `Assignment`
`{ "course", "title", "instructions", "criteria": [ … 1~4개 ], "exam_mode", "review_mode", "recording" }`. 이미 만든 세션은 그대로(질문이 기준 사본을 들고 있다), 새 세션부터 적용. `mode`·`sample_id`는 바꾸지 않는다.
`recording`을 빼면 지금 녹화 설정을 그대로 둔다(끄려면 `{ "mode": "evidence" }`를 보낸다). 그대로 둔 설정이 새 `exam_mode`와 맞지 않으면(화면 녹화인데 화면 공유가 없는 방식) 422 `INVALID_ASSIGNMENT`. 녹화 방식은 세션이 사본을 들지 않는다 — 바꾸면 진행 중인 응시에도 바로 적용된다(끄면 그 뒤의 조각은 409 `RECORDING_NOT_ENABLED`).
배점(`criteria[].weight`)도 세션이 사본을 들지 않는다 — 점수는 늘 과제의 지금 기준 배점으로 계산하므로 고치면 모든 학생 점수가 따라 바뀐다. 채점 설정(`grading`)은 이 요청으로 바뀌지 않는다.

### `PUT /api/assignments/{id}/grading` → `Assignment` — 채점 설정
```json
{ "partial_percent": 50, "cuts": { "A": 80, "B": 50 } }
```
둘 다 선택이고 뺀 것(`cuts` 안의 `A`·`B` 하나만 보내도 된다)은 그대로 둔다. 응답은 바뀐 `Assignment`(`grading`에 반영).
- `partial_percent`: 1~99. `cuts`: `0 < B < A ≤ 100`. 맞지 않으면 422 `INVALID_ASSIGNMENT`. 없는 과제는 404 `ASSIGNMENT_NOT_FOUND`.
- 점수는 저장하지 않고 조회할 때마다 계산한다 — 설정을 바꾸면 모든 학생에게 바로 적용된다.

### `POST /api/assignments/rubric-draft` — 루브릭 초안
`{ "instructions": "…", "rubric_text": "기준 | 상 | 중 | 하\n…" | null, "mode": "demo" }` → `{ "criteria": [Criterion × 1~4] }`.
- `rubric_text`가 있으면 교수가 붙여 넣은 루브릭(표 한 줄 `기준 | 이해함 | 부분 | 설명 못함`, 탭 구분, 또는 기준 줄 + `상:`·`중:`·`하:` 줄)을 기준·수준으로 나눈다. 없으면 안내문에서 초안.
- 기준마다 `weight`는 늘 고르게 나눈 값(2개 → 50·50, 3개 → 34·33·33)이다. 교수가 고쳐서 저장한다.
- 출제 틀 초안(`ask`·`lens`·`focus`, live는 `avoid`도)을 함께 채운다. `fixed_question`은 항상 `null`. live는 Claude(실패하면 규칙), demo는 규칙 기반. 안내문과 루브릭이 모두 비면 422.

### `POST /api/assignments/{id}/preview` → 201 `Session` — 미리 보기
multipart: `file` | `sample_id` 중 정확히 하나. 학생 이름 `"미리 보기"`, `preview: true`인 세션을 만든다(검수 후 응시 과제여도 바로 `in_progress`, 질문이 보인다). 목록(`GET /api/sessions`)·지도·통계·검수 묶음에서 빠진다. 쪽 그림·본문은 `/api/sessions/{id}/submission`, `/pages/{n}.png`를 그대로 쓰고, 질문 손보기는 §4 `regenerate`·`PATCH`.
미리 보기 세션 ID는 교수만 받는다.

### `POST /api/assignments/goals` — "확인하고 싶은 것" 초안
`{ "instructions": "…", "mode": "demo" }` → `{ "goals": ["오차의 원인을 분석한 과정을 자기 말로 설명할 수 있다", "…"] }`(2~4개). `demo`는 규칙 기반(안내문의 설명·분석·근거·비교·평가·계획·계산 동사와 그 목적어), `live`는 Claude(실패하면 규칙 기반).

### `GET /api/assignments` → `Assignment[]`(최신순) · `GET /api/assignments/{id}` → `Assignment`

### `GET /api/assignments/{id}/public` → 학생 참여용 과제

교수 토큰 없이 조회한다. 학생 참여 화면(`/a/{id}`)은 이 엔드포인트를 쓴다. 응답 필드는 `id`, `course`, `title`, `instructions`, `exam_mode`, `mode`, `accepts`, `join_path`, `review_mode`, `sample_id`, `question_count`, `recording`뿐이다. 루브릭 기준·수준 문장·출제 틀(`ask`, `avoid`, `fixed_question` 등)과 통계는 포함되지 않는다. 없는 과제는 404 `ASSIGNMENT_NOT_FOUND`.

```json
{ "id": "Ab12Cd34", "course": "성인간호학실습", "title": "폐렴 환자 사례 간호과정 보고서",
  "instructions": "…", "exam_mode": "voice_only", "mode": "demo",
  "accepts": ["pdf", "hwp", "hwpx", "docx", "pptx", "image", "github"],
  "join_path": "/a/Ab12Cd34", "review_mode": "review",
  "sample_id": "nursing-care", "question_count": 3,
  "recording": { "mode": "evidence", "sources": [], "retention_days": 30 } }
```
- `recording`: 녹화 방식(위 `recording`). `full`이면 참여 화면에서 파일을 올리기 전에 "응시가 녹화된다"는 것을 알린다.
- `sample_id`: 시연 과제에서 만든 과제면 그 id(참여 화면의 "시연 과제로 내기"용), 아니면 `null`.
- `question_count`: 학생이 받을 질문 수 = 루브릭 기준 수(1~4). 기준의 내용은 싣지 않는다.

### `POST /api/assignments/{id}/submissions` → 201 `Session`
헤더 `Idempotency-Key`와 쿼리 `?async=1`(→ 202)을 쓸 수 있다(§4 "멱등 키와 비동기 시작").
multipart: `student_name`(필수) + `file` | `sample_id` | `github_url` 중 **정확히 하나**, 선택 `scenario`(`honest`|`relayed`, 과제가 demo일 때만). 파일 규칙은 §4 multipart와 같다. 응답은 `POST /api/sessions`와 같은 모양(`assignment_id` 채워짐). 질문은 루브릭 기준마다 하나(출제 틀의 `ask`·`lens`·`focus`·`avoid`·`fixed_question`을 따른다)이고, 기준이 없으면 goals를 겨냥한다. 시험 방식·AI 모드는 과제를 따른다. `review_mode: "review"`면 응답 `status`가 `awaiting_review`이고 `questions: []`.

**demo 과제(시연 과제 포함)에 응시한 사람의 답은 실제로 다룬다**(서버에 실제 AI가 있을 때 — `/api/health`의 `demo_answers: "live"`). 질문은 대본의 검수된 질문 그대로라 응답이 바로 오고(질문 생성 호출 없음), 응답의 `answers`가 `"live"`, `scenario`는 `null`, `typed_answers_allowed`는 실제 시험의 값이다. `scenario`를 `honest`("직접 설명")로 보내거나 비워도 같다. **`scenario: "relayed"`("화면 보고 읽기")를 고르거나 이름에 `(시연-낭독)`이 있으면 일부러 고른 흉내이므로 대본으로 돈다**(`answers: "scripted"`, 녹음을 받아쓰지 않고 준비된 낭독 답을 쓴다). 교수의 미리 보기(`POST …/preview`)도 같은 규칙이다. 자세히는 §4 "질문의 출처와 답 처리 방식".

### `GET /api/assignments/{id}/review` — 검수 묶음(검수 대기 세션만)
```json
{ "assignment_id": "Ab12Cd34", "waiting": 5,
  "groups": [ { "criterion": 0, "title": "사정 자료를 근거로 …", "ask": "학생이 1순위로 둔 진단을 짚어 …",
    "items": [ { "session_id": "…", "student_name": "오지후", "question_id": "…",
                 "prompt": "표 3에서 … 항생제의 하루 용량을 … 계산 과정을 말해 주세요.",
                 "anchor": { "kind": "region", "...": "…" }, "lens": "근거",
                 "edits": [], "flags": ["틀에서 벗어남: '용량 계산'을(를) 물음"],
                 "evidence": ["항생제 | 1회 1g | 8시간마다"], "approved": false } ] } ] }
```
`evidence`와 `edits`는 §4 질문의 필드와 같다(각각 확인된 원문 인용과 수정 기록; 기본 빈 배열).
기준(과제의 현재 기준) 순서대로, 그 안에서 `flags`가 있는 항목이 앞, 나머지는 응시 순서. 문장 고치기·다시 만들기는 §4 `PATCH`·`regenerate`(같은 `session_id`·`question_id`).

### `POST /api/assignments/{id}/review/approve` → `{ "opened": n }`
`{ "session_ids": ["…"] }` 또는 본문 없음/`null`(검수 대기 전부). 열린 세션은 `in_progress`가 되고 학생 화면에 질문이 나온다. 이미 열렸거나 다른 과제의 세션 id는 건너뛴다.

### `GET /api/assignments/{id}/map` — 반 전체 이해도 지도
```json
{ "assignment_id": "Ab12Cd34",
  "goals": [
    { "index": 0, "text": "사정 자료를 근거로 간호진단의 우선순위를 설명할 수 있다", "asked": 24,
      "counts": { "understood": 16, "partial": 4, "not_explained": 2, "pending": 2 },
      "entries": [ { "session_id": "…", "student_name": "박서윤", "question_id": "…",
                     "verdict": "understood", "by_professor": false,
                     "label": "2쪽 표 3 · 간호진단 우선순위", "region_kind": "table",
                     "page": 2, "box": [0.1, 0.1009, 0.9095, 0.2955] } ] } ],
  "students": [
    { "session_id": "…", "student_name": "박서윤", "status": "completed", "needs_check": false,
      "sheets": [ { "page": 1, "aspect": 1.4143, "thumb_url": "/api/sessions/…/pages/1.png?w=360" } ],
      "marks": [ { "question_id": "…", "goal_index": 0, "page": 2, "box": [ … ], "tone": "understood" } ] } ] }
```
- `verdict`·`tone`: 교수 판정이 있으면 그것(`by_professor: true`), 없으면 AI 제안. 끝나지 않은 세션의 질문은 `pending`.
- `asked`: 그 goal을 겨냥한 질문 수(응시 중 포함). 학생은 응시 순서대로.
- `entries[].page`·`marks[].page`는 **1부터**(쪽 번호 그대로). 목록 윤곽 `paper.marks[].page`(0부터)와 다르다. 코드 과제는 `page`·`box`·`region_kind`가 `null`.

## 5-3. 채점·한눈에·기준별 답

교수가 학생을 한 명씩 열지 않고 과제 하나를 한 화면에서 보고 판단하는 길이다. 모두 교수 전용(§0-1)이고, 기준 번호(`index`·`criterion`)는 **0부터**다.

- **AI는 채점하지 않는다.** 점수는 "교수 판정(없으면 AI 제안) × 교수가 정한 배점"을 서버가 더한 값이다(셈은 §5 `judgment` 끝, 설정은 `PUT /api/assignments/{id}/grading`). 배점은 늘 과제의 **지금** 기준 값이다. `final: false`면 교수 판정이 아직 다 끝나지 않아 AI 제안이 섞인 점수다.
- 응시가 끝난 학생만 점수·판정 집계에 들어간다(미리 보기는 어디에도 없다). 새 AI 호출은 없다 — 이미 있는 평가 결과(`summary`·`evidence_quotes`·`concepts_missing`·`summary_flags`)와 확인 신호만 쓴다.
- 없는 과제는 404 `ASSIGNMENT_NOT_FOUND`.

### `GET /api/assignments/{id}/grades` — 성적표
```json
{ "assignment_id": "CyTkixno", "max_score": 100, "partial_percent": 50, "cuts": { "A": 80, "B": 50 },
  "criteria": [ { "index": 0, "title": "사정 자료를 근거로 간호진단의 우선순위를 설명할 수 있다", "weight": 34 },
                { "index": 1, "title": "간호중재가 왜 효과가 있는지 몸속 기전으로 설명할 수 있다", "weight": 33 },
                { "index": 2, "title": "평가 결과를 보고 간호계획을 어떻게 고칠지 판단할 수 있다", "weight": 33 } ],
  "summary": { "count": 22, "mean": 58.6, "median": 58.8, "grades": { "A": 6, "B": 10, "C": 6 }, "final": 0 },
  "students": [
    { "session_id": "4NMeGE2m", "student_name": "권태윤", "score": 83.5, "percent": 83.5, "rank": 4, "grade": "A",
      "final": false, "needs_check": false,
      "answers": [ { "criterion": 0, "question_id": "TYYwkTAs", "verdict": "understood", "ai_verdict": "understood",
                     "by_professor": false, "adjust": 0, "weight": 34, "points": 34.0 },
                   { "criterion": 1, "question_id": "TvTceWzE", "verdict": "partial", "ai_verdict": "partial",
                     "by_professor": false, "adjust": 0, "weight": 33, "points": 16.5 } ] } ] }
```
- `students`: 응시가 끝난 학생만, 등수 → 이름 순. 같은 점수는 같은 등수(1·1·3). `answers`는 기준 순서이고 `verdict`는 교수 판정이 있으면 그것(`by_professor: true`), 없으면 AI 제안(`ai_verdict`와 같다). `adjust`는 교수 판정이 없으면 0.
- `summary`: `count` 끝난 학생 수, `mean`·`median` 점수(소수 첫째 자리), `grades` 등급별 수, `final` 교수 판단이 다 끝난 학생 수. 끝난 학생이 없으면 `count: 0`, `mean`·`median`은 `null`, `students: []`.

### `GET /api/assignments/{id}/grades.csv` — 성적표 내려받기
`Content-Type: text/csv; charset=utf-8`(엑셀에서 한글이 깨지지 않게 UTF-8 BOM), `Content-Disposition: attachment; filename="grades-<id>.csv"; filename*=UTF-8''<과제 제목> 성적표.csv`.
```
순위,이름,기준 1(34점),기준 2(33점),기준 3(33점),점수,등급,판단
1,김도현,34,33,33,100,A,AI 제안 포함
4,권태윤,34,16.5,33,83.5,A,AI 제안 포함
```
- 줄 순서는 JSON 성적표와 같다. 기준 열은 1부터 센 이름(`기준 1` = `index` 0)과 지금 배점, 값은 그 기준의 점수(질문이 여럿이면 평균). `판단`은 `교수 판단 끝` | `AI 제안 포함`. LMS에 그대로 올릴 수 있게 확인 신호는 넣지 않는다.
- 내려받기 링크는 헤더를 실을 수 없으니, 교수 토큰을 켠 서버에서는 주소에 `?professor_token=`을 붙여도 된다(녹화 영상 `media`와 같은 방식, §0-1).

### `GET /api/assignments/{id}/overview` — 과제 한눈에
학생 수만큼 리포트를 부르지 않고 과제 화면을 한 번에 그린다.
```json
{ "assignment_id": "CyTkixno",
  "counts": { "students": 29, "completed": 22, "in_progress": 2, "awaiting_review": 5, "reviewed": 3, "needs_check": 3 },
  "grading": { "max_score": 100, "partial_percent": 50, "cuts": { "A": 80, "B": 50 },
               "summary": { "count": 22, "mean": 58.6, "median": 58.8, "grades": { "A": 6, "B": 10, "C": 6 }, "final": 0 } },
  "attention": { "answers": 66, "look": 21,
    "reasons": [ { "code": "signals", "label_ko": "확인 신호가 있는 답", "count": 8 },
                 { "code": "between_levels", "label_ko": "두 수준 사이에 걸친 답", "count": 13 } ],
    "first": { "session_id": "Ihnp3ayB", "question_id": "AXKa0WHQ" } },
  "criteria": [
    { "index": 1, "title": "간호중재가 왜 효과가 있는지 몸속 기전으로 설명할 수 있다", "weight": 33,
      "asked": 22, "judged": 1, "counts": { "understood": 5, "partial": 7, "not_explained": 10 },
      "follow_up_drop": 0,
      "stuck": [ { "concept": "수분을 늘리기 전 확인", "count": 15, "session_ids": ["o0i4IcxV", "Ihnp3ayB", "…"] },
                 { "concept": "분비물 점도 감소", "count": 10, "session_ids": ["…"] } ] } ],
  "students": [
    { "session_id": "QNzYzQTo", "student_name": "최도윤", "status": "completed", "needs_check": true,
      "score": 16.5, "percent": 16.5, "rank": 21, "grade": "C", "final": false,
      "answers": [ { "criterion": 0, "question_id": "by2iBvBB", "verdict": "not_explained", "ai_verdict": "partial",
                     "by_professor": true, "adjust": 0, "look": null },
                   { "criterion": 1, "question_id": "TtLl8Pqn", "verdict": "partial", "ai_verdict": "partial",
                     "by_professor": false, "adjust": 0,
                     "look": { "code": "signals", "label_ko": "확인 신호가 있어요" } } ],
      "said": { "criterion": 0, "question_id": "by2iBvBB", "verdict": "not_explained",
                "summary": "우선순위 원칙을 보고서 문장 그대로 정확히 말함, 산소를 올리면 되지 않느냐는 물음에는 같은 말만 되풀이함",
                "quote": "표시한 표에서 SpO2가 91%까지 떨어져 있었는데도 …" } },
    { "session_id": "qMHzygmZ", "student_name": "차서진", "status": "awaiting_review", "needs_check": false,
      "score": null, "percent": null, "rank": null, "grade": null, "final": null, "answers": [], "said": null } ] }
```
- `counts`: 미리 보기를 뺀 응시 수. `in_progress`·`awaiting_review`는 응시 중·검수 대기, `reviewed`는 교수가 한 질문이라도 판정한 학생, `needs_check`는 대면 확인 권장.
- `grading`: 과제의 채점 설정과 성적표의 `summary`(위 `grades`와 같다).
- `students`: 응시가 끝난 학생이 등수 → 이름 순으로 먼저, 그 뒤에 응시 중·검수 대기(응시 순서). 끝나지 않은 학생은 점수 필드·`said`가 `null`, `answers: []`.
- `students[].answers[].look` — **직접 볼 답**. 교수 판정이 아직 없는 답 가운데 위에서부터 먼저 맞는 것 하나, 나머지와 교수 판정이 있는 답은 `null`:
  1. `signals` "확인 신호가 있어요": 그 응시가 대면 확인 권장이고 이 답에 확인 신호(`rerecorded` 제외)가 있음
  2. `rule_based` "AI 평가를 다시 확인해야 해요": 그 답의 `summary_flags`(§5 리포트)가 비어 있지 않음
  3. `between_levels` "두 수준 사이에 걸쳐 있어요": AI 제안이 부분 이해
- `students[].said`: 그 학생의 **가장 약했던 답** 하나 — 판정이 낮은 것(설명 못함 → 부분 이해 → 이해함) → 배점이 큰 것 → 앞 기준 순. `summary`는 평가 요약 그대로, `quote`는 그 답의 `evidence_quotes` 첫 구절(없으면 `null`).
- `attention`: `answers` 응시가 끝난 학생의 (기준을 겨냥한) 답 수, `look` 그 가운데 직접 볼 답 수, `reasons` 이유별 수(`signals` → `rule_based` → `between_levels` 순서, 0개인 이유는 뺀다. `label_ko`는 묶음 이름: "확인 신호가 있는 답" · "AI 평가를 다시 확인할 답" · "두 수준 사이에 걸친 답"), `first` 직접 볼 첫 답(등수 순 → 기준 순, 없으면 `null`).
- `criteria[]`(과제의 기준 순서): `asked` 끝난 학생에게서 그 기준을 겨냥한 답 수, `judged` 그 가운데 교수 판정이 있는 수, `counts` 판정 분포(교수 판정 우선), `follow_up_drop` 확인 신호 `followup_drop`(꼬리질문에서 설명이 급격히 줄어듦)이 난 답 수.
- `criteria[].stuck` — **자주 막힌 곳**: 그 기준의 답들의 `concepts_missing`(물었는데 설명하지 못한 것만 든 필드)에서 **글자가 같은** 개념만 센다(AI로 묶지 않는다). 한 학생은 한 번, 2명 이상인 것만, 많은 순(같으면 가나다 순)으로 3개. `session_ids`는 그 학생들.

### `GET /api/assignments/{id}/criteria/{index}/answers` — 기준 하나에 대한 반 전체의 답
```json
{ "assignment_id": "CyTkixno",
  "criterion": { "index": 1, "title": "간호중재가 왜 효과가 있는지 몸속 기전으로 설명할 수 있다", "weight": 33,
                 "levels": { "understood": "중재에서 증상 호전까지를 몸속 변화의 순서로 이어 말한다",
                             "partial": "효과는 말하지만 기전의 중간 단계가 빠지거나 뒤섞인다",
                             "not_explained": "'도움이 된다'는 결론만 말하고 기전을 설명하지 못한다" },
                 "ask": "학생이 계획한 중재 하나를 짚어, 그것이 증상을 줄이는 몸속 과정을 순서대로 묻는다",
                 "fixed_question": null },
  "counts": { "understood": 5, "partial": 7, "not_explained": 10 }, "judged": 1, "total": 22,
  "answers": [
    { "session_id": "uVGJeBVn", "student_name": "강지우", "question_id": "EkkDv3Wo",
      "question": "표시한 표에서 수분 섭취를 하루 2,000 mL 이상으로 늘리도록 계획하셨는데요, …",
      "verdict": "partial", "ai_verdict": "partial", "by_professor": false, "adjust": 0, "comment": "",
      "summary": "물이 가래를 묽게 한다는 점은 설명함, 섬모 운동으로 배출되는 과정과 수분을 늘리기 전 확인할 것은 빠짐",
      "quote": "물을 많이 마시면 가래가 묽어지니까요.",
      "concepts_explained": ["분비물 점도 감소", "섬모·기침으로 배출"], "concepts_missing": ["수분을 늘리기 전 확인"],
      "look": { "code": "between_levels", "label_ko": "두 수준 사이에 걸쳐 있어요" },
      "needs_check": false, "audio_url": "/api/sessions/uVGJeBVn/questions/EkkDv3Wo/turns/EkkDv3Wo-t1/audio?attempt=1",
      "duration_sec": 30.0 } ] }
```
- `criterion`: 과제의 지금 기준(수준 문장·출제 틀의 `ask`·`fixed_question`). 없는 기준 번호(범위 밖·음수)는 404 **`CRITERION_NOT_FOUND`**, 숫자가 아니면 422 `VALIDATION_ERROR`.
- `answers`: 응시가 끝난 학생만. 순서는 판정(이해함 → 부분 이해 → 설명 못함) → `adjust` 큰 것 → 이름. `verdict`·`adjust`·`look`은 한눈에와 같은 규칙, `ai_verdict`는 AI 제안, `comment`는 교수의 한마디(`professor_comment`), `summary`·`quote`·`concepts_*`는 평가 결과 그대로(`quote`는 `evidence_quotes` 첫 구절, 없으면 `null`).
- `audio_url`: 본 답 가운데 평가에 쓰인 시도(§5 리포트의 `is_counted`)의 녹음 — 리포트의 `answer_audio_url`과 같은 주소. 타이핑 답변·녹음이 없으면 `null`. `duration_sec`은 그 시도의 길이.
- `total`은 `answers` 수, `judged`는 그 가운데 교수 판정이 있는 수.

### `PUT /api/assignments/{id}/judgments` — 여러 답을 한 번에 판단
```json
{ "items": [ { "session_id": "uVGJeBVn", "question_id": "EkkDv3Wo", "verdict": "partial", "adjust": 1 },
             { "session_id": "qMHzygmZ", "question_id": "Wq3bX9aL", "verdict": "not_explained",
               "comment": "기전을 순서대로 다시 말해 보세요." } ] }
```
→ `{ "updated": 1, "skipped": [ { "session_id": "qMHzygmZ", "question_id": "Wq3bX9aL", "reason": "REPORT_NOT_READY" } ] }`
- 항목 하나는 §5 `PUT …/judgment` 본문과 같다(`verdict`가 `null`이면 판정·조정·한마디를 지움, `adjust`·`comment`는 선택). 화면의 "N명 이대로 확정"이 쓰는 길이다 — **무엇을 확정할지는 화면이 교수에게 보여 준 뒤 보내고**, 서버는 보낸 것만 저장한다(AI 제안을 서버가 알아서 확정하지 않는다).
- 최대 200개(넘으면 422 `VALIDATION_ERROR`). `adjust`가 -1·0·1이 아니거나 한마디가 300자를 넘는 항목이 하나라도 있으면 422 `VALIDATION_ERROR`이고 **아무것도 저장하지 않는다**.
- 저장하지 못한 항목은 전체를 실패시키지 않고 건너뛰어 `skipped`에 이유를 돌려준다: `SESSION_NOT_FOUND`(없는 응시) · `NOT_IN_ASSIGNMENT`(이 과제의 응시가 아니거나 미리 보기) · `REPORT_NOT_READY`(응시가 끝나지 않음) · `QUESTION_NOT_FOUND`(그 응시에 없는 질문). `updated`는 저장한 항목 수.
- 같은 응시의 여러 항목은 한 번에 저장된다. 결과는 바로 `overview`·`grades`·리포트에 반영된다.

## 5-2. 응시 녹화(과제에서 켰을 때만)

기본은 지금까지처럼 **근거 사진 몇 장**이다(`recording.mode: "evidence"` — 이 절의 것은 아무것도 저장하지 않는다). 교수가 과제에서 전체 녹화(`"full"`, §5-1 `recording`)를 켜면 학생의 브라우저가 카메라(+마이크)와, 정했다면 공유 화면을 `MediaRecorder`로 녹화해 조각으로 올리고, 교수는 리포트에서 질문·꼬리질문·확인 신호가 표시된 영상을 본다.

| 무엇이 저장되나 | 대상(`camera`·`screen`)마다 영상 파일 하나와 작은 기록(동의 시각, 조각 순서, 상태). 다시 인코딩하지 않는다 |
|---|---|
| 언제 저장되나 | 과제가 `full`이고 **학생이 동의한 뒤에만**. 동의 전의 조각은 409로 거절한다 |
| 누가 보나 | **교수만**(교수 토큰). 학생 응답에는 영상도 표시도 나가지 않는다. AI는 녹화를 보지 않는다 — 교수가 직접 보고 판단한다 |
| 언제 지워지나 | 마지막 조각을 받은 때부터 `retention_days`일 뒤(`retention_until`) 서버가 지운다(켤 때, 그리고 요청이 올 때 한 시간에 한 번). 교수가 `DELETE`로 먼저 지울 수 있다. 응시(세션)가 사라진 녹화도 켤 때 지운다 |
| 어디에 | `SEOLMYEONG_DATA_DIR/recordings/<세션>/<대상>.webm\|mp4` + `meta.json`. 파일 이름은 서버가 정한다 |

화면이 할 일(순서): ① 참여 화면에서 `public.recording.mode == "full"`이면 녹화한다는 것을 알린다 → ② 세션의 `recording.mode == "full"`이고 `recording_consent_at == null`이면 안내를 보여 주고 동의를 받는다(`consent`) → ③ `recording.sources`마다 녹화기를 시작해 조각을 올린다(`chunks`) → ④ 응시를 끝내면(`complete` 앞이든 뒤든) 녹화기를 멈추고 남은 조각을 올린 뒤 `finish`.

### `POST /api/sessions/{id}/recordings/consent` — 학생 동의
`{ "agreed": true }` → 200 `{ "recording_consent_at": "2026-11-26T10:43:27.307497Z" }`. 다시 보내도 처음 시각이 그대로 온다(멱등). `agreed`가 `true`가 아니면 422. 전체 녹화 과제가 아니면 409 `RECORDING_NOT_ENABLED`. 비동기 시작으로 아직 질문을 만드는 중(`status: "generating"`)에도 받는다.

### `POST /api/sessions/{id}/recordings/{source}/chunks?seq=&started_at_ms=` — 조각 올리기
`source`는 `camera` | `screen`. **본문은 조각의 바이트 그대로**(multipart 아님).

`Content-Type`은 `blob.type`을 그대로 보내면 된다. `video/webm;codecs=vp9,opus`처럼 코덱이 붙은 값, `video/mp4`(Safari), 빈 값, 헤더 없음, `application/octet-stream`을 모두 받는다. 매개변수(`;codecs=…`)는 무시하고 **첫 조각의 값으로 그 녹화의 `mime`을 정한다** — 빈 값이면 조각의 앞머리(WebM의 EBML 머리, MP4의 `ftyp`)로 가린다. 그 뒤 조각의 값은 보지 않는다(WebM 녹화에 `video/mp4`라고 적힌 조각이 올 때만 415).

| 쿼리 | 값 |
|---|---|
| `seq` | **대상마다 0부터 차례로**. 녹화기가 바뀌어도(새로 고침·화면 공유 다시 잡기) 번호는 이어진다 |
| `started_at_ms` | 녹화기를 시작한 시각(`Date.now()`, `MediaRecorder.start()`를 부른 순간). **녹화기의 첫 조각에 보낸다** — 표시(마커)를 영상 위에 놓는 기준이다. 보내지 않아도 받지만 서버가 어림한다: 그 조각이 오기 시작한 때로 두었다가, 정리가 끝나 길이를 알면 "마지막 조각을 받은 때 − 영상 길이"로 고친다(조각을 늦게 올리면 그만큼 표시가 어긋난다) |

→ 201 `{ "source": "camera", "next_seq": 1, "received_bytes": 225619 }`. `next_seq`는 다음에 보낼 번호(200·201 모두에 늘 있다), `received_bytes`는 그 조각까지 이 대상으로 받은 바이트 수.

| 응답 | 언제 | 화면이 할 일 |
|---|---|---|
| 200(본문은 201 때와 같음) | 이미 받은 `seq`가 **저장된 것과 같은 바이트로**(길이와 지문을 견준다) 다시 옴. 붙이지 않는다 | 다음 조각으로 넘어간다 |
| 409 `RECORDING_OUT_OF_ORDER` + `expected_seq` | 번호를 건너뜀, 또는 이미 받은 `seq`에 **다른 내용**이 옴(새로 고침 뒤 새 녹화기가 0번부터 다시 보낸 경우 — 조용히 버리지 않는다) | **같은 조각을** `seq=expected_seq`로 다시 보낸다 |
| 409 `RECORDING_CONSENT_REQUIRED` | 동의 전 | 동의 화면으로 |
| 409 `RECORDING_NOT_ENABLED` | 전체 녹화 과제가 아니거나 `sources`에 없는 대상 | 녹화를 멈춘다 |
| 409 `RECORDING_CLOSED` | `finish`로(또는 서버가 스스로) 마무리한 녹화에 조각이 옴 | 더 보내지 않는다 |
| 413 `RECORDING_TOO_LARGE` | 조각 하나 8MB, 응시 하나 400MB, 서버 전체 20GB 한도 초과 | 녹화를 멈추고 응시는 계속한다(`finish`는 보낸다) |
| 415 `RECORDING_UNSUPPORTED_TYPE` | 첫 조각이 `video/webm`·`video/mp4`·빈 값이 아님(예: `image/png`), 또는 같은 녹화에 다른 형식 | — |

- **새로 고침 뒤**: 새 녹화기의 첫 조각을 `seq=0`(+새 `started_at_ms`)으로 보내면, 저장된 0번과 내용이 다르므로 409 `RECORDING_OUT_OF_ORDER`와 `expected_seq`(지금까지 받은 조각 수)가 온다. 같은 조각을 그 번호로 다시 보내면 201이다. 다시 보낼 때 `started_at_ms`를 붙이지 않아도 된다 — 서버가 돌려보낸 0번 요청에 붙어 있던 값을 그 구간의 시작 시각으로 쓴다.
- **새 녹화기의 조각은 새 구간으로 따로 받는다**: 녹화기가 처음 내놓는 조각은 새 영상 머리(WebM의 EBML, MP4의 `ftyp`)로 시작해서 앞 조각 뒤에 그대로 붙이면 파일이 깨진다. 서버는 `seq>0`인 조각이 ① 영상 머리로 시작하거나 ② 지금 구간과 다른 `started_at_ms`가 붙어 오면 새 구간을 연다(같은 화면에서 화면 공유를 다시 잡아 녹화기만 바뀐 경우도 ①로 안다). 마무리할 때 ffmpeg로 구간들을 **한 파일로 잇는다** — `items[]`는 대상마다 하나 그대로이고, `source_offset_ms`는 이은 파일 안의 위치다(구간 사이에 녹화가 끊긴 시간은 파일에 없으므로 그만큼 당겨진다).
  - **잇는 방식**: 구간마다 트랙을 종류로 골라(영상 1개 → 소리 1개) 같은 순서로 맞춘 뒤 다시 인코딩 없이(스트림 복사) 잇는다 — 녹화기마다 영상·소리 트랙의 순서가 다를 수 있다. 구간들의 코덱·해상도·트랙 구성이 다르면(브라우저가 바뀌어 VP9 ↔ VP8·WebM ↔ MP4, 카메라 해상도가 바뀜, 소리가 한쪽 구간에만 있음) 복사로 이으면 깨지므로 **그때만 다시 인코딩한다**(WebM은 VP9+Opus, MP4는 H.264+AAC, 크기는 첫 구간에 맞추고 소리가 없던 구간은 무음으로 채운다). 다시 인코딩은 영상 길이에 비례해 걸린다(개발 기기의 도커 이미지에서 7분 영상에 약 10초) — 그동안 `status`는 `processing`이다. 응답 모양은 같다.
  - **이은 파일은 확인한 뒤에만 쓴다**: 이은 파일을 실제로 풀어 보고(구간 경계 뒤 몇 초가 풀리는지, 전체 길이가 구간 길이의 합과 맞는지) 통과했을 때만 구간 원본을 지운다. 복사로 이은 파일이 통과하지 못하면 다시 인코딩해 한 번 더 잇는다.
  - 서버에 ffmpeg가 없거나 그래도 잇지 못하면: 재생용 파일은 **첫 구간만** 담는다(깨지지 않는다). 뒤 구간은 서버에 그대로 남고(다음 마무리·서버 시작 때 다시 잇는다), 그 구간의 순간을 가리키는 표시는 `source_offset_ms`에서 그 대상이 빠진다. 도커 이미지에는 ffmpeg가 들어 있다.
- **응시 완료(`…/complete`)는 녹화를 닫지 않는다.** 완료 뒤에도 `finish` 전까지 조각을 받는다. `RECORDING_CLOSED`는 `finish` 뒤(또는 아래 자동 마무리 뒤)에만 온다. 받은 조각의 재전송(같은 바이트)은 닫힌 뒤에도 200이다.
- 마무리한 뒤라도 응시가 아직 진행 중이면, 새 녹화기의 조각(새 구간)은 받아서 녹화를 다시 연다.
- 서버는 조각을 디스크에 바로 흘려 적는다(메모리에 모으지 않는다).

### `POST /api/sessions/{id}/recordings/{source}/finish` — 녹화 마무리
본문 없음 → 200 `{ "source": "camera", "status": "processing" | "ready" }`. 조각을 재생용 파일 하나로 정리한다: 서버에 ffmpeg가 있으면 다시 인코딩 없이 옮겨 담아(스트림 복사) 길이와 탐색 정보를 채우고 구간이 여럿이면 잇는다(뒤에서 돌므로 `processing` — 목록의 `status`가 `ready`가 될 때까지 본다). ffmpeg가 없으면 받은 그대로 둔다(바로 `ready`). 올라온 조각이 없으면 404 `RECORDING_NOT_FOUND`. 여러 번 불러도 된다.
- **`finish`가 끝내 오지 않으면**(학생이 창을 닫음): 조각이 10분(`SEOLMYEONG_RECORDING_AUTO_FINISH_SEC`) 동안 오지 않은 녹화는 교수가 목록(`GET …/recordings`)을 볼 때, 또는 서버를 다시 켤 때 서버가 스스로 마무리한다. 그 전까지 목록의 `status`는 `recording`이다.

### `GET /api/sessions/{id}/recordings` — 녹화 목록과 표시(교수)
```json
{
  "session_id": "S8iJIwms",
  "mode": "full",
  "consent_at": "2026-11-26T10:43:27.307497Z",
  "retention_until": "2026-12-26T10:43:47.526160Z",
  "items": [
    { "source": "camera", "status": "ready", "mime": "video/webm", "duration_ms": 20030,
      "size_bytes": 902532, "started_at": "2026-11-26T10:43:27.308000Z",
      "url": "/api/sessions/S8iJIwms/recordings/camera/media?v=1-902532" },
    { "source": "screen", "status": "ready", "mime": "video/webm", "duration_ms": 20000,
      "size_bytes": 1155528, "started_at": "2026-11-26T10:43:27.488000Z",
      "url": "/api/sessions/S8iJIwms/recordings/screen/media?v=1-1155528" }
  ],
  "markers": [
    { "at_ms": 1000, "source_offset_ms": { "camera": 1000, "screen": 820 }, "kind": "question",
      "question_id": "Ri4stQxW", "turn_id": "Ri4stQxW-t1", "label": "질문 1",
      "detail": "말 시작까지 0.9초 · 답변 2초" },
    { "at_ms": 4000, "source_offset_ms": { "camera": 4000, "screen": 3820 }, "kind": "follow_up",
      "question_id": "Ri4stQxW", "turn_id": "Ri4stQxW-t2", "label": "꼬리질문 1-1",
      "detail": "말 시작까지 0.9초 · 답변 2초" },
    { "at_ms": 9507, "source_offset_ms": { "camera": 9507, "screen": 9327 }, "kind": "tap",
      "question_id": "Ri4stQxW", "turn_id": null, "label": "손으로 답하기 1", "detail": "1.9초 걸림" },
    { "at_ms": 20348, "source_offset_ms": { "camera": 20030, "screen": 20000 }, "kind": "complete",
      "question_id": null, "turn_id": null, "label": "응시 완료", "detail": null }
  ]
}
```
- `mode`: 과제의 지금 설정. 전체 녹화가 아니면 `"evidence"`이고 `items`·`markers`는 빈 배열, `consent_at`·`retention_until`은 `null`. 전체 녹화인데 올라온 것이 없어도 `items: []`, `markers: []`(표시를 놓을 영상이 없다).
- `items[].status`: `recording`(아직 받는 중이거나 `finish`를 기다리는 중 — 영상 주소는 지금까지 받은 첫 구간을 준다) → `processing`(정리 중) → `ready`. `failed`는 정리에 실패한 경우(조각은 남아 있고 `finish`로 다시 시도할 수 있다).
- `items[].duration_ms`: 정리한 뒤의 영상 길이. 정리 전에는 `null`. ffmpeg가 없는 서버에서는 어림값(녹화기를 시작한 때부터 마지막 조각을 받은 때까지).
- `items[].started_at`: 첫 녹화기의 `started_at_ms`(학생 기기 시계. 보내지 않았으면 서버가 어림한 값). `items[].url`: `<video src>`에 그대로 넣는다. 파일이 바뀌면 `v`가 달라진다.
- `markers[]`(시간순): `at_ms`는 **가장 먼저 시작한 녹화의 시작부터** 흐른 시간, `source_offset_ms`는 대상별 **영상 안의 위치**다(녹화기마다 시작 시각이 달라 값이 다르다 — 탐색에는 이 값을 쓴다). 그 영상이 시작되기 전의 순간이면 그 대상의 값이 빠지고, 영상이 끝난 뒤의 순간이면 영상 끝에 맞춘다 — `source_offset_ms`는 그 대상의 `duration_ms`를 넘지 않는다(구간을 이은 영상도).

  | `kind` | `label` | 시각의 출처 | `detail` |
  |---|---|---|---|
  | `question` | `질문 1` | 답변과 함께 온 `shown_at_ms`(없으면 `record_started_ms`, 그것도 없으면 서버가 답을 받은 시각 − 답변 길이). 다시 녹음하면 시도마다 하나씩이고 뒤의 것에 ` (다시 녹음)`이 붙는다 | `말 시작까지 0.9초 · 답변 2초` |
  | `follow_up` | `꼬리질문 1-2`(질문 번호-꼬리 번호) | 위와 같다. 답하지 않고 나간 꼬리질문은 그것이 만들어진 시각 | 위와 같다(답하지 않았으면 `null`) |
  | `tap` | `손으로 답하기 1` | 그 질문의 마지막 답을 서버가 받은 시각(손으로 답하기는 그 직후에 뜬다) | `1.9초 걸림`(시간 초과면 ` · 시간 초과`) |
  | `signal` | 확인 신호의 `label_ko` | 신호의 `at_ms`(없으면 그 턴이 시작된 시각). `question_id`·`turn_id`는 리포트의 신호와 같다 | 신호의 `detail_ko` |
  | `complete` | `응시 완료` | 서버의 완료 시각 | `null` |

  학생 기기 시계와 서버 시계는 보통 수백 ms 안에서 맞는다(머리말 "시각 표기") — 서버 시각으로 잡은 표시(`tap`·`complete`)는 그만큼 어긋날 수 있다.

### `GET /api/sessions/{id}/recordings/{source}/media` — 영상(교수)
영상 본문. `Content-Type`은 올린 형식(`video/webm`·`video/mp4`), `Accept-Ranges: bytes`, `Cache-Control: private, no-store`. **`Range` 요청을 받는다** — `<video>`가 원하는 자리로 바로 간다.
```
GET /api/sessions/S8iJIwms/recordings/camera/media?v=1-902532
Range: bytes=451266-516801

→ 206 Partial Content
Content-Type: video/webm
Content-Length: 65536
Content-Range: bytes 451266-516801/902532
Accept-Ranges: bytes
```
- `bytes=a-b`, `bytes=a-`, `bytes=-n`(끝에서 n바이트)을 받는다. 파일 밖의 구간·잘못된 형식은 416 `RANGE_NOT_SATISFIABLE`(`Content-Range: bytes */902532`). 여러 구간(`bytes=0-9,20-29`)은 전체(200)로 답한다.
- 녹화가 없으면 404 `RECORDING_NOT_FOUND`. 정리 전(`recording`·`processing`)이면 지금까지 받은 것을 준다.
- **교수 토큰이 설정된 서버에서는 늘 토큰이 필요하다**(녹음·증거 프레임과 달리 열려 있지 않다 — 학생의 얼굴과 화면이 담긴다). `<video>`는 헤더를 실을 수 없으므로 주소에 붙인다: `…/media?v=1-902532&professor_token=<교수 토큰>`. 세션 토큰으로는 열리지 않는다. 서버 접속 로그에는 토큰 값이 가려져(`professor_token=***`) 남는다.

### `DELETE /api/sessions/{id}/recordings` → 204 — 녹화 지우기(교수)
이 응시의 영상 파일과 기록(동의 시각 포함)을 모두 지운다. 이미 없어도 204. 지운 뒤 목록은 `items: []`, 리포트의 `recordings_available`은 `false`.

리포트(`GET /api/sessions/{id}/report`)의 `recordings_available: true | false`는 재생할 영상이 하나라도 있는지다 — `true`일 때 "녹화 보기"를 띄우고 이 절의 목록을 부른다.

## 5-5. 수업 단위 보기와 수업 노트

과제의 `course`(수업 이름)가 **글자 그대로 같은** 과제끼리 한 수업으로 묶는다(앞뒤 공백만 정리, 이름이 빈 과제는 빠짐). 모두 교수용(§0-1 교수 토큰). 점수·판정은 리포트와 같은 계산이다 — 교수 판정이 있으면 그것, 없으면 AI 제안 × 과제의 현재 배점(§5-1 채점 설정). 미리 보기 세션과 **응시가 끝나지 않은 세션은 모든 집계에서 빠진다.** 같은 과제에 같은 이름이 둘이면 가장 최근에 끝낸 응시를 쓴다. 노트는 과제·세션과 같은 방식으로 저장된다(`SEOLMYEONG_STORE=file`이면 서버를 다시 켜도 남는다).

### `GET /api/courses` → 수업 목록
```json
[ { "name": "성인간호학실습 Ⅱ", "assignments": 3, "students": 29 },
  { "name": "파이썬 프로그래밍", "assignments": 1, "students": 4 } ]
```
- 최근 과제가 있는 수업이 먼저. `students`는 그 수업의 과제에 응시한 서로 다른 이름 수(응시 중·검수 대기 포함, 미리 보기 제외).

### `GET /api/courses/overview?course=성인간호학실습 Ⅱ` → 수업 단위 보기
```json
{ "course": "성인간호학실습 Ⅱ",
  "assignments": [
    { "id": "Ab12Cd34", "title": "폐렴 환자 사례 1차 — 사정과 간호진단", "created_at": "2026-10-15T01:00:00Z",
      "completed": 22, "counts": { "understood": 21, "partial": 24, "not_explained": 21 }, "mean_percent": 50.3 },
    { "id": "Ef56Gh78", "title": "폐렴 환자 사례 2차 — 간호계획", "created_at": "2026-11-05T01:00:00Z",
      "completed": 22, "counts": { "understood": 24, "partial": 27, "not_explained": 15 }, "mean_percent": 57.2 },
    { "id": "Ij90Kl12", "title": "폐렴 환자 사례 간호과정 보고서", "created_at": "2026-11-26T01:00:00Z",
      "completed": 22, "counts": { "understood": 29, "partial": 19, "not_explained": 18 }, "mean_percent": 58.6 } ],
  "students": [
    { "student_name": "송민혁", "percents": [83.5, 50.5, 16.5], "needs_check": 0 },
    { "student_name": "최도윤", "percents": [17.0, 33.5, 16.5], "needs_check": 2 } ],
  "watch": [
    { "student_name": "송민혁", "kind": "falling", "label_ko": "세 번 이어서 내려갔어요", "percents": [83.5, 50.5, 16.5] },
    { "student_name": "최도윤", "kind": "checks", "label_ko": "대면 확인 권장이 두 번 있었어요", "percents": [17.0, 33.5, 16.5] },
    { "student_name": "윤시우", "kind": "rising", "label_ko": "꾸준히 올랐어요", "percents": [33.5, 67.0, 83.5] } ],
  "notes": {
    "emphasis": [
      { "id": "demo-emphasis-2", "text": "수분을 늘리기 전에는 심장과 신장 기능부터 본다.", "keywords": ["심장", "신장"],
        "source": "8주차 강의", "created_at": "2026-11-26T01:00:00Z",
        "checks": [ { "assignment_id": "Ab12Cd34", "title": "폐렴 환자 사례 1차 — 사정과 간호진단", "said": 3, "total": 22 },
                    { "assignment_id": "Ef56Gh78", "title": "폐렴 환자 사례 2차 — 간호계획", "said": 1, "total": 22 },
                    { "assignment_id": "Ij90Kl12", "title": "폐렴 환자 사례 간호과정 보고서", "said": 7, "total": 22 } ] } ],
    "stuck": [
      { "concept": "수분을 늘리기 전 확인", "plan": "next",
        "items": [ { "assignment_id": "Ab12Cd34", "title": "폐렴 환자 사례 1차 — 사정과 간호진단", "count": 19, "total": 22 },
                   { "assignment_id": "Ef56Gh78", "title": "폐렴 환자 사례 2차 — 간호계획", "count": 21, "total": 22 },
                   { "assignment_id": "Ij90Kl12", "title": "폐렴 환자 사례 간호과정 보고서", "count": 15, "total": 22 } ] },
      { "concept": "분비물이 저산소의 원인", "plan": "done",
        "items": [ { "assignment_id": "Ab12Cd34", "title": "폐렴 환자 사례 1차 — 사정과 간호진단", "count": 7, "total": 22 },
                   { "assignment_id": "Ef56Gh78", "title": "폐렴 환자 사례 2차 — 간호계획", "count": 3, "total": 22 },
                   { "assignment_id": "Ij90Kl12", "title": "폐렴 환자 사례 간호과정 보고서", "count": 3, "total": 22 } ] } ] } }
```
(시연 데이터를 불러온 뒤의 실제 값에서 목록 일부만 옮겼다. id·시각은 예시.)
- `assignments`: 오래된 순(`created_at`). `completed`는 응시가 끝난 학생 수, `counts`는 그 학생들의 모든 답의 판정 분포(교수 판정 우선), `mean_percent`는 학생 점수(만점 대비 %)의 평균 — 끝난 응시가 없으면 `null`.
- `students`: 수업의 과제 가운데 한 곳이라도 응시를 끝낸 이름(가나다순). 이름이 같으면 과제 사이에서 같은 학생으로 잇는다. `percents`는 `assignments`와 같은 순서이고, 그 과제에서 응시가 끝나지 않았으면(응시 안 함·응시 중) `null`. `needs_check`는 대면 확인 권장이 나온 과제 수.
- `watch`(최대 5명, 한 학생은 한 번만): 우선순위 `falling` → `dropped` → `checks` → `rising`, 같은 종류 안에서는 변화가 큰 학생부터. 문장(`label_ko`)은 사실만 말한다.

  | `kind` | 조건(수업의 **최근 과제 기준**) | `label_ko` |
  |---|---|---|
  | `falling` | 최근 세 과제가 모두 값이 있고 이어서 내려감 | 세 번 이어서 내려갔어요 |
  | `dropped` | 가장 최근 과제가 그 직전 과제보다 30점(%) **넘게** 내려감 | 이번 과제에서 크게 내려갔어요 |
  | `checks` | 대면 확인 권장이 두 과제 이상 | 대면 확인 권장이 두 번 있었어요 |
  | `rising` | 최근 세 과제가 모두 값이 있고 이어서 오름 | 꾸준히 올랐어요 |
- `notes.emphasis[]`: 교수가 남긴 강조한 내용(더한 순서). `checks`는 과제마다 — `total`은 응시가 끝난 학생 수, `said`는 그 학생 가운데 **평가에 쓰인 답 전체**(질문마다 답한 턴의 유효한 시도)에 `keywords` 중 하나라도 **글자 그대로** 나온 학생 수(대소문자 무시, 공백은 하나로 정리). AI 판단이 아니라 낱말 찾기라 결과가 늘 같다 — "말했다"이지 "이해했다"가 아니다.
- `notes.stuck[]`: 과제마다 기준별로 평가의 `concepts_missing`(물었는데 설명하지 못한 것)에서 **글자가 같은 개념**을 세어 2명 이상인 것을, 수업 단위로 개념 이름이 같은 것끼리 묶었다. `items`는 그 개념이 남은 과제만(과제 순서), `count`는 막힌 학생 수, `total`은 응시가 끝난 학생 수. 가장 최근 과제에서 막힌 학생이 많은 순(같으면 모든 과제의 합, 그다음 이름 순)으로 8개. `plan`은 저장된 계획: `"next"`(다음 수업에서 다루기) · `"done"`(다뤘어요) · `null`.
- 그 이름의 과제가 하나도 없으면 404 `COURSE_NOT_FOUND`(아래 쓰기 요청도 같다).

### `POST /api/courses/notes/emphasis?course=…` → 201 강조한 내용
```json
{ "text": "수분을 늘리기 전에는 심장과 신장 기능부터 본다.", "keywords": ["심장", "신장"], "source": "8주차 강의" }
```
- `text` 1~200자, `keywords` 1~5개(각 1~20자, 앞뒤 공백 정리·같은 낱말은 하나로), `source` 60자 이내(빼거나 `""` 가능). 어기면 422 `VALIDATION_ERROR`.
- 응답은 `notes.emphasis[]` 한 칸과 같은 모양이고, `checks`가 **바로 세어져** 실린다.

### `DELETE /api/courses/notes/emphasis/{note_id}?course=…` → 204
없는 노트면 404 `NOTE_NOT_FOUND`.

### `PUT /api/courses/notes/stuck?course=…` → 204 — 자주 막힌 곳의 계획
```json
{ "concept": "수분을 늘리기 전 확인", "plan": "next" }
```
- `concept`는 `notes.stuck[].concept` 그대로(1~100자). `plan`: `"next"` · `"done"` · `null`(계획 지우기). 지금 목록에 없는 개념에도 적어 둘 수 있다(다음 과제에서 다시 나오면 그 계획이 붙는다).

### 시연 데이터
`POST /api/demo/seed`는 성인간호학실습 Ⅱ에 같은 사례 보고서를 단계별로 낸 **지난 과제 두 개**를 더 만든다: "폐렴 환자 사례 1차 — 사정과 간호진단"(6주 전), "폐렴 환자 사례 2차 — 간호계획"(3주 전). 지금 과제("폐렴 환자 사례 간호과정 보고서", 3차)와 같은 시연 제출물·같은 기준·같은 학생 이름이고, 지금 과제에서 응시를 끝낸 22명만 들어 있다. 지난 두 과제는 **모든 질문에 교수 판정이 들어 있다**(대부분 AI 제안 그대로, 몇 개만 다르게 — "판단 남음"이 늘지 않는다). 반 전체 이해함은 1차 < 2차 < 3차로 조금씩 오르고, 눈여겨볼 학생에는 송민혁(`falling`)·최도윤(`checks`)·윤시우(`rising`)가 나온다. 수업 노트 예시로 강조한 내용 3개와 자주 막힌 곳의 계획 2개(`done` 하나, `next` 하나)를 깐다. `?reset=true`로 다시 불러올 때는 시드가 깐 강조한 내용만 바꿔 끼우고 교수가 더한 노트는 그대로 둔다(계획은 시드가 적은 개념만 덮어쓴다). 그래서 `POST /api/demo/seed`의 `assignments`는 7개다(간호 과제 3개가 오래된 순으로 이어진다).

---

## 5-4. 학생에게 결과 보내기

교수가 판단을 마친 뒤 과제 단위로 결과를 공개하면, 학생은 **응시했던 그 주소(세션 토큰)** 로 자기 결과를 다시 연다(새 링크·가입 없음). 학생에게 나가는 것은 **교수가 판단한 것뿐**이다 — AI 제안 판정·요약·근거 구절, 확인 신호, 대면 확인 권장, 다른 학생의 이름·답은 어떤 설정에서도 나가지 않는다. 서버는 리포트를 가져와 지우는 방식이 아니라 내보낼 칸만 새로 담는다(허용 목록).

### `PUT /api/assignments/{id}/results` → `Assignment` — 공개 설정(교수)
```json
{ "released": true, "show": { "score": false } }
```
- 둘 다 선택이고 뺀 것(`show` 안의 `comment`·`answers`·`review_points`·`score` 하나만 보내도 된다)은 그대로 둔다. 응답은 바뀐 `Assignment`(`results`에 반영, §5-1).
- 처음 `released: true`가 될 때 `released_at`이 지금 시각으로 찍히고, 이미 공개된 과제에 다시 `true`를 보내도 처음 시각을 지킨다. `released: false`로 닫으면 `released_at: null`이고 학생 결과는 **바로** `not_released`로 돌아간다.
- 과제를 고쳐도(`PUT /api/assignments/{id}`) 공개 설정은 그대로다. 없는 과제는 404 `ASSIGNMENT_NOT_FOUND`.

### `GET /api/sessions/{id}/result` — 학생이 보는 결과(세션 토큰)
```json
{ "status": "ready", "student_name": "강지우", "professor_name": "김지원",
  "assignment": { "course": "성인간호학실습 Ⅱ", "title": "폐렴 환자 사례 간호과정 보고서" },
  "released_at": "2026-11-26T14:10:00Z",
  "items": [
    { "order": 1, "criterion_title": "사정 자료를 근거로 간호진단의 우선순위를 설명할 수 있다",
      "verdict": "understood", "verdict_label_ko": "이해함",
      "comment": "사정 자료 두 개를 진단과 잘 이었어요.",
      "question": "표시한 표에서 SpO2가 91%까지 떨어진 기록을 보고 …",
      "answers": [
        { "turn_id": "q1-t1", "kind": "main", "prompt": "표시한 표에서 …",
          "transcript": "산소포화도가 91까지 떨어졌고 …",
          "audio_url": "/api/sessions/s2bjI4Ez/result/audio/q1-t1", "duration_sec": 30.0 },
        { "turn_id": "q1-t2", "kind": "follow_up", "prompt": "방금 '…'라고 하셨는데 …",
          "transcript": "…", "audio_url": null, "duration_sec": 18.0 } ],
      "review_points": [] } ],
  "score": null }
```
- 응답은 늘 200이고 `status`로 가른다. `not_released`(과제 없이 연 응시·과제가 공개 전·응시가 아직 끝나지 않음·질문을 만드는 중·교수의 미리 보기)와 `waiting`(공개됐지만 이 학생의 질문 가운데 교수 판단이 없는 것이 있음)은 본문이 **`{ "status": "not_released" }` / `{ "status": "waiting" }`뿐**이다(다른 키 없음). `ready`일 때만 위 모양이다.
- `verdict`·`verdict_label_ko`: **교수 판정**(AI 제안 판정은 싣지 않는다). `criterion_title`: 질문이 겨냥한 루브릭 기준 제목(질문이 든 기준 사본, 없으면 과제의 지금 기준, 둘 다 없으면 `null`).
- `comment`: 교수의 한마디. `show.comment`가 꺼졌거나 비어 있으면 `null`.
- `answers`: 턴마다 **평가에 쓰인 시도 하나**(본 답 → 꼬리 답 순서). `show.answers`가 꺼지면 `null`. `audio_url`은 학생용 녹음 주소(아래), 타이핑 답이면 `null`. 교수용 녹음 주소(`…/questions/{qid}/turns/{tid}/audio`)는 학생에게 주지 않는다.
- `review_points`: 물었는데 설명하지 못한 내용(리포트의 `concepts_missing`). 교수 판정이 이해함인 질문은 `[]`. `show.review_points`가 꺼지면 `null`.
- `score`: `show.score`가 켜졌을 때만 `{ "value": 65.0, "max": 100, "rank": 8, "total": 22 }`, 아니면 `null`. 점수는 §5-1 채점 설정으로 계산한 값(교수 판정 × 지금 기준 배점), `rank`는 같은 점수면 같은 등수(1, 1, 3 …), `total`은 그 과제에서 **응시가 끝난 학생 수**(교수 판단이 다 끝났는지와 상관없이, 미리 보기 제외).
- `professor_name`: 교수 프로필(`GET /api/profile`)의 이름. 정하지 않았으면 `""`.
- 없는 세션은 404 `SESSION_NOT_FOUND`. 세션 토큰은 다른 학생용 API와 같다(§0-1: 없으면 401 `SESSION_UNAUTHORIZED`, 다른 응시의 토큰이면 403 `SESSION_FORBIDDEN`).

### `GET /api/sessions/{id}/result/audio/{turn_id}` — 학생이 자기 녹음 듣기(세션 토큰)
- 공개 + `ready` + `show.answers`일 때만 그 턴의 **평가에 쓰인 시도**의 녹음 원본(업로드한 content-type 그대로)을 준다. 그 밖(공개 전·판단 전·답 보이기를 끔·없는 턴·녹음이 없는 턴)은 모두 404 `RESULT_NOT_AVAILABLE`.
- `<audio>`는 헤더를 실을 수 없으므로 세션 토큰 강제를 켠 서버에서는 주소에 `?session_token=<토큰>`을 붙인다.

---

## 6. 클라이언트 구현 메모

- **제한 시간은 응답에서 읽는다**: 세션의 `rules`(`main_time_limit_sec` 90, `follow_up_time_limit_sec` 60, `tap_time_limit_sec` 20)와 턴·탭의 `time_limit_sec`가 기준이다. 화면에 숫자를 박아 두지 않는다(설정 `SEOLMYEONG_MAIN_TIME_LIMIT_SEC` 등으로 바뀔 수 있다).

- **읽기 시간 없음**: 질문을 보여 주는 순간 녹음을 시작하고 `shown_at_ms`/`record_started_ms`를 보낸다.
- **VAD**: `speech_onset_ms`와 `speech_segments`는 확인 신호(침묵·쉼 비율·질문 낭독 구간)의 근거다. 보내지 않으면 해당 신호는 계산되지 않는다(불이익 없음).
- **끼어들기**: `trigger_terms`를 브라우저 SpeechRecognition 중간 결과에서 대소문자 무시로 찾고, 질문당 한 번만 띄우는 것을 권장. 띄운 시각을 `interjections_shown`에 담는다.
- **재녹음 버튼**: `rerecordable_turn_id`가 있을 때만 노출. 재녹음 후에는 응답의 `next_turn`으로 화면을 갱신(옛 꼬리질문 id는 사라짐).
- **채널 상태**: `GET /api/sessions/{id}`를 몇 초마다 불러 `channels`로 끊김 안내.
- **오류 처리**: `TRANSCRIPTION_FAILED`, `EMPTY_ANSWER`는 시도 횟수를 쓰지 않으므로 같은 턴으로 다시 보내면 된다.
- **응시 녹화(§5-2)**: 대상마다 `MediaRecorder` 하나를 `start(5000)`처럼 몇 초 간격으로 돌리고, `dataavailable`의 조각을 **줄을 세워 하나씩** 올린다(앞 조각의 응답을 받은 뒤 다음 조각 — 순서가 어긋나면 409). 실패한 조각은 같은 `seq`로 다시 보낸다(이미 받았으면 200). 새로 고침 뒤에는 0번부터 다시 보내고, 409의 `expected_seq`로 번호를 맞춘다. 용량은 화면이 정한다: `videoBitsPerSecond`를 카메라 30만(640×360·15fps), 화면 50만(5fps) 정도로 낮추면 15분 응시가 카메라 약 41MB + 화면 약 52MB다(실측: 초당 45KB·58KB)(응시 하나 한도 400MB). 녹화가 실패해도(413·권한 거부) 응시는 계속할 수 있게 둔다.

## 7. 처음 명세에서 바뀐 점

| 처음 | 지금 | 이유 |
|---|---|---|
| `POST .../answer`, `POST .../follow-up` | `POST .../turns/{turn_id}/answer` 하나 | 본 턴 + 꼬리 1~2개를 턴 목록으로 일반화 |
| 60초, 꼬리질문은 모호할 때만 0~1개 | 본 90초, 꼬리 60초, 손으로 답하기 20초, 꼬리질문 최소 1개·최대 2개 | 미리 받아 둔 답 읽기 방지(학생 말에서 즉석 생성) |
| 재녹음: 마지막 시도만 유효 | 질문당 1번, 두 시도 모두 보관·표시 | 근거 보존 |
| `POST .../complete`가 리포트 반환 | `{report_ready}`만 반환, 리포트는 `GET .../report` | 학생 화면에 신호·판정이 나가지 않게 |
| `GET .../audio?part=answer\|follow_up` | `GET .../turns/{turn_id}/audio?attempt=n` | 턴·시도 단위 |
| 세션 `mode` | `mode`(live/demo, AI 구성)와 `exam_mode`(classroom/pc_side_camera/voice_only, 시험 방식)를 분리 | 서로 다른 축 |
| `mode: demo`면 질문도 답도 대본(녹음을 받아쓰지 않음) | `mode`는 질문의 출처만, 답 처리는 `answers`(live/scripted). 시연 과제에 사람이 응시하면 질문은 대본·답은 실제 | 심사위원이 하지 않은 말이 전사본으로 보이고, 꼬리질문이 낱말 틀에서 나오던 문제 |
| PDF 업로드 → 글(`document`, 문단) | 모든 업로드 → 쪽 그림(`pages`, 상자). 한글·워드·발표·사진도 받음, 25MB | 낸 쪽 그대로 보여 주고 표·그림·손풀이 줄을 짚기 위해 |
| 세션만 있음 | 과제(`/api/assignments`) + 세션의 `assignment_id`, 질문의 `goal_index`·`lens`, 반 전체 지도 | 교수는 과제 하나를 반 전체에 낸다 |
| AI가 업로드 즉시 질문 3개를 스스로 만듦 | 과제의 루브릭 기준(수준 문장·출제 틀)마다 질문 하나, 미리 보기·질문 손보기, 검수 후 응시(`awaiting_review`), 꼬리질문 `reason`, 평가는 수준 문장에 맞춤 | 무엇을 어떤 각도로 물을지는 교수가 정한다 |
| 시드 = 세션 4개 | 시드 = 과제 5개 + 학생 50명 | 반 전체 지도 시연 |

## 8. 넘겨줘 — 인수인계 (초안, 아직 구현 전)

> **상태: 초안.** 팀 규칙 "계약 먼저"에 따라 구현보다 먼저 적는다. 공통 파일 담당(최국진)이 합치기 전에 백엔드·프론트엔드가 함께 검토한다. 무엇을 만드는지는 docs의 `design/넘겨줘_기획서.md`, 범위와 동작 규칙은 docs의 `design/SPEC.md`가 기준이다(기획서 "오늘" 전부 + 말로 고치기·내보내기·더 하기).
> 위 §1~§7(설명해봐)의 경로는 그대로 두고, 넘겨줘는 `/api/handovers` 아래에 새로 만든다. 파일 변환·음성·근거 검사·시연 대역은 같은 어댑터를 쓴다.

### 8-0. 원칙

- **AI는 질문만 한다.** 인수인계서 문장은 전임자의 답에서만 나온다. 문장마다 `basis`(근거 답)가 1개 이상 있어야 한다.
- **사실 확인은 코드가 한다.** 문장·질문에 나오는 숫자·부서명·사람·날짜는 근거 답이나 올린 문서에 있어야 한다(`app/domain/grounding.py`를 확장). 질문 속 숫자·용어는 문서에 있어야 한다.
- **검사에서 떨어지면**: AI가 정리한 문장은 버리고 한 번 다시 만든다. 그래도 떨어지면 그 답의 **원문을 그대로** 넣고 `raw: true`("정리 안 됨")로 표시한다. 노하우는 버리지 않는다.
- **개인정보**: 전사본과 AI가 정리한 문장에서 전화번호·주민등록번호·이메일은 서버가 가리고(`masked: true`, 예: `010-****-****`), 사람 이름으로 보이는 말은 가리지 않고 `pii_check: true`만 붙인다. 가린 뒤의 글로 근거 검사를 한다. 녹음은 가리지 못한다. 전임자가 직접 쓴 글은 가리지 않는다.
- **모르면 넘긴다.** 후임자 질문에 근거 문장이 없으면 답하지 않고 `forwarded`로 전임자에게 넘긴다.
- **시간 제한 없음.** 넘겨줘 답변에는 `time_limit_sec`가 없고 `ANSWER_TOO_LONG`도 내지 않는다(녹음 크기 제한 `SEOLMYEONG_MAX_AUDIO_BYTES`만 적용).
- 꼬리질문은 방금 한 말을 인용해 질문당 최대 2개. 답이 "없어요"류면 더 묻지 않는다.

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
- `documents[].status`: `ready | failed`. 변환은 §1~§7과 같은 쪽 그림 변환(HWP·DOCX·PDF·사진, 25MB)이고, 만들기 요청 안에서 끝난다(§8-9).
  - `ready`: 쪽 그림과 쪽마다 글자를 얻었다. `pages`는 실제 쪽 수(앞 30쪽까지, `SEOLMYEONG_MAX_PAGES`).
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

PNG(`image/png`). §4의 쪽 그림과 같다: `w`는 출력 너비(px, 360~2000, 생략하면 원본 긴 변 1600px), 목록 썸네일은 `?w=360`, `Cache-Control: private, max-age=86400, immutable`. `page`는 1부터.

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
- `anchor`는 §4의 `region` 모양에 `document_id`를 더한 것. 문서 없이 시작한 업무와 `successor` 질문은 `null`.
  - 질문이 만들어질 때(시작 `start`, 시드) 서버가 그 문서 그 쪽에서 `excerpt`가 들어 있는 글 블록(문단·표)을 찾아 `box`(쪽 크기에 대한 0~1 비율, 왼쪽 위 원점)·`block`(1부터)·`region_kind`(`text`|`table`|`figure`)를 채운다. 띄어쓰기·줄바꿈 차이는 무시하고, 이어진 두세 블록에 걸치면 그 블록들을 합친 상자다. 화면은 쪽 그림(§8-3) 위에 이 상자를 그린다.
  - `label`은 "문서 이름(확장자 뺌) N쪽"(예: `처리지침.pdf` → "처리지침 1쪽"). 줄·문단 번호로 말하지 않는다.
  - 못 찾으면(문서 변환 실패, 글자가 없는 쪽, 인용이 문서에 없음) `box`·`block`은 `null`이고 질문은 그대로 나간다. 화면은 `label`과 `excerpt`만 보여 준다.
- `turns[].quote`: 꼬리질문이 인용한 직전 답의 표현. 서버가 직전 전사본에 그대로 있는지 확인한 것만 나간다.
- `turns[].speech_url`: 그 턴을 읽어 주는 소리(아래 "질문 읽어 주기"). 늘 실려 오고, 주소를 직접 조립하지 말고 이 값을 그대로 쓴다(`?v=`는 문장의 지문 — 문장이 바뀌면 주소가 바뀐다). 음성 합성이 꺼져 있으면 그 주소가 404다.
- 오늘 몫을 다 끝내면 `questions`는 오늘 답한 것만 담고 `done == total`.

#### `POST /api/handovers/{id}/questions/{qid}/turns/{turn_id}/answer` — 답하기

`multipart/form-data`. §4의 턴 답변과 같은 필드를 쓰되 다음이 다르다.

| 필드 | 필수 | 설명 |
|---|---|---|
| `audio` | audio·transcript 중 하나 | 녹음 |
| `transcript` | 〃 | 타자로 답하기. **넘겨줘에서는 늘 허용** |
| `device_transcript` | | 브라우저 받아쓰기(서버 인식이 없거나 실패했을 때만 사용) |
| `client_attempt_id` | | 같은 id 재전송은 같은 결과(§4와 같음) |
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
- 정리가 늦으면 `document_changes: null`로 먼저 답하고, 인수인계서 조회에 나중에 반영된다.
- **녹음 답의 글자는 서버 음성 인식이 기준이다**(`GET /api/health`의 `ai.transcriber: "live"`일 때, §4와 같다). 응답의 `transcript`가 서버가 들은 말이고 화면은 이것을 보여 준다(브라우저 받아쓰기와 다를 수 있다). 받아쓸 때 그 업무 이름과 질문이 짚은 문장의 낱말을 용어 힌트(`keywords`)로 준다.
  - 서버 인식이 실패하거나 `SEOLMYEONG_STT_TIMEOUT_SEC`(8초)를 넘기면: `device_transcript`가 있으면 그것으로 이어 가고(200), 없으면 503 `TRANSCRIPTION_FAILED`(답이 기록되지 않는다 — 같은 녹음을 다시 보낸다).
  - 침묵·소음·알아들을 수 없는 녹음은 지어내지 않고 422 `EMPTY_ANSWER`다(`device_transcript`가 있어도 — 브라우저가 주운 소리가 읽어 준 질문일 수 있다).
  - 서버에 음성 인식이 없으면(`ai.transcriber: "fake"`) `device_transcript`가 유일한 글자다: 빠지면 503 `TRANSCRIPTION_FAILED`, 비어 있으면 422 `EMPTY_ANSWER`.
  - 받은 녹음은 답이 기록될 때 함께 보관된다(§8-5 녹음 듣기). 근거의 녹음 위치(`start_ms`·`end_ms`)는 지금은 녹음 전체(0 ~ 녹음 길이)다.
  - 같은 `client_attempt_id` 재전송은 음성 인식을 다시 부르지 않고 그때의 결과를 그대로 준다.
- 타자 답(`transcript`)이 함께 오면 타자 답이 먼저다.
- 오류는 §2와 같다: 침묵 422 `EMPTY_ANSWER`, 인식 실패 503 `TRANSCRIPTION_FAILED`, 처리 중 재전송 409 `ANSWER_IN_PROGRESS`.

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

전임자 토큰. §4와 같다: 응답은 `audio/mpeg`(MP3) 바이트, 헤더 `X-Speech-Duration-Ms`(길이), `Cache-Control: private, max-age=86400`. 주소는 `turns[].speech_url`을 그대로 쓴다(`<audio>`라 `?token=`을 붙인다).

- **읽는 말은 그 턴의 `prompt` 그대로다**(낱말을 더하지 않는다). 같은 문장은 한 번만 만들어 두고 다시 쓴다(설명해봐와 같은 보관소). 꼬리질문은 만들어지는 순간, 오늘 몫 질문은 인터뷰를 시작할 때 뒤에서 미리 만들기 시작한다.
- **404 `SPEECH_NOT_AVAILABLE`**(화면은 소리 없이 글로 진행한다):
  - 음성 합성이 꺼져 있다(`GET /api/health`의 `ai.speech: "off"` — OpenAI 키가 없거나 `SEOLMYEONG_TTS_ENABLED=false`).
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
- 업무별로 다섯 칸을 순서대로 넣는다. "정리 안 됨"·"전임자 수정"·"승인 후 바뀜" 표시는 글로 남기고, 빈칸은 "(아직 답 없음)".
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
- AI·음성 API가 없거나 끊기면 시연 대역(§1~§7과 같은 scripted)이 같은 흐름을 낸다.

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
| 503 | EXPORT_FAILED | PDF 변환 실패(DOCX는 받을 수 있음) |
| 422 | DEPARTURE_TOO_SOON | 발령일이 너무 가까워 인터뷰 기간이 없음 |
| 422 | NO_TASKS | 업무 없이 시작 |

그 밖(`VALIDATION_ERROR`, `EMPTY_ANSWER`, `TRANSCRIPTION_FAILED`, `ANSWER_IN_PROGRESS`, `SPEECH_NOT_AVAILABLE`, `PAGE_NOT_FOUND`)은 §2와 같다.

### 8-9. 결정 (2026-11-28)

- **토큰**: 헤더 하나 `X-Handover-Token`. 서버가 토큰을 보고 전임자인지 후임자인지 가린다(§8-1).
- **오래 걸리는 AI 작업은 동기로 기다린다.** 문서 변환·업무 뽑기(`POST /api/handovers`)와 질문 만들기(`POST …/start`)는 요청 하나가 끝날 때까지 기다렸다가 결과를 준다. 상태 폴링은 없다. 화면은 그동안 기다림 표시만 한다.
- **대본 대역으로 넘어가는 시간**: 아래 시간 안에 실제 AI가 답하지 않거나 실패하면 그 작업만 대본 대역으로 넘어간다. 값은 설정(`.env`)으로 바꿀 수 있고, 리허설하며 다듬는다.

| AI 작업 | 기본값 | 설정 이름 |
|---|---|---|
| 업무 뽑기 | 25초 | `SEOLMYEONG_HANDOVER_TASKS_TIMEOUT_SEC` |
| 질문 만들기 | 35초 | `SEOLMYEONG_HANDOVER_QUESTIONS_TIMEOUT_SEC` |
| 꼬리질문 | 6초 | `SEOLMYEONG_FOLLOW_UP_TIMEOUT_SEC`(설명해봐에서 쓰던 값을 그대로 쓴다) |
| 인수인계서 정리 | 15초 | `SEOLMYEONG_HANDOVER_SUMMARY_TIMEOUT_SEC` |
| 후임자 답 | 15초 | `SEOLMYEONG_HANDOVER_ANSWER_TIMEOUT_SEC` |

- 실제 AI가 붙었는지는 `GET /api/health`의 `ai.handover`(`live`/`fake`, §3). 모델은 업무 뽑기·질문 만들기 = `SEOLMYEONG_QUESTION_MODEL`, 꼬리질문 = `SEOLMYEONG_FOLLOW_UP_MODEL`, 정리 = `SEOLMYEONG_EVALUATION_MODEL`. 후임자 답은 아직 대본 대역만 쓴다.
- 꼬리질문·정리는 근거 검사에 걸리면 문제를 알려 주고 한 번 다시 만든다. 또 걸리거나 제한 시간의 절반이 지나면 대본 대역(정리는 대본 문장 또는 답 원문 `raw: true`).
- 질문 만들기에서 실제 AI가 일부 업무·유형을 못 만들면 그 자리만 대본 대역의 질문으로 채운다. 실제 AI 질문의 `anchor.excerpt`는 서버가 그 쪽 글자에 실제로 있는지 확인하고, 없으면 `anchor: null`(질문은 남긴다).
