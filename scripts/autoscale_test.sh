#!/usr/bin/env bash
# Проверка масштабирования в GKE: Locust даёт нагрузку, HPA добавляет поды API,
# а cluster autoscaler узлы. Раз в 15 секунд пишу состояние в CSV и ещё COOLDOWN
# минут после нагрузки, чтобы увидеть уменьшение.
#   APP_NS=credit-scoring-staging ./scripts/autoscale_test.sh <пользователей> <длительность> <метка>
# Результат: reports/autoscaling/<метка>.csv и <метка>_events.txt
set -euo pipefail

USERS="${1:?число пользователей Locust}"
DURATION="${2:?длительность, например 6m}"
TAG="${3:?метка прогона}"
export APP_NS="${APP_NS:-credit-scoring-staging}"
COOLDOWN="${COOLDOWN:-20}"
API=credit-scoring-api

cd "$(dirname "$0")/.."
OUT=reports/autoscaling
mkdir -p "$OUT"
CSV="$OUT/$TAG.csv"
START=$(date +%s)
echo "seconds,cpu_percent,desired_pods,ready_pods,pending_pods,nodes" >"$CSV"

snapshot() {
  local hpa pods nodes
  hpa="$(kubectl -n "$APP_NS" get hpa "$API" -o json |
    jq -r '[.status.currentMetrics[0].resource.current.averageUtilization // 0, .status.desiredReplicas] | join(",")')"
  pods="$(kubectl -n "$APP_NS" get pods -l "app=$API" -o json | jq -r '[
    ([.items[] | select(any(.status.conditions[]?; .type == "Ready" and .status == "True"))] | length),
    ([.items[] | select(.status.phase == "Pending")] | length)] | join(",")')"
  nodes="$(kubectl get nodes -l pool=cpu -o json |
    jq '[.items[] | select(any(.status.conditions[]; .type == "Ready" and .status == "True"))] | length')"
  echo "$(($(date +%s) - START)),$hpa,$pods,$nodes" >>"$CSV"
}

watch_scaling() {
  # один сбой kubectl не должен останавливать запись
  while true; do
    snapshot || true
    sleep 15
  done
}

watch_scaling &
WATCHER=$!
trap 'kill "$WATCHER" 2>/dev/null || true' EXIT

scripts/run_loadtest.sh auto "$USERS" "$DURATION" "$TAG"
echo "Нагрузка закончилась на $(($(date +%s) - START)) секунде, жду уменьшения $COOLDOWN мин"
sleep "$((COOLDOWN * 60))"

{
  kubectl -n "$APP_NS" get events --sort-by=.lastTimestamp -o custom-columns=TIME:.lastTimestamp,REASON:.reason,OBJECT:.involvedObject.name,MESSAGE:.message |
    grep -E "SuccessfulRescale|TriggeredScaleUp|FailedScheduling|ScaleDown" || true
  kubectl -n kube-system get configmap cluster-autoscaler-status -o jsonpath='{.data.status}' || true
} >"$OUT/${TAG}_events.txt"
echo "Сохранено: $CSV"
