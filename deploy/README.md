# 넘겨줘 미니 서버 배포

백엔드(FastAPI + LibreOffice + rhwp 엔진)와 화면(Caddy)을 Docker Compose로 띄우고, HTTPS는 Tailscale Serve로 연다.
브라우저는 HTTPS(또는 localhost)에서만 마이크를 열어 주므로 `http://서버IP`로는 말로 답하기·말로 고치기가 안 된다.

## 처음 한 번
```bash
mkdir -p ~/neomgyeojwo && cd ~/neomgyeojwo
git clone https://github.com/hackathon-202611-ai-kookjin-team/Backend.git
git clone https://github.com/hackathon-202611-ai-kookjin-team/Frontend.git
# 1) 키: Backend/.env (커밋 금지, chmod 600). 실제 AI면 SEOLMYEONG_AI_MODE=live + 키, 키 없이 대본이면 fake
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

## 끄기
```bash
docker compose -f deploy/compose.yaml down
sudo tailscale serve --https=443 off
```
