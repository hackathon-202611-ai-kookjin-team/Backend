# 넘겨줘 — 백엔드 (Backend)

자리를 옮기는 공무원에게 AI가 발령일까지 매일 몇 개씩 업무 문서를 짚어 묻고, 말로 답한 노하우를 후임자용 인수인계서로 만드는 서비스 **넘겨줘**의 API 서버입니다.

> 지금 들어 있는 코드와 아래 실행·구조 설명은 이전 프로젝트 **설명해봐**에서 가져온 것입니다. 넘겨줘 기능은 [`API.md`](./API.md) §8(초안)과 docs의 `design/SPEC.md`를 기준으로 만들고 있습니다.

- 공통 지침·기획서·SPEC: [docs](https://github.com/hackathon-202611-ai-kookjin-team/docs)
- 화면: [Frontend](https://github.com/hackathon-202611-ai-kookjin-team/Frontend)
- API 계약(기준): [`API.md`](./API.md) · 작업 규칙: [`CLAUDE.md`](./CLAUDE.md)

## 실행

두 저장소를 같은 폴더에 나란히 받습니다.

```bash
git clone https://github.com/hackathon-202611-ai-kookjin-team/Backend.git
git clone https://github.com/hackathon-202611-ai-kookjin-team/Frontend.git

cd Backend
cp .env.example .env      # 키는 팀 비공개 채널로만 공유. 비워 두면 시연용 AI로 동작
uv sync
uv run uvicorn app.main:app --port 8000 --reload --reload-dir app
```

다른 터미널에서 프론트엔드를 띄웁니다.

```bash
cd Frontend
pnpm install
pnpm dev --port 5173
```

http://localhost:5173 을 열고 "시연 데이터 불러오기"를 누릅니다.

시연 과제 5개는 검수된 질문이 바로 나옵니다(질문 생성 없음). 키가 있으면 **그 과제에 직접 응시한 답은 실제로 다룹니다** — 말한 내용을 받아쓰고, 그 말로 꼬리질문을 만들고, 평가합니다(한 번 응시에 꼬리질문·평가·받아쓰기·읽어 주기로 기본 모델 구성으로 약 $0.1~0.15·모든 호출을 Opus로 두면 실측 약 $0.27, 질문 생성 비용은 없음). 키가 없거나 `SEOLMYEONG_AI_MODE=fake`면 지금까지처럼 대본으로 돕니다. 시드가 만든 반 학생은 키가 있어도 대본으로 재생합니다(비용 0).

- Swagger: <http://localhost:8000/docs>
- 한글·워드·발표 파일 변환에는 LibreOffice(`soffice`)가 필요합니다. 없으면 PDF·사진만 받습니다.
- AI 사용량 추정: 서버에서 `uv run python -m app.usage_report`(사용량·비용은 API로 내보내지 않는다. `GET /api/usage`는 기본 404)

## 검사

```bash
uv run pytest -q && uv run ruff check && uv run mypy app
```

테스트는 네트워크를 쓰지 않습니다(스텁 클라이언트). PR 전에 모두 통과해야 합니다.

## 휴대폰 측면 카메라 시연 (PC + 측면 카메라)

휴대폰 카메라는 **https**(또는 localhost)에서만 켜집니다. 팀 tailnet(`2026-vibethon-aid.org.github`)의 Tailscale https 주소로 엽니다. 백엔드는 따로 열 필요가 없습니다(프런트엔드의 Vite가 `/api`를 넘김).

1. **휴대폰**: Tailscale 앱에서 GitHub로 로그인하고 tailnet `2026-vibethon-aid.org.github`를 고릅니다(VPN 켜짐 확인).
2. **프런트엔드를 띄울 PC**: 같은 tailnet에 연결한 뒤
   ```bash
   # Frontend: 공유 백엔드에 붙을 때 .env.local 에 VITE_PROXY_TARGET=http://100.104.217.76:8100
   pnpm dev --port 5173
   tailscale serve --bg 5173      # → https://<PC이름>.<tailnet>.ts.net 으로 5173을 tailnet에 연다
   tailscale serve status         # 주소 확인. 끝나면 tailscale serve reset
   ```
3. **PC 브라우저도 그 https 주소로 엽니다**(`localhost`로 열면 QR도 `localhost`가 되어 휴대폰이 못 엽니다). 시험 방식 `pc_side_camera`로 응시하면 QR이 나옵니다.
4. 휴대폰 카메라로 QR을 찍고 카메라를 허용합니다. PC 화면의 측면 카메라 표시가 연결로 바뀌면 됩니다(`GET /api/sessions/{id}`의 `channels.side_camera.status == "connected"`).

QR 주소는 서버 설정 `SEOLMYEONG_PAIR_URL_BASE`를 비워 두면(기본) **페어링을 요청한 PC 화면의 주소**로 자동으로 만들어집니다. 그래서 공유 백엔드 하나에 여러 사람이 각자 자기 PC 주소로 붙어도 됩니다(`API.md` 페어링 절). 페어링은 디스크에 남아 서버가 다시 켜져도(코드 갱신·도커 재배포) 휴대폰이 끊기지 않습니다.

| 증상 | 확인할 것 |
|---|---|
| QR이 `http://localhost:5173/pair/…`를 가리킴 | PC 브라우저를 https `*.ts.net` 주소로 열었는지, 서버에 `SEOLMYEONG_PAIR_URL_BASE`가 고정돼 있지 않은지 |
| 휴대폰에서 페이지가 안 열림 | 휴대폰 Tailscale이 켜져 있고 같은 tailnet인지, PC에서 `tailscale serve status`에 주소가 있는지 |
| 페이지는 열리는데 카메라가 안 켜짐 | 주소가 `https://`인지, 휴대폰 브라우저의 카메라 권한 |
| 410 `PAIRING_TOKEN_INVALID` | QR은 10분·일회용 — PC에서 새 QR |
| 401 `UPLOAD_UNAUTHORIZED` | 다른 응시의 QR을 찍었거나 서버 데이터를 지운 경우 — 새 QR |

`tailscale funnel`(인터넷 공개)은 교수 토큰(`SEOLMYEONG_PROFESSOR_TOKEN`)을 넣기 전에는 쓰지 않습니다.

## 녹화 (과제에서 켰을 때만)

기본은 지금까지처럼 **근거 사진 몇 장**입니다. 교수님이 과제에서 "응시 전체 녹화"를 켠 경우에만 영상을 받습니다(API는 `API.md` §5-2).

- **무엇을 저장하나**: 학생 브라우저가 녹화한 정면 카메라(+마이크)와, 과제에서 정했다면 공유 화면. 대상마다 영상 파일 하나와 작은 기록(동의 시각·조각 순서·상태)을 `SEOLMYEONG_DATA_DIR/recordings/<세션>/`에 둡니다. 다시 인코딩하지 않습니다.
- **언제 저장하나**: 학생에게 녹화한다는 것을 알리고 **동의를 받은 뒤에만**. 동의 전에 온 조각은 받지 않습니다.
- **누가 보나**: 교수님만(교수 토큰). 학생 화면에는 영상도, 영상 위의 표시도 나가지 않습니다. AI는 녹화를 보지 않습니다 — 교수님이 직접 보고 판단합니다.
- **언제 지워지나**: 마지막 조각을 받은 때부터 과제에서 정한 보관 기간(1~180일, 기본 30일)이 지나면 서버가 지웁니다(켤 때, 그리고 요청이 올 때 한 시간에 한 번). 교수님이 리포트에서 먼저 지울 수 있습니다.
- **ffmpeg**: 있으면 녹화를 마무리할 때 다시 인코딩 없이 옮겨 담아(`-c copy`) 영상 길이와 탐색 정보를 채우고(20초 영상 0.1초 미만), 학생이 새로 고침해 녹화기가 다시 시작된 구간들을 한 파일로 잇습니다. 없으면 받은 그대로 보관합니다 — 재생은 되지만 탐색이 느릴 수 있고, 다시 시작된 뒤의 구간은 잇지 못해 첫 구간만 재생됩니다(구간 파일은 남아 있어 ffmpeg를 설치하고 서버를 다시 켜면 이어집니다). 도커 이미지에는 들어 있습니다. macOS는 `brew install ffmpeg`.
- **마무리**: 응시 완료는 녹화를 닫지 않습니다(마지막 조각이 완료 뒤에 옵니다). 학생 화면이 마무리를 부르면 닫고, 창을 닫아 끝내 부르지 못했으면 조각이 10분 동안 오지 않은 녹화를 교수님이 볼 때 서버가 정리합니다.
- **용량**: 조각 하나 8MB, 응시 하나 400MB, 서버 전체 20GB(넘으면 새 조각을 413으로 거절하고 로그에 남깁니다). 카메라 30만 bps + 화면 50만 bps로 녹화하면 15분 응시가 약 93MB입니다.

## 구조 (헥사고날 / 포트-어댑터)

```
                 ┌──────────────────────────── api (FastAPI) ────────────────────────────┐
  HTTP ─────────▶│ routers(student·professor·exam·meta) → schemas ↔ mappers, problem+json │
                 └───────────────────────────────────┬────────────────────────────────────┘
                                                     │ 유스케이스 호출
                 ┌───────────────────────── application ─────────────────────────────────┐
                 │ StartSession · SubmitTurnAnswer · RecordTap · CompleteSession          │
                 │ GetSession · GetReport · ListSessions · RecordJudgment · RecordFaceCheck│
                 │ CreatePairing · RedeemPairing · IngestFrame · RecordObservations        │
                 │ GetEvidence · GetFrame · GetAnswerAudio · SeedDemoSessions             │
                 │                                                                        │
                 │ ports(Protocol): SourceLoader · QuestionGenerator · FollowUpPolicy      │
                 │   AnswerEvaluator · SpeechTranscriber · IntegritySignalAnalyzer         │
                 │   WrittenStyleDetector · SessionRepository · AudioStore · FrameStore    │
                 │   PresenceTracker · PairingStore · ObservationLog · Clock · IdGenerator │
                 └───────────────▲───────────────────────────────────────▲────────────────┘
                                 │ 의존(안쪽으로만)                         │ 구현
                 ┌───────────── domain ──────────────┐   ┌──────────── infrastructure ─────────────┐
                 │ Submission·Anchor·Question·Turn   │   │ sources: 샘플 · PDF(pypdf) · GitHub(zip) │
                 │ Session 상태 머신 · TapTask        │   │ ai: Claude(질문·꼬리질문·평가·문체)       │
                 │ Verdict·Report·IntegritySignal    │   │     OpenAI STT · 규칙 기반 · fake        │
                 │ ExamMode·Channel·Observation      │   │ integrity: 규칙 기반 신호 분석기         │
                 │ Glossary  (프레임워크 의존 없음)   │   │ 메모리·파일 저장소 · 시계 · 토큰 · 시연 프레임  │
                 └───────────────────────────────────┘   └──────────────────────────────────────────┘
                                         ▲
                       container.py(컴포지션 루트) · main.py(create_app) · config.py
```

### 계층별 책임

| 계층 | 위치 | 책임 |
|---|---|---|
| domain | `app/domain` | 순수 엔티티·값 객체와 규칙. 세션·질문 상태 전이 표, 재녹음·순서·시간 제한 규칙, 앵커가 실제 위치인지 검증, 확인 권장 규칙. FastAPI·pydantic·SDK를 import하지 않는다. |
| application | `app/application` | 포트(작은 Protocol)와 유스케이스(한 클래스 = 한 사용 사례). 포트에만 의존한다. |
| infrastructure | `app/infrastructure` | 포트 구현: 로더, Claude/OpenAI 어댑터, 규칙 기반·fake 어댑터, 메모리 저장소. |
| api | `app/api` | 얇은 라우터, 요청·응답 스키마(도메인과 분리), 매퍼, 예외 → problem+json. |
| 조립 | `app/container.py`, `app/main.py`, `app/config.py` | 설정에 따라 어댑터를 고르고 주입. 바깥 → 안 import는 여기서만. |

### SOLID가 코드에 드러나는 곳

- **단일 책임**: 유스케이스마다 클래스 하나(`SubmitTurnAnswer`, `RecordTap` …). 평가(`AnswerEvaluator`)와 확인 신호(`IntegritySignalAnalyzer`)를 분리 — "이해했는가"와 "대면 확인이 필요한가"는 다른 질문이다.
- **개방-폐쇄**: 새 제출물 종류(예: Notion)는 `SourceLoader` 어댑터 + `SourceLoaderRegistry.register("notion", …)` 한 줄. 유스케이스는 손대지 않는다. 새 관찰 종류는 `ObservationKind` + 라벨 추가로 끝난다.
- **리스코프 치환**: fake 어댑터는 live 어댑터와 같은 계약을 지키는 진짜 대체물이다. Claude 어댑터도 실패하면 같은 포트의 규칙 기반 구현으로 넘어간다.
- **인터페이스 분리**: `FrameStore`/`PresenceTracker`/`PairingStore`/`ObservationLog`처럼 역할별로 작은 포트. 샘플 라이브러리는 `SourceLoader`와 `SampleCatalog` 두 포트를 따로 구현한다.
- **의존성 역전**: 유스케이스는 `Protocol`만 알고, 구현은 `container.py`가 주입한다. AI 묶음은 `AiToolkitProvider`로 고른다 — 질문은 세션 모드(live/demo)로, 답은 답 처리 방식(live/scripted)으로.

### 설계 메모

- **고빈도 데이터는 세션 밖에**: 프레임·접속 상태는 2~3초마다 들어오므로 세션 집합(낙관적 잠금 대상) 밖 저장소에 둔다. 답변 저장과 부딪히지 않는다.
- **질문 고정**: 모든 질문은 제출물의 실제 줄·문단을 가리킨다. Claude 결과는 앵커·탭 정답을 검증하고, 틀리면 1회 재요청 후 규칙 기반으로 보충한다.
- **꼬리질문**: 학생이 방금 한 말에서 표현을 인용해 즉석 생성(Haiku, 짧은 프롬프트, 6초 제한, 소요 시간 로그). 미리 받아 둔 답을 읽기 어렵게 만든다.
- **끼어들기**: 질문 생성 때 2~4개를 미리 만들어 내려보내, 클라이언트가 키워드 감지로 지연 없이 띄운다.
- **공정성**: 침묵·쉼·문체·끼어들기 뒤 멈춤은 같은 학생의 다른 턴과 비교한다. 원래 천천히 말하는 학생, 한 번만 오래 생각한 학생은 그것만으로 확인 권장이 되지 않는다(테스트로 고정). 재녹음은 참고용으로만 센다.
- **용어집**: 제출물 식별자를 음성 인식 힌트로 넘기고, `count words` → `count_words`처럼 전사본을 정규화한다.
- **체험 모드**: `mode=demo`는 질문을 늘 오프라인으로 낸다(시연 과제는 검수된 대본 질문, 그 밖은 규칙 기반). 답을 어떻게 다루는지는 세션마다 따로 정한다(`answers`): 시연 과제에 사람이 응시하면 서버의 실제 AI로 받아쓰기·꼬리질문·평가를 하고(`live`), 시드의 반 학생·낭독 시연(`relayed`)·과제 없이 `mode=demo`로 연 세션·실제 AI가 없는 서버는 대본으로 돈다(`scripted` — 라이브 시연 중 네트워크가 끊겨도 진행된다). live 쪽도 Claude 호출이 실패하면 규칙 기반으로 대체된다.

## 환경 변수

접두사 `SEOLMYEONG_`. `.env`도 읽는다. 전체 예시는 [`.env.example`](./.env.example).

| 변수 | 기본값 | 설명 |
|---|---|---|
| `SEOLMYEONG_AI_MODE` | `live` | `live` \| `fake`. live여도 키가 없는 포트만 fake로 대체하고 경고 로그를 남긴다 |
| `SEOLMYEONG_ANTHROPIC_API_KEY` (또는 `ANTHROPIC_API_KEY`) | — | 질문 생성·꼬리질문·평가 |
| `SEOLMYEONG_QUESTION_MODEL` | `claude-sonnet-5-5` | 질문 생성 |
| `SEOLMYEONG_EVALUATION_MODEL` | `claude-sonnet-5-5` | 답변 평가 |
| `SEOLMYEONG_FOLLOW_UP_MODEL` | `claude-haiku-5-5` | 꼬리질문(빠르게) |
| `SEOLMYEONG_STYLE_MODEL` / `SEOLMYEONG_LLM_STYLE_CHECK` | `claude-haiku-5-5` / `false` | 선택적 LLM 문체 판별(기본은 규칙 기반) |
| `SEOLMYEONG_ANTHROPIC_SERVER_FALLBACK` | `true` | Sonnet 호출에 서버 측 거절 폴백(beta `server-side-fallback-2026-07-01`, `fallbacks="default"`) |
| `SEOLMYEONG_ANTHROPIC_TIMEOUT_SEC` / `SEOLMYEONG_FOLLOW_UP_TIMEOUT_SEC` | `60` / `6` | 호출 제한 시간 |
| `SEOLMYEONG_OPENAI_API_KEY` (또는 `OPENAI_API_KEY`) | — | 음성 인식 |
| `SEOLMYEONG_STT_MODEL` | `gpt-4o-transcribe` | 음성 인식 모델 |
| `SEOLMYEONG_TYPED_FALLBACK` | (비움) | live 모드 타이핑 답변 허용. 비우면 막는다(음성 인식 키가 없어도 — 그때는 브라우저 받아쓰기를 쓴다). `true`로 명시할 때만 연다. `AI_MODE=fake`와 대본으로 도는 체험 세션(`answers: scripted`)은 늘 허용. 시연 과제에 직접 응시한 세션(`answers: live`)은 이 값을 따른다 |
| `SEOLMYEONG_MAIN_TIME_LIMIT_SEC` / `SEOLMYEONG_FOLLOW_UP_TIME_LIMIT_SEC` | `90` / `60` | 턴 제한 시간 |
| `SEOLMYEONG_ANSWER_GRACE_SEC` | `3` | 제한 시간 유예 |
| `SEOLMYEONG_MAX_RERECORDS_PER_QUESTION` | `1` | 질문당 재녹음 |
| `SEOLMYEONG_MAX_AUDIO_BYTES` / `SEOLMYEONG_MAX_UPLOAD_BYTES` / `SEOLMYEONG_MAX_FRAME_BYTES` | 15MB / 25MB / 2MB | 업로드 한도(제출 파일은 `MAX_UPLOAD_BYTES`) |
| `SEOLMYEONG_SOFFICE_PATH` / `SEOLMYEONG_CONVERT_TIMEOUT_SEC` | PATH의 soffice / `60` | 한글·워드·발표 → PDF 변환 |
| `SEOLMYEONG_PAGE_RENDER_PX` / `SEOLMYEONG_MAX_PAGES` / `SEOLMYEONG_MAX_PAGE_IMAGE_STORE_BYTES` | `1600` / `30` / 400MB | 쪽 그림 긴 변·쪽 수 한도·그림 보관 총량 |
| `SEOLMYEONG_MAX_AUDIO_STORE_BYTES` | 300MB | 녹음 보관 총량(넘으면 오래된 것부터 삭제) |
| `SEOLMYEONG_FRAMES_PER_CHANNEL` | `600` | 세션·채널별 보관 프레임 수 |
| `SEOLMYEONG_MAX_RECORDING_CHUNK_BYTES` / `SEOLMYEONG_MAX_RECORDING_SESSION_BYTES` / `SEOLMYEONG_MAX_RECORDING_STORE_BYTES` | 8MB / 400MB / 20GB | 응시 녹화 한도: 조각 하나 / 응시 하나 / 서버 전체(넘으면 413) |
| `SEOLMYEONG_RECORDING_AUTO_FINISH_SEC` | `600` | 마무리 요청이 오지 않은 녹화: 조각이 이 시간(초) 동안 오지 않으면 교수님이 볼 때 서버가 정리 |
| `SEOLMYEONG_RECORDING_REMUX` / `SEOLMYEONG_FFMPEG_PATH` | `true` / PATH의 ffmpeg | 녹화를 마무리할 때 ffmpeg로 옮겨 담을지(없으면 받은 그대로 보관) |
| `SEOLMYEONG_PAIR_URL_BASE` | (비움 = 자동) | 휴대폰이 여는 QR 주소 앞부분. 비우면 페어링을 요청한 PC 화면의 주소(`https://*.ts.net`·localhost·CORS 주소)로 만들고, 그 밖이면 `http://localhost:5173/pair` |
| `SEOLMYEONG_GITHUB_TOKEN` / `SEOLMYEONG_GITHUB_MAX_FILES` / `SEOLMYEONG_GITHUB_TIMEOUT_SEC` | — / `30` / `20` | GitHub 로더 |
| `SEOLMYEONG_CORS_ORIGINS` | `["http://localhost:5173","http://127.0.0.1:5173"]` | Vite 개발 서버 |
| `SEOLMYEONG_LOG_LEVEL` | `INFO` | 로그 수준 |
| `SEOLMYEONG_STORE` / `SEOLMYEONG_DATA_DIR` | `file` / `.data` | `file`이면 응시·과제·녹음을 디스크에 적어 다시 켜도 이어진다. `memory`는 켤 때마다 비어 있음 |
