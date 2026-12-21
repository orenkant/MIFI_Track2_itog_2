#!/usr/bin/env bash
# Ручной откат образов. Использование:
#   scripts/rollback.sh <overlay>                       - на прошлую ревизию из истории
#   scripts/rollback.sh <overlay> <образ api> <образ frontend>
# Откат идёт через рендер overlay и kubectl apply, а не rollout undo: так аннотация
# last-applied совпадает с тем, что запущено, и следующий деплой применится корректно.
# Перед откатом снимает незавершённый canary. После - проверка через Gateway,
# если задан BASE_URL.
set -euo pipefail

OVERLAY="${1:?overlay}"
cd "$(dirname "$0")/.."
API=credit-scoring-api
FRONTEND=credit-scoring-frontend

NS="$(kubectl kustomize "deployment/kubernetes/overlays/$OVERLAY" |
    sed -n 's/^  namespace: //p' | head -1)"
k() { kubectl -n "$NS" "$@"; }

# образ из ReplicaSet с предпоследней ревизией; если истории нет - текущий
previous_image() {
    k get rs -l "app=$1" -o json | jq -r --arg owner "$1" '
      [.items[]
        | select(.metadata.ownerReferences[0].name == $owner)
        | {rev: (.metadata.annotations["deployment.kubernetes.io/revision"] | tonumber),
           image: .spec.template.spec.containers[0].image}]
      | sort_by(.rev) | if length > 1 then .[-2].image else .[-1].image end'
}

API_IMAGE="${2:-$(previous_image "$API")}"
FRONTEND_IMAGE="${3:-$(previous_image "$FRONTEND")}"
echo "Откат $NS: api -> $API_IMAGE, frontend -> $FRONTEND_IMAGE"

RULE="$(k get httproute "$API" -o json | jq '.spec.rules | map(.backendRefs | length) | index(2)')"
if [[ "$RULE" != "null" ]]; then
    k patch httproute "$API" --type=json -p "[
      {\"op\":\"replace\",\"path\":\"/spec/rules/$RULE/backendRefs/0/weight\",\"value\":100},
      {\"op\":\"replace\",\"path\":\"/spec/rules/$RULE/backendRefs/1/weight\",\"value\":0}]" >/dev/null
fi
k delete deployment "$API-canary" --ignore-not-found

scripts/render_release.sh "$OVERLAY" "$API_IMAGE" "$FRONTEND_IMAGE" | kubectl apply -f -
k rollout status "deployment/$API" --timeout=600s
k rollout status "deployment/$FRONTEND" --timeout=300s

if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    printf "Откат %s\n\napi: \`%s\`\n\nfrontend: \`%s\`\n\n" "$NS" "$API_IMAGE" "$FRONTEND_IMAGE" >>"$GITHUB_STEP_SUMMARY"
fi
if [[ -n "${BASE_URL:-}" ]]; then
    python3 scripts/release_check.py --url "$BASE_URL" --api-key "${API_KEY:-}" \
        --requests 100 --title "Проверка после отката"
fi
