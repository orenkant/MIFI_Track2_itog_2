#!/usr/bin/env bash
# Canary-релиз API через веса HTTPRoute (Istio Gateway).
# Использование: BASE_URL=http://<gateway> API_KEY=... REVISION=<sha> \
#   scripts/canary_release.sh release.yaml
# release.yaml - отрендеренный overlay с новым образом (kubectl kustomize).
#
# Шаги: canary-Deployment из нового манифеста -> веса из CANARY_STEPS с проверкой
# на каждом шаге -> promote (apply всего манифеста) -> мониторинг -> удаление canary.
# На каждом шаге две проверки: синтетические запросы (release_check.py) и метрики
# Prometheus за последние 2 минуты (ошибки canary на Gateway, p95 canary против stable,
# критичные алерты в namespace).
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
MAX_ERROR_RATE="${MAX_ERROR_RATE:-0.01}"
# 1 - без Prometheus релиз не идёт; 0 - проверка по метрикам пропускается
REQUIRE_PROMETHEUS="${REQUIRE_PROMETHEUS:-0}"
PROM="/api/v1/namespaces/monitoring/services/kps-prometheus:9090/proxy/api/v1/query"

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

report() {
    echo "$1"
    if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then echo "$1" >>"$GITHUB_STEP_SUMMARY"; fi
}

# одно число из ответа Prometheus (до 3 знаков); nan, если серий нет или 0/0
prom() {
    kubectl get --raw "$PROM?query=$(jq -rn --arg q "$1" '$q | @uri')" |
        jq -r '.data.result[0].value[1] // "nan"
          | if test("^-?[0-9.]+(e[-+]?[0-9]+)?$") then tonumber * 1000 | round / 1000 else "nan" end'
}

if prom 'vector(1)' >/dev/null 2>&1; then
    HAVE_PROM=1
elif [[ "$REQUIRE_PROMETHEUS" == "1" ]]; then
    echo "::error::Prometheus недоступен (namespace monitoring), а REQUIRE_PROMETHEUS=1"
    exit 1
else
    HAVE_PROM=0
    echo "::warning::Prometheus недоступен, проверка по метрикам пропускается"
fi

# алерты, которые горели до релиза, не мешают выкатить исправление: смотрю только новые
FIRING_BEFORE=""
if [[ "$HAVE_PROM" == "1" ]]; then
    q="ALERTS{alertstate=\"firing\", severity=\"critical\", namespace=\"$NS\"}"
    FIRING_BEFORE="$(kubectl get --raw "$PROM?query=$(jq -rn --arg q "$q" '$q | @uri')" |
        jq -r '[.data.result[].metric.alertname] | unique | join("|")')"
    [[ -z "$FIRING_BEFORE" ]] || echo "::warning::Уже горят критичные алерты: $FIRING_BEFORE"
fi

GW="reporter=\"source\", destination_service_namespace=\"$NS\", destination_service_name=\"$CANARY\""

# счётчики Gateway для canary: "всего 5xx". Серия появляется с первым запросом,
# и если весь шаг уложился в один scrape, rate() её рост не увидит,
# поэтому долю ошибок считаю по разнице счётчиков до и после шага
gw_counts() {
    [[ "$HAVE_PROM" == "1" ]] || return 0
    echo "$(prom "sum(istio_requests_total{$GW}) or vector(0)")" \
        "$(prom "sum(istio_requests_total{$GW, response_code=~\"5..\"}) or vector(0)")"
}

# проверка по метрикам; печатает причину провала, если она есть.
# $2 - счётчики gw_counts до шага; пусто - canary не проверяю (после promote)
prom_check() {
    [[ "$HAVE_PROM" == "1" ]] || return 0
    local title="$1" before="${2:-}"
    # даю Prometheus собрать метрики после последних запросов (scrape раз в 15 с)
    sleep 35
    local app="namespace=\"$NS\", route=~\"/predict.*\""
    local err="nan" p95c p95s alerts canary=0 after_counts
    if [[ -n "$before" ]]; then
        canary=1
        after_counts="$(gw_counts)"
        err="$(awk -v b0="${before% *}" -v b5="${before#* }" -v a0="${after_counts% *}" -v a5="${after_counts#* }" \
            'BEGIN { n = a0 - b0; if (n <= 0) print "nan"; else printf "%.3f", (a5 - b5) / n }')"
    fi
    p95c="$(prom "histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket{$app, track=\"canary\"}[2m]))) * 1000")"
    p95s="$(prom "histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket{$app, track=\"stable\"}[2m]))) * 1000")"
    alerts="$(prom "count(ALERTS{alertstate=\"firing\", severity=\"critical\", namespace=\"$NS\", alertname!~\"$FIRING_BEFORE\"}) or vector(0)")"
    # stdout функции - причина провала, отчёт пишу в stderr
    local errors=""
    [[ "$canary" == "0" ]] || errors="5xx canary за шаг $err, "
    report >&2 "$(printf '%s, Prometheus: %sp95 за 2 мин canary %s мс, stable %s мс, новых критичных алертов %s' \
        "$title" "$errors" "$p95c" "$p95s" "$alerts")"

    awk -v e="$err" -v c="$p95c" -v s="$p95s" -v a="$alerts" -v canary="$canary" \
        -v max_err="$MAX_ERROR_RATE" -v max_p95="$MAX_P95_MS" 'BEGIN {
        if (a + 0 > 0) { print "новые критичные алерты в namespace"; exit }
        if (!canary) exit
        if (e == "nan") { print "в Prometheus нет запросов к canary"; exit }
        if (e + 0 > max_err) { print "ошибок canary " e " > " max_err; exit }
        if (c != "nan" && c + 0 > max_p95) { print "p95 canary " c " мс > " max_p95 " мс"; exit }
        if (c != "nan" && s != "nan" && c + 0 > s * 1.5 + 20) print "p95 canary " c " мс против " s " мс у stable"
    }'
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
    before="$(gw_counts)"
    set_weight "$w"
    check --track always --baseline --rounds "$CHECK_ROUNDS" --title "Canary $w%" ||
        abort "проверка на шаге $w%"
    # фоновый трафик без заголовка идёт по весам: так на canary попадает и его доля
    check --title "Трафик по весам $w%" || abort "трафик по весам на шаге $w%"
    reason="$(prom_check "Canary $w%" "$before")"
    [[ -z "$reason" ]] || abort "метрики на шаге $w%: $reason"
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
    ! check --revision "$REVISION" --rounds "$MONITOR_ROUNDS" --title "Мониторинг после релиза" ||
    [[ -n "$(prom_check "После релиза")" ]]; then
    echo "::error::Promote не прошёл, откатываю stable на прошлую ревизию"
    k rollout undo "deployment/$API" --to-revision="$API_REV"
    k rollout undo deployment/credit-scoring-frontend --to-revision="$FRONT_REV"
    rollout "$API" 600s || true
    k delete deployment "$CANARY" --ignore-not-found --wait=false
    exit 1
fi
k delete deployment "$CANARY" --ignore-not-found
