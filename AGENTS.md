# 넘겨줘 — 백엔드 지침 (AGENTS.md는 CLAUDE.md와 같은 내용이다. 고칠 때는 CLAUDE.md를 고치고 복사한다)

> 원본: [docs/CLAUDE.md](https://github.com/hackathon-202611-ai-kookjin-team/docs/blob/main/CLAUDE.md) — 바꾸려면 원본부터 고치고 두 코드 저장소(Backend·Frontend)의 `CLAUDE.md`·`AGENTS.md`에 같은 날 반영

## 바꾸지 않는 원칙
무엇을 만드는지는 [docs의 기획서](https://github.com/hackathon-202611-ai-kookjin-team/docs/blob/main/design/넘겨줘_기획서.md)가 기준이다.

1. **AI는 질문만 잘한다.** 전임자가 말하지 않은 노하우는 만들지 않는다. 화면 문구: "AI는 질문만 합니다. 노하우는 전임자의 것입니다."
2. **모든 문장은 실제 답과 연결된다.** 인수인계서의 문장마다 근거가 된 답(답 ID·녹음 위치)을 붙인다. 전임자가 고친 문장은 "전임자 수정"으로 표시하고 원래 답과의 연결을 유지한다.
3. **사실 확인은 코드가 한다.** AI는 물을 자리를 찾고 답을 정리만 한다. 문장·질문에 나오는 숫자·부서명·사람·날짜는 근거 답이나 올린 문서에 실제로 있어야 하고, 없으면 버리고 다시 만든다. 검사를 끄거나 우회하지 않는다.
4. **승인은 전임자가 한다.** 인수인계서는 전임자가 확인하고 승인해야 후임자에게 넘어간다. 빈 업무·항목은 숨기지 않고 경고한다.
5. **모르면 넘긴다.** 후임자 질문에 근거 문장이 없으면 답을 지어내지 않고 "전임자에게 물어보기"로 넘긴다.
6. **질문은 문서의 한 곳을 짚는다.** 모든 질문은 문서의 특정 문장을 근거로 갖고, 화면이 그 문장을 짚어 보여 준다(쪽·줄 번호로 말하지 않는다). 업무마다 예외·사람·일정·실수·실무 다섯 유형을 골고루 묻고, 지엽적인 트집은 잡지 않는다.
7. **검사가 아니라 인터뷰.** 말투는 받아서 묻는다("그런 예외도 있었군요, 그때는…"). 꼬리질문은 방금 한 말을 인용해 질문당 최대 2회, 답이 "없어요"면 더 묻지 않는다.
8. **일을 늘리지 않는다.** 원래 써야 하는 인수인계서를 짧게 만드는 서비스다. 기획서 4장의 "오늘" 범위를 먼저 끝낸다. 새 기능·새 화면·새 모드는 **팀장이 승인하면** 넣을 수 있다. 대회 중에는 05:00 코드 멈춤 전까지, 시연 흐름(P0: 시연 모드·다음 날로 넘기기 포함)을 깨지 않는 선에서만.

아래는 이 저장소(백엔드)에만 해당하는 규칙이다. 화면 쪽은 [Frontend](https://github.com/hackathon-202611-ai-kookjin-team/Frontend).

## 구조(헥사고날)
- `app/domain` — 엔티티·값 객체·규칙(인수인계 단계·날짜 배분, 질문·꼬리질문, 문장과 근거, 근거 검사 `grounding.py`, 개인정보 가리기 `privacy.py`). 외부 의존 없음.
- `app/application` — 포트(`ports.py`·`handover_ports.py`)와 유스케이스(`use_cases/handover.py`의 `HandoverService`, 질문 읽어 주기 `use_cases/speech.py`). AI·저장소·파일 변환은 포트 뒤에.
- `app/infrastructure` — 어댑터: `ai/`(Claude `claude_handover`·대역 전환 `handover_fallback`·대본 `scripted_handover`·OpenAI 받아쓰기·읽어 주기·HWPX 내보내기), `sources/pages/`(PDF·한글·워드·PPT·사진 → 쪽 그림·쪽 글자·상자), 저장소, 사용량 기록.
- `app/api` — 스키마·라우터(`routers/handovers.py`, 상태 확인 `routers/meta.py`)·예외 → problem+json. **API를 바꾸면 `API.md`를 같이 고친다.**

## AI 규칙
- 모델과 설정은 `.env`(`NEOMGYEOJWO_*`). 실제 키가 없으면 해당 기능만 대본 대역으로 대체된다(`GET /api/health`의 `ai`).
- 예전 설정 이름 `SEOLMYEONG_*`(이전 프로젝트 이름)도 그대로 읽는다 — 팀원의 옛 `.env`를 고치지 않아도 된다. 같은 설정이 두 이름으로 다 있으면 새 이름이 이긴다(`app/config.py`). 새로 적을 때는 새 이름을 쓴다.
- 실제 AI 작업(업무 뽑기·질문·꼬리질문·정리·후임자 답·말로 고치기)은 작업마다 시간 제한이 있고, 넘거나 실패하면 그 작업만 대본 대역으로 넘어간다(`handover_fallback`, API.md §8-9).
- **근거 검사는 끄지 않는다**: 질문·꼬리질문·인수인계서 문장·후임자 답·말로 고친 문장의 숫자·날짜·인용 용어·부서명·직책·사람은 근거(답·올린 문서)에 있어야 한다. 실패하면 한 번 다시 만들고, 그래도 안 되면 대역이나 답 원문(`raw`)으로.
- 프롬프트의 예시 문장이 출력 품질을 결정한다. 예시를 바꾸면 시연 데이터로 실제 결과를 확인한다.
- 모든 Anthropic·OpenAI 호출은 사용량 기록(`.usage/ledger.jsonl`)에 남는다. 확인은 서버에서 `uv run python -m app.usage_report`. **사용량·비용은 API로 내보내지 않는다.**
- 음성(OpenAI): 받아쓰기는 `gpt-transcribe`에 `languages`·`keywords`만 보낸다 — **용어를 자유 글 `prompt`로 주지 않는다**(`gpt-4o-transcribe`는 침묵 녹음에서 그 용어로 답을 지어냈다). 질문 읽어 주기는 문장 그대로 읽고(낱말을 더하지 않는다), 실패해도 인터뷰는 글로 계속된다. 음성 호출도 장부에 남는다.

## 저장소
- 포트(`HandoverRepository`·`PageImageStore`·`SpeechStore`) 뒤에 메모리 구현(`handover_store.py`·`page_images.py`·`persistence.py`)과 디스크 구현(`file_stores.py`)이 있다. `NEOMGYEOJWO_STORE=file`(기본)이면 `.data/`에 항목마다 파일 하나를 원자적으로(임시 파일 → 이름 바꾸기) 적고, 켤 때 읽는다. 테스트는 `memory`.
- `.data/`는 커밋하지 않는다(`.gitignore`). 파일에는 데이터클래스를 필드 이름과 함께 적는다. **저장되는 데이터클래스에 필드를 더할 때는 반드시 기본값을 둔다** — 옛 파일은 그 기본값으로 읽히고, 없어진 필드의 값은 버려진다(코드가 바뀌어도 데이터를 통째로 잃지 않는다). 그래도 못 읽는 파일은 그 파일만 `_broken/`으로 옮긴다. 깨끗이 시작하려면 서버를 끄고 `.data/`를 지운다.

## 시연 데이터
`POST /api/demo/handover-seed`는 가상의 "○○구청 건축과 · 위반건축물 민원" 인수인계를 하나 만든다(업무분장표·처리지침, 1·2일차 답을 미리 채움, 오늘은 3일차). 이미 있으면 그대로 돌려주고(200), `?reset=true`일 때만 시드가 만든 것을 바꿔 끼운다. 실존 기관·인물이 아니다. 시연 대본과 문서는 `app/infrastructure/sources/sample_data/handover_demo/`(`demo.json`, 만드는 법은 그 폴더의 `README.md`) — 고치면 `uv run pytest -q tests/infrastructure/test_handover_demo_data.py`.

## 작업 규칙
- **커밋**: `<type>: <한국어 제목>` + 빈 줄 + 본문(무엇을·왜, `-` 목록). 타입은 `feat` `fix` `refactor` `docs` `test` `chore` `perf` `style`. 이모지(gitmoji)는 붙이지 않는다. 한 커밋 = 한 가지 변경. AI 도구 흔적(Co-Authored-By, "Generated with" 등)을 남기지 않는다.
- **브랜치**: `feat/<영역>-<내용>`, `fix/...`. main에 직접 푸시하지 않고 PR로 합친다. 검사가 통과하면 **기다리지 말고 본인이 바로 합친다**(작게 자주). 합치기 전에 `git pull --rebase origin main`. 이미 올라간 커밋은 덮어쓰지 않고(강제 푸시 금지) 새 커밋으로 고친다.
- **API 바꾸기는 한 사람이 끝까지**: API·데이터 모양을 바꾸는 사람이 Backend `API.md` → 백엔드 코드 → 프론트 `src/domain/types.ts`까지 **한 번에** 고친다(두 저장소 PR을 서로 링크). 백엔드 응답 필드 이름이 기준. 바꿨으면 팀 채팅에 한 줄 알린다.
- **누구나 어느 저장소든 고친다**: 해커톤 동안 역할은 "주로 맡는 일"이지 경계가 아니다. 프론트·백엔드·문서 어디든 필요한 것은 이슈로 미루지 말고 직접 고친다. 공통 파일(`API.md`·`app/api/schemas*.py`·라우터 등록·`src/domain/types.ts`·`global.css`)도 바꾸는 사람이 고친다. 같은 파일을 여러 명이 고칠 수 있으니 자주 pull하고 작게 합친다. 직접 못 할 때만 그 저장소에 이슈를 남긴다(양식: `.github`의 "다른 영역에 요청"). AI 도구로 작업할 때도 시작 전에 열린 이슈를 먼저 읽는다.
- **검사**: PR 전에 `uv run pytest -q && uv run ruff check && uv run ruff format --check && uv run mypy app`(전체 테스트 375개, 20초 안팎). 작업 중에는 `uv run pytest -q -k handover`로 넘겨줘 테스트만 돌려도 된다. 넘겨줘 테스트 파일 이름에는 `handover`를 넣는다(`test_handover*.py`, 그래야 `-k handover`에 잡힌다). 테스트는 네트워크를 쓰지 않는다(스텁 클라이언트). 통과해야 PR.
- 기획서(`design/넘겨줘_기획서.md`)와 역할 분담(`역할_분담.md`)은 [docs](https://github.com/hackathon-202611-ai-kookjin-team/docs)에 있다.
- **비밀**: `.env`, API 키, `.usage/`, `.data/`는 커밋하지 않는다.
