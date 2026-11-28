# 넘겨줘 — 백엔드 (Backend)

자리를 옮기는 공무원에게 AI가 발령일까지 매일 몇 개씩 업무 문서를 짚어 묻고, 말로 답한 노하우를 후임자용 인수인계서로 만드는 서비스 **넘겨줘**의 API 서버입니다. AI는 질문만 하고, 노하우는 전임자의 것입니다.

- 공통 지침·기획서·SPEC: [docs](https://github.com/hackathon-202611-ai-kookjin-team/docs)
- 화면: [Frontend](https://github.com/hackathon-202611-ai-kookjin-team/Frontend)
- API 계약(기준): [`API.md`](./API.md) · 작업 규칙: [`CLAUDE.md`](./CLAUDE.md)

## 실행

두 저장소를 같은 폴더에 나란히 받습니다.

```bash
git clone https://github.com/hackathon-202611-ai-kookjin-team/Backend.git
git clone https://github.com/hackathon-202611-ai-kookjin-team/Frontend.git

cd Backend
cp .env.example .env      # 키는 팀 비공개 채널로만 공유. 비워 두면 시연 대본으로 동작
uv sync
uv run uvicorn app.main:app --port 8000 --reload --reload-dir app
```

다른 터미널에서 프론트엔드를 띄웁니다(Vite가 `/api`를 8000번으로 넘깁니다).

```bash
cd Frontend
pnpm install
pnpm dev --port 5173
```

http://localhost:5173 을 열고 "시연 시작하기"를 누릅니다. 서버는 `POST /api/demo/handover-seed`로 가상의 "○○구청 건축과 · 위반건축물 민원" 인수인계를 만들고(1·2일차 답을 미리 채움, 오늘은 3일차) 그 화면으로 갑니다. 시연 데이터는 [`sample_data/handover_demo`](./app/infrastructure/sources/sample_data/handover_demo/README.md)에 있습니다.

- 키가 있으면(`NEOMGYEOJWO_AI_MODE=live`, 기본) 업무 뽑기·질문·꼬리질문·정리·후임자 답·말로 고치기를 Claude가 하고, 시간 초과·실패·근거 검사 실패인 작업만 그때 대본 대역으로 넘어갑니다. 키가 없거나 `NEOMGYEOJWO_AI_MODE=fake`면 늘 대본 대역입니다. 지금 상태는 `GET /api/health`의 `ai`에 보입니다.
- OpenAI 키가 있으면 녹음 답을 서버가 받아쓰고(`gpt-transcribe`) 질문을 읽어 줍니다. 없으면 브라우저 받아쓰기만 쓰고 읽어 주기는 꺼집니다.
- 한글·워드·발표 파일을 쪽 그림으로 바꾸는 데 LibreOffice(`soffice`)가 필요합니다. 없으면 PDF·사진만 읽고, 그 밖의 문서는 `failed`로 표시됩니다(만들기는 계속).
- 한글(HWPX) 내보내기는 `tools/hwpx_engine`(rhwp)과 런타임(`~/.local/share/handover-rhwp/runtime`, `node`)이 있어야 합니다. 없으면 503 `EXPORT_UNAVAILABLE`.
- Swagger: <http://localhost:8000/docs>
- AI 사용량 추정: 서버에서 `uv run python -m app.usage_report`(사용량·비용은 API로 내보내지 않습니다).

팀 공유 백엔드는 도커로 띄웁니다: `docker compose up -d --build`(키는 이 폴더의 `.env`에서 읽고, 데이터는 볼륨에 남습니다).

## 검사

```bash
uv run pytest -q && uv run ruff check && uv run ruff format --check && uv run mypy app
```

전체 테스트(375개)가 20초 안팎입니다. 작업 중에는 `uv run pytest -q -k handover`로 넘겨줘 테스트만 돌려도 됩니다. 테스트는 네트워크를 쓰지 않습니다(스텁 클라이언트). PR 전에 모두 통과해야 합니다.

## 구조 (헥사고날 / 포트-어댑터)

```
  HTTP ──▶ api        routers(handovers·meta) → schemas_handover, 예외 → problem+json
             │ 유스케이스 호출
           application HandoverService(만들기·계획·시작·답하기·고치기·승인·후임자·내보내기)
             │          QuestionSpeech(질문 읽어 주기 보관소)
             │          ports: handover_ports(저장소·AI·문서 쪽·받아쓰기·읽어 주기·내보내기·시연 데이터)
             │                 ports(시계·id·토큰·쪽 그림·소리·사용량 장부)
           domain      Handover(단계·질문·답·문장·근거) · grounding(근거 검사) · privacy(가리기)
             ▲ 구현
           infrastructure  ai: Claude(claude_handover) · 대역 전환(handover_fallback) · 대본(scripted_handover)
                               OpenAI 받아쓰기·읽어 주기 · HWPX 내보내기(rhwp)
                           sources/pages: PDF·한글·워드·사진 → 쪽 그림 + 쪽 글자 + 상자
                           메모리·파일 저장소 · 사용량 장부 · 시계·토큰

  container.py(컴포지션 루트) · main.py(create_app) · config.py(설정)
```

| 계층 | 위치 | 책임 |
|---|---|---|
| domain | `app/domain` | 순수 엔티티·값 객체와 규칙: 인수인계 단계·날짜 배분, 질문·꼬리질문 규칙, 문장과 근거, 근거 검사, 개인정보 가리기. FastAPI·pydantic·SDK를 import하지 않는다. |
| application | `app/application` | 포트(작은 Protocol)와 유스케이스. 포트에만 의존한다. 토큰 확인도 유스케이스가 한다. |
| infrastructure | `app/infrastructure` | 포트 구현: Claude·OpenAI 어댑터, 대본 대역, 문서 변환, 메모리·파일 저장소, 사용량 장부. |
| api | `app/api` | 얇은 라우터, 요청·응답 스키마(도메인과 분리), 예외 → problem+json. |
| 조립 | `app/container.py`, `app/main.py`, `app/config.py` | 설정에 따라 어댑터를 고르고 주입. 바깥 → 안 import는 여기서만. |

### 설계 메모

- **사실 확인은 코드가 한다**: 질문·꼬리질문·인수인계서 문장·후임자 답·말로 고친 문장의 숫자·날짜·부서·직책·사람은 근거(답·올린 문서)에 있어야 한다(`app/domain/grounding.py`). 걸리면 한 번 다시 만들고, 그래도 걸리면 대역 또는 답 원문(`raw`)으로.
- **대역 전환**: 실제 AI 호출은 작업마다 시간 제한이 있고(`handover_fallback`), 넘거나 실패하면 그 작업만 대본 대역으로 넘어간다 — 시연 중 네트워크가 끊겨도 흐름이 같다.
- **질문은 문서의 한 곳을 짚는다**: 질문의 `anchor.excerpt`가 들어 있는 쪽 위 상자를 서버가 찾아 화면이 그 자리를 그린다.
- **모르면 넘긴다**: 후임자 질문에 근거 문장이 없으면 답하지 않고 전임자의 오늘 질문으로 넘긴다.

## 환경 변수

접두사 `NEOMGYEOJWO_`. `.env`도 읽는다. 전체 예시는 [`.env.example`](./.env.example).

예전 접두사 `SEOLMYEONG_`(이전 프로젝트 이름)도 그대로 읽으므로 옛 `.env`를 고치지 않아도 됩니다. 같은 설정이 두 이름으로 다 있으면 새 이름이 이깁니다.

| 변수 | 기본값 | 설명 |
|---|---|---|
| `NEOMGYEOJWO_AI_MODE` | `live` | `live` \| `fake`. live여도 키가 없으면 그 부분만 대역으로 돌고 경고를 남긴다 |
| `NEOMGYEOJWO_ANTHROPIC_API_KEY` (또는 `ANTHROPIC_API_KEY`) | — | 넘겨줘 AI |
| `NEOMGYEOJWO_QUESTION_MODEL` | `claude-sonnet-5-5` | 업무 뽑기·질문 만들기 |
| `NEOMGYEOJWO_FOLLOW_UP_MODEL` | `claude-haiku-5-5` | 꼬리질문·후임자 답(빠르게) |
| `NEOMGYEOJWO_EVALUATION_MODEL` | `claude-sonnet-5-5` | 인수인계서 정리 |
| `NEOMGYEOJWO_HANDOVER_VOICE_EDIT_MODEL` / `NEOMGYEOJWO_HANDOVER_VOICE_EDIT_TIMEOUT` | `claude-haiku-5-5` / `8` | 말로 고치기 |
| `NEOMGYEOJWO_HANDOVER_TASKS_TIMEOUT_SEC` / `…_QUESTIONS_…` / `…_SUMMARY_…` / `…_ANSWER_…` | `25` / `35` / `15` / `15` | 작업별 제한 시간(넘으면 대본 대역, API.md §8-9) |
| `NEOMGYEOJWO_FOLLOW_UP_TIMEOUT_SEC` / `NEOMGYEOJWO_ANTHROPIC_TIMEOUT_SEC` | `6` / `60` | 꼬리질문 제한 시간 / Claude 호출 하나의 제한 시간 |
| `NEOMGYEOJWO_ANTHROPIC_SERVER_FALLBACK` / `NEOMGYEOJWO_ANTHROPIC_MAX_CONCURRENCY` | `true` / `8` | 서버 측 거절 폴백(beta) / 동시 호출 수 |
| `NEOMGYEOJWO_OPENAI_API_KEY` (또는 `OPENAI_API_KEY`) | — | 음성 인식·읽어 주기 |
| `NEOMGYEOJWO_STT_MODEL` / `NEOMGYEOJWO_STT_TIMEOUT_SEC` | `gpt-transcribe` / `8` | 받아쓰기(넘기면 브라우저 받아쓰기로) |
| `NEOMGYEOJWO_TTS_ENABLED` / `_MODEL` / `_VOICE` / `_TIMEOUT_SEC` | `true` / `gpt-4o-mini-tts` / `marin` / `10` | 질문 읽어 주기 |
| `NEOMGYEOJWO_MAX_AUDIO_BYTES` / `NEOMGYEOJWO_MAX_UPLOAD_BYTES` | 15MB / 25MB | 녹음·올린 문서 한도 |
| `NEOMGYEOJWO_SOFFICE_PATH` / `NEOMGYEOJWO_CONVERT_TIMEOUT_SEC` | PATH의 soffice / `60` | 한글·워드·발표 → PDF |
| `NEOMGYEOJWO_PAGE_RENDER_PX` / `NEOMGYEOJWO_MAX_PAGES` / `NEOMGYEOJWO_MAX_PAGE_IMAGE_STORE_BYTES` | `1600` / `30` / 400MB | 쪽 그림 긴 변·쪽 수·그림 보관 총량 |
| `NEOMGYEOJWO_HANDOVER_HWPX_ENGINE_DIR` / `_RUNTIME_DIR` / `_NODE` / `_TIMEOUT` | `tools/hwpx_engine` / 자동 / `node` / `30` | HWPX 내보내기 |
| `NEOMGYEOJWO_STORE` / `NEOMGYEOJWO_DATA_DIR` | `file` / `.data` | `file`이면 디스크에 적어 다시 켜도 이어진다. `memory`는 켤 때마다 비어 있음 |
| `NEOMGYEOJWO_USAGE_LEDGER_PATH` / `NEOMGYEOJWO_CREDIT_START_USD` | `.usage/ledger.jsonl` / `200` | 사용량 장부·추정 잔액 시작 금액 |
| `NEOMGYEOJWO_CORS_ORIGINS` | `["http://localhost:5173","http://127.0.0.1:5173"]` | Vite 개발 서버 |
| `NEOMGYEOJWO_LOG_LEVEL` | `INFO` | 로그 수준 |
