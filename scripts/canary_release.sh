#!/usr/bin/env bash
# Canary-релиз API через веса HTTPRoute (Istio Gateway).
# Использование: BASE_URL=http://<gateway> API_KEY=... REVISION=<sha> \
#   scripts/canary_release.sh release.yaml
# release.yaml - отрендеренный overlay с новым образом (kubectl kustomize).
#
# Шаги: canary-Deployment из нового манифеста -> веса из CANARY_STEPS с проверкой
# на каждом шаге -> promote (apply всего манифеста) -> мониторинг -> удаление canary.
# Если проверка canary не прошла, весь трафик возвращается на stable, canary удаляется.
# Если провалился мониторинг после promote, stable откатывается на прошлую ревизию.
set -euo pipefail

MANIFEST="${1:?путь к отрендеренному манифесту}"
: "${BASE_URL:?адрес Gateway}"
API_KEY="${API_KEY:-}"
REVISION="${REVISION:-}"
CANARY_STEPS="${CANARY_STEPS:-10 50}"
CHECK_REQUESTS="${CHECK_REQUESTS:-200}"
CHECK_ROUNDS="${CHECK_ROUNDS:-2}"
MAX_P95_MS="${MAX_P95_MS:-500}"
# мониторинг после promote: столько раундов проверки раз в 30 секунд
MONITOR_ROUNDS="${MONITOR_ROUNDS:-4}"

cd "$(dirname "$0")/.."
API=credit-scoring-api
CANARY=credit-scoring-api-canary

# все объекты манифеста одним списком JSON
objects="$(kubectl create --dry-run=client -o json -f "$MANIFEST" |
    jq -s 'if length == 1 and .[0].kind == "List" then .[0] else {kind: "List", apiVersion: "v1", items: .} end')"
NS="$(jq -r --arg n "$API" '.items[] | select(.kind=="Deployment" and .metadata.name==$n)
  | .metadata.namespace' <<<"$objects")"
k() { kubectl -n "$NS" "$@"; }

check() {
    python3 scripts/release_check.py --url "$BASE_URL" --api-key "$API_KEY" \
        --requests "$CHECK_REQUESTS" --max-p95-ms "$MAX_P95_MS" "$@"
}

rollout() {
    k rollout status "deployment/$1" --timeout="${2:-300s}"
}

if ! k get deployment "$API" >/dev/null 2>&1; then
    echo "В $NS ещё нет $API: первый релиз, canary не нужен"
    kubectl apply -f "$MANIFEST"
    rollout "$API"
    rollout credit-scoring-frontend
    check --revision "$REVISION" --title "Первый релиз"
    exit 0
fi

# индекс правила с весами: в нём два backendRef (stable и canary)
RULE="$(k get httproute "$API" -o json | jq '.spec.rules | map(.backendRefs | length) | index(2)')"
STABLE_REPLICAS="$(k get deployment "$API" -o jsonpath='{.status.replicas}')"

set_weight() {
    local w="$1"
    k patch httproute "$API" --type=json -p "[
      {\"op\":\"replace\",\"path\":\"/spec/rules/$RULE/backendRefs/0/weight\",\"value\":$((100 - w))},
      {\"op\":\"replace\",\"path\":\"/spec/rules/$RULE/backendRefs/1/weight\",\"value\":$w}]" >/dev/null
    echo "Веса: stable $((100 - w))%, canary $w%"
    # даю istiod разослать новую конфигурацию в Gateway
    sleep 5
}

abort() {
    echo "::error::Canary не прошёл: $1. Возвращаю трафик на stable"
    set_weight 0
    k delete deployment "$CANARY" --ignore-not-found --wait=false
    if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
        echo "Canary отменён: $1. Трафик возвращён на stable." >>"$GITHUB_STEP_SUMMARY"
    fi
    exit 1
}

restarts() {
    k get pods -l "app=$API,track=canary" \
        -o jsonpath='{range .items[*]}{.status.containerStatuses[0].restartCount}{"\n"}{end}' |
        awk '{s+=$1} END {print s+0}'
}

# ConfigMap и Secret с хешем в имени: новые создаются рядом, stable их не видит
jq '.items |= map(select(.kind=="ConfigMap" or .kind=="Secret" or .kind=="Service"))' \
    <<<"$objects" | kubectl apply -f -

# canary - тот же Deployment, что станет stable, но с меткой track=canary и без HPA
jq --arg n "$API" --arg c "$CANARY" '.items[]
  | select(.kind=="Deployment" and .metadata.name==$n)
  | .metadata.name=$c
  | .metadata.labels.track="canary"
  | .spec.selector.matchLabels.track="canary"
  | .spec.template.metadata.labels.track="canary"
  | .spec.replicas=1' <<<"$objects" | kubectl apply -f -
rollout "$CANARY" 300s || abort "canary не поднялся"
check --track always --revision "$REVISION" --requests 20 --title "Canary: smoke" ||
    abort "smoke-тест canary"

for w in $CANARY_STEPS; do
    # реплик canary пропорционально его доле трафика
    replicas=$(((STABLE_REPLICAS * w + 99) / 100))
    k scale deployment "$CANARY" --replicas="$((replicas > 0 ? replicas : 1))" >/dev/null
    rollout "$CANARY" 300s || abort "canary не масштабировался"
    set_weight "$w"
    check --track always --baseline --rounds "$CHECK_ROUNDS" --title "Canary $w%" ||
        abort "проверка на шаге $w%"
    [[ "$(restarts)" == "0" ]] || abort "перезапуски подов canary"
done

echo "Canary прошёл, перевожу stable на новую версию"
revision_of() {
    k get deployment "$1" -o jsonpath='{.metadata.annotations.deployment\.kubernetes\.io/revision}'
}
API_REV="$(revision_of "$API")"
FRONT_REV="$(revision_of credit-scoring-frontend)"
# apply возвращает и веса 100/0: пока stable обновляется, canary ещё жив
kubectl apply -f "$MANIFEST"
if ! rollout "$API" 600s || ! rollout credit-scoring-frontend ||
    ! check --revision "$REVISION" --rounds "$MONITOR_ROUNDS" --title "Мониторинг после релиза"; then
    echo "::error::Promote не прошёл, откатываю stable на прошлую ревизию"
    k rollout undo "deployment/$API" --to-revision="$API_REV"
    k rollout undo deployment/credit-scoring-frontend --to-revision="$FRONT_REV"
    rollout "$API" 600s || true
    k delete deployment "$CANARY" --ignore-not-found --wait=false
    exit 1
fi
k delete deployment "$CANARY" --ignore-not-found
