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
8. **일을 늘리지 않는다.** 원래 써야 하는 인수인계서를 짧게 만드는 서비스다. 기획서 4장의 "오늘" 범위를 먼저 끝내고, 새 기능·새 모드는 팀 합의 없이 넣지 않는다.

아래는 이 저장소(백엔드)에만 해당하는 규칙이다. 화면 쪽은 [Frontend](https://github.com/hackathon-202611-ai-kookjin-team/Frontend).

> 아래 구조·규칙 설명은 설명해봐에서 가져온 지금 코드 기준이다. 넘겨줘 기능을 만들면서 함께 고친다.

## 구조(헥사고날)
- `app/domain` — 엔티티·값 객체·규칙(세션 상태, 앵커, 루브릭, 판정). 외부 의존 없음.
- `app/application` — 포트(`ports.py`)와 유스케이스. AI·저장소·파일 변환은 포트 뒤에.
- `app/infrastructure` — 어댑터: `ai/`(Claude 실제·시연 대본·규칙 기반), `sources/`(PDF·한글·워드·PPT·사진 → 쪽 그림, 깃허브 저장소 지도), 저장소, 사용량 기록.
- `app/api` — 스키마·매퍼·라우터. **API를 바꾸면 `API.md`를 같이 고친다.**

## AI 규칙
- 모델과 설정은 `.env`(`SEOLMYEONG_*`). 실제 키가 없으면 해당 기능만 시연용으로 대체된다.
- 설정 이름 `SEOLMYEONG_*`은 이전 프로젝트(설명해봐) 이름이다. 넘겨줘에서도 그대로 쓰고 대회 뒤에 바꾼다(바꾸면 팀원마다 `.env`를 고쳐야 하고, 놓치면 키를 못 읽어 오류 없이 시연용으로 돈다).
- 질문 생성은 교수의 루브릭·출제 틀을 따르고, 후보를 스스로 거른다(중요도·본인만 답할 수 있음·지엽적 여부).
- **근거 검사는 끄지 않는다**: 질문·탭·꼬리질문·평가 요약의 숫자·인용 용어·코드 이름은 제출물/답변에 있어야 한다. 실패하면 다시 만들고, 그래도 안 되면 버리거나 `review.flags`에 "근거 확인 필요".
- 프롬프트의 예시 문장이 출력 품질을 결정한다. 예시를 바꾸면 시연 과제로 실제 결과를 확인한다.
- 모든 Anthropic 호출은 사용량 기록(`.usage/ledger.jsonl`)에 남는다. 확인은 서버에서 `uv run python -m app.usage_report`. **사용량·비용은 API로 내보내지 않는다**(`GET /api/usage`는 기본 404, `SEOLMYEONG_USAGE_API_ENABLED=true` + 교수 토큰일 때만).
- 음성(OpenAI): 받아쓰기는 `gpt-transcribe`에 `languages`·`keywords`만 보낸다 — **용어집을 자유 글 `prompt`로 주지 않는다**(`gpt-4o-transcribe`는 침묵 녹음에서 그 용어로 답을 지어냈다). 질문 읽어 주기는 문장 그대로 읽고(낱말을 더하지 않는다), 실패해도 시험은 글로 계속된다. 음성 호출도 장부에 남는다.

## 저장소
- 포트(`SessionRepository`·`AssignmentRepository`·`ProfileStore`·`AudioStore`·`PageImageStore`·`FrameStore`·`ObservationLog`) 뒤에 메모리 구현(`persistence.py` 등)과 디스크 구현(`file_stores.py`)이 있다. `SEOLMYEONG_STORE=file`(기본)이면 `.data/`에 항목마다 파일 하나를 원자적으로(임시 파일 → 이름 바꾸기) 적고, 켤 때 읽는다. 테스트는 `memory`.
- `.data/`는 커밋하지 않는다(`.gitignore`). 파일에는 데이터클래스를 필드 이름과 함께 적는다. **저장되는 데이터클래스에 필드를 더할 때는 반드시 기본값을 둔다** — 옛 파일은 그 기본값으로 읽히고, 없어진 필드의 값은 버려진다(코드가 바뀌어도 데이터를 통째로 잃지 않는다). 그래도 못 읽는 파일은 그 파일만 `_broken/`으로 옮긴다. 깨끗이 시작하려면 서버를 끄고 `.data/`를 지운다.

## 시연 데이터
`POST /api/demo/seed`는 시연 과제 5개(간호·화학·경영·수학 손풀이·코드)를 채운다. 이미 있으면 그대로 둔다(id가 바뀌지 않는다 — 수업 중 QR이 끊기지 않게). `?reset=true`일 때만 앞서 시드가 만든 과제(`Assignment.demo_seed`)와 그 시연 세션을 바꿔 끼운다(교수가 만든 것은 그대로). 교수 프로필이 비어 있으면 가상의 시연 프로필(`한빛대학교`·`김지원 교수`, 실존하지 않음)을 채운다. 시연 대본은 `sample_data/*/demo.json` — 고치면 `node tools/sample_builder/validate.mjs`.

## 작업 규칙
- **커밋**: `<type>: <한국어 제목>` + 빈 줄 + 본문(무엇을·왜, `-` 목록). 타입은 `feat` `fix` `refactor` `docs` `test` `chore` `perf` `style`. 이모지(gitmoji)는 붙이지 않는다. 한 커밋 = 한 가지 변경. AI 도구 흔적(Co-Authored-By, "Generated with" 등)을 남기지 않는다.
- **브랜치**: `feat/<영역>-<내용>`, `fix/...`. main에 직접 푸시하지 않고 PR로 합친다. 검사가 통과하면 **기다리지 말고 본인이 바로 합친다**(작게 자주). 합치기 전에 `git pull --rebase origin main`. 이미 올라간 커밋은 덮어쓰지 않고(강제 푸시 금지) 새 커밋으로 고친다.
- **API 바꾸기는 한 사람이 끝까지**: API·데이터 모양을 바꾸는 사람이 Backend `API.md` → 백엔드 코드 → 프론트 `src/domain/types.ts`까지 **한 번에** 고친다(두 저장소 PR을 서로 링크). 백엔드 응답 필드 이름이 기준. 바꿨으면 팀 채팅에 한 줄 알린다.
- **누구나 어느 저장소든 고친다**: 해커톤 동안 역할은 "주로 맡는 일"이지 경계가 아니다. 프론트·백엔드·문서 어디든 필요한 것은 이슈로 미루지 말고 직접 고친다. 공통 파일(`API.md`·`app/api/schemas*.py`·라우터 등록·`src/domain/types.ts`·`global.css`)도 바꾸는 사람이 고친다. 같은 파일을 여러 명이 고칠 수 있으니 자주 pull하고 작게 합친다. 직접 못 할 때만 그 저장소에 이슈를 남긴다(양식: `.github`의 "다른 영역에 요청"). AI 도구로 작업할 때도 시작 전에 열린 이슈를 먼저 읽는다.
- **검사**: 작업 중·PR 전에 `uv run pytest -q -k handover && uv run ruff check && uv run ruff format --check && uv run mypy app`(넘겨줘 테스트만, 5초 안팎). 전체 `uv run pytest -q`(약 12분, 설명해봐 테스트 포함)는 설명해봐와 함께 쓰는 공통 파일(`app/main.py`·`app/container.py`·`app/api/errors.py`·`app/application/ports.py`·`app/domain/grounding.py`·`app/config.py` 등)을 고쳤을 때와 05:00 코드 멈춤 전에 한 번만 돌린다. 넘겨줘 테스트 파일 이름에는 `handover`를 넣는다(`test_handover*.py`, 그래야 `-k handover`에 잡힌다). 테스트는 네트워크를 쓰지 않는다(스텁 클라이언트). 통과해야 PR.
- 기획서(`design/넘겨줘_기획서.md`)와 역할 분담(`역할_분담.md`)은 [docs](https://github.com/hackathon-202611-ai-kookjin-team/docs)에 있다.
- **비밀**: `.env`, API 키, `.usage/`, `.data/`는 커밋하지 않는다.
