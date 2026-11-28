# 넘겨줘 미니 서버 배포

백엔드(FastAPI + LibreOffice + rhwp 엔진)와 화면(Caddy)을 Docker Compose로 띄우고, HTTPS는 Tailscale Serve로 연다.
브라우저는 HTTPS(또는 localhost)에서만 마이크를 열어 주므로 `http://서버IP`로는 말로 답하기·말로 고치기가 안 된다.

## 처음 한 번
```bash
mkdir -p ~/neomgyeojwo && cd ~/neomgyeojwo
git clone https://github.com/hackathon-202611-ai-kookjin-team/Backend.git
git clone https://github.com/hackathon-202611-ai-kookjin-team/Frontend.git
# 1) 키: Backend/.env (커밋 금지, chmod 600). 실제 AI면 NEOMGYEOJWO_AI_MODE=live + 키, 키 없이 대본이면 fake (옛 이름 SEOLMYEONG_*도 그대로 읽어요)
# 2) rhwp 런타임: TalkDoc rhwp 0.8.7 빌드 폴더(rhwp.js, rhwp_bg.wasm …)를 ~/.local/share/handover-rhwp/runtime 에
#    (다른 곳이면 RHWP_RUNTIME_DIR=/경로 를 붙여 켠다)
```

## 켜기 · 다시 켜기
```bash
cd ~/neomgyeojwo/Backend && git pull && (cd ../Frontend && git pull)
docker compose -f deploy/compose.yaml up -d --build
sudo tailscale serve --bg 8080        # 처음 한 번. https://<기기>.<tailnet>.ts.net → 127.0.0.1:8080
```
- 확인: `curl -s localhost:8080/api/health`, 브라우저에서 `https://<기기>.<tailnet>.ts.net/handover`
- 시연 시드: 화면의 시연 시작, 또는 `curl -X POST localhost:8080/api/demo/handover-seed`
- 데이터는 볼륨 `neomgyeojwo_data`에 남는다. 처음부터 다시: `docker compose -f deploy/compose.yaml down -v`

## 밖에서도 열기(Tailscale Funnel) — 심사위원용
같은 `https://<기기>.<tailnet>.ts.net` 주소를 인터넷에 공개한다. 링크만 있으면 누구나 실제 AI를 쓰므로 **시연·심사 시간에만** 켜고, Anthropic·OpenAI 콘솔에 사용 한도를 걸어 둔다.
```bash
sudo tailscale funnel --bg 8080       # 켜기(처음이면 tailnet에서 Funnel 허용 링크가 나온다)
sudo tailscale funnel status          # 상태
sudo tailscale funnel --https=443 off # 닫기(팀만 쓰려면 다시 sudo tailscale serve --bg 8080)
```
- 공개해도 넘겨줘 경로는 인수인계마다 토큰(`X-Handover-Token`)으로 잠겨 있다. 공개 전에 `/api/health`의 `warnings`를 확인한다.

## 끄기
```bash
docker compose -f deploy/compose.yaml down
sudo tailscale serve --https=443 off
```
