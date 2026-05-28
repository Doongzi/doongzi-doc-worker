#!/usr/bin/env bash
# scripts/env-guard.sh
# 같은 워커가 다른 ENV로 이미 떠있으면 명령 전체를 거부한다.
# active task 검사는 생략 — task status는 sweeper + heartbeat로 정리되므로
# down 시 진행 중 task가 stale로 빠지더라도 sweeper가 회수한다.
#
# Usage: env-guard.sh <worker> <env>
#   worker: clause | ocr | ledger
#   env:    local  | dev | prod
#
# 동작:
#   - "<worker>-<env>" 와 다른 ENV 의 같은 워커 compose project 가 떠있으면 exit 1
#   - 그 외 (같은 ENV 가 떠있거나 아무것도 없으면) exit 0 → up 명령으로 진행

set -euo pipefail

worker="${1:?usage: env-guard.sh <worker> <env>}"
new_env="${2:?usage: env-guard.sh <worker> <env>}"
target="${worker}-${new_env}"

# 떠있는 compose project 중 "<worker>-*" 이고 target 이 아닌 것
# (`docker ps --format '{{index .Labels ...}}'` 는 docker v29부터 .Labels 가
#  map 아닌 slice 가 되면서 template 에러를 뱉어 가드가 무력화됐던 적 있음.
#  `docker compose ls --quiet` 는 떠있는 project 이름만 한 줄씩 반환해서 안정적.)
conflicts=$(
  docker compose ls --quiet 2>/dev/null \
    | awk -v w="$worker" -v t="$target" '$0 ~ "^"w"-" && $0 != t'
) || true

if [ -n "$conflicts" ]; then
  echo "[env-guard] '$worker' 워커가 다른 ENV로 이미 떠있습니다:" >&2
  while IFS= read -r p; do
    other="${p#${worker}-}"
    echo "  - $p  (down 명령: make ${worker}-down ENV=${other})" >&2
  done <<< "$conflicts"
  exit 1
fi

exit 0
