#!/usr/bin/env bash
# 넘겨줘 자동 반영: Backend·Frontend의 main에 새 커밋이 있으면 받아서 다시 빌드하고 띄운다.
# systemd 타이머(deploy/systemd/)가 90초마다 부른다. 직접 불러도 된다.
#   멈추기(리허설·녹화 중):  touch ~/neomgyeojwo/FREEZE    다시 켜기: rm ~/neomgyeojwo/FREEZE
#   기록:                    tail -f ~/neomgyeojwo/auto-deploy.log
set -uo pipefail
ROOT="${NEOMGYEOJWO_ROOT:-$HOME/neomgyeojwo}"
LOG="$ROOT/auto-deploy.log"
COMPOSE=(docker compose -f "$ROOT/Backend/deploy/compose.yaml")
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }

exec 9>"$ROOT/.auto-deploy.lock"
flock -n 9 || exit 0                      # 앞선 반영이 아직 빌드 중이면 이번 차례는 건너뛴다
[ -e "$ROOT/FREEZE" ] && exit 0           # 멈춤 스위치

changed=()
for repo in Backend Frontend; do
  dir="$ROOT/$repo"
  if ! git -C "$dir" fetch -q origin main 2>>"$LOG"; then log "$repo: fetch 실패"; exit 1; fi
  [ "$(git -C "$dir" rev-parse HEAD)" = "$(git -C "$dir" rev-parse origin/main)" ] && continue
  if git -C "$dir" checkout -q main && git -C "$dir" merge -q --ff-only origin/main 2>>"$LOG"; then
    changed+=("$repo $(git -C "$dir" log --oneline -1 | cut -c1-70)")
  else
    log "$repo: main으로 빨리 감기 실패(서버에서 고친 파일이 있는지 확인)"; exit 1
  fi
done
[ ${#changed[@]} -eq 0 ] && exit 0

for c in "${changed[@]}"; do log "새 커밋: $c"; done
# 빌드가 성공했을 때만 컨테이너를 바꾼다. 실패하면 지금 돌던 컨테이너가 그대로 남는다.
if "${COMPOSE[@]}" build >>"$LOG" 2>&1; then
  if "${COMPOSE[@]}" up -d >>"$LOG" 2>&1; then log "반영 완료"; else log "up 실패"; fi
else
  log "빌드 실패 → 이전 컨테이너 유지(다음 새 커밋에서 다시 시도)"
fi
# 기록이 너무 길어지지 않게 마지막 3000줄만 남긴다
tail -n 3000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
