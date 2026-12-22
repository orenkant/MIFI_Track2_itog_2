#!/usr/bin/env bash
# Эксперимент со второй версией модели (B) рядом со stable.
# Использование:
#   scripts/model_experiment.sh <overlay> ab <образ B>      - A/B: половина клиентов на B
#   scripts/model_experiment.sh <overlay> shadow <образ B>  - shadow: копия трафика stable на B
#   scripts/model_experiment.sh <overlay> stop              - убрать B и маршруты
# B - копия текущего stable Deployment с другим образом и меткой track=b, без HPA.
# В A/B клиента ведёт заголовок x-client-id (deployment/kubernetes/experiments/httproute-ab.yaml),
# в shadow Gateway зеркалирует запросы основного правила на B и ответ B отбрасывает.
# Следующий деплой (kubectl apply основного HTTPRoute) снимает зеркалирование,
# поэтому эксперимент запускаю между релизами.
set -euo pipefail

OVERLAY="${1:?overlay}"
MODE="${2:?ab, shadow или stop}"
IMAGE="${3:-}"
cd "$(dirname "$0")/.."
API=credit-scoring-api
B=credit-scoring-api-b
DIR=deployment/kubernetes/experiments

NS="$(kubectl kustomize "deployment/kubernetes/overlays/$OVERLAY" |
    sed -n 's/^  namespace: //p' | head -1)"
k() { kubectl -n "$NS" "$@"; }

# индекс правила с весами (stable и canary) и индекс фильтра зеркалирования в нём
weighted_rule() {
    k get httproute "$API" -o json | jq '.spec.rules | map(.backendRefs | length) | index(2)'
}
mirror_filter() {
    k get httproute "$API" -o json |
        jq --argjson r "$1" '.spec.rules[$r].filters // [] | map(.type) | index("RequestMirror")'
}

mirror_off() {
    local rule idx
    rule="$(weighted_rule)"
    idx="$(mirror_filter "$rule")"
    if [[ "$idx" != "null" ]]; then
        k patch httproute "$API" --type=json \
            -p "[{\"op\":\"remove\",\"path\":\"/spec/rules/$rule/filters/$idx\"}]" >/dev/null
        echo "Зеркалирование на B снято"
    fi
}

mirror_on() {
    local rule
    rule="$(weighted_rule)"
    [[ "$(mirror_filter "$rule")" == "null" ]] || return 0
    k patch httproute "$API" --type=json -p "[{\"op\":\"add\",\"path\":\"/spec/rules/$rule/filters/-\",
      \"value\":{\"type\":\"RequestMirror\",\"requestMirror\":{\"backendRef\":{\"name\":\"$B\",\"port\":8000}}}}]" >/dev/null
    echo "Запросы основного правила зеркалируются на B"
}

stop() {
    mirror_off
    k delete httproute "$API-ab" --ignore-not-found
    k delete deployment "$B" --ignore-not-found
    k delete service "$B" --ignore-not-found
}

if [[ "$MODE" == "stop" ]]; then
    stop
    exit 0
fi
[[ "$MODE" == "ab" || "$MODE" == "shadow" ]] || { echo "Режим: ab, shadow или stop"; exit 1; }
: "${IMAGE:?образ версии B}"

# столько же подов, сколько у stable: в shadow B получает весь его трафик
REPLICAS="${REPLICAS:-$(k get deployment "$API" -o jsonpath='{.status.replicas}')}"
k apply -f "$DIR/service-b.yaml"
k get deployment "$API" -o json | jq --arg name "$B" --arg image "$IMAGE" \
    --arg mode "$MODE" --argjson replicas "$REPLICAS" '{
      apiVersion, kind,
      metadata: {
        name: $name,
        labels: (.metadata.labels + {track: "b"}),
        annotations: {"credit-scoring/experiment": $mode}
      },
      spec: (.spec
        | .replicas = $replicas
        | .selector.matchLabels.track = "b"
        | .template.metadata.labels.track = "b"
        | .template.spec.containers[0].image = $image)
    }' | k apply -f -
k rollout status "deployment/$B" --timeout=300s

if [[ "$MODE" == "ab" ]]; then
    mirror_off
    k apply -f "$DIR/httproute-ab.yaml"
else
    k delete httproute "$API-ab" --ignore-not-found
    mirror_on
fi
# даю istiod разослать конфигурацию в Gateway
sleep 5

# проверка через Gateway, если задан BASE_URL: в A/B версии A и B должны различаться,
# в shadow запросы с меткой должны дойти до B
if [[ -n "${BASE_URL:-}" ]]; then
    predict() {
        curl -sf -H "X-API-Key: ${API_KEY:-}" -H "Content-Type: application/json" \
            "$@" -d @scripts/sample_request.json "$BASE_URL/api/predict"
    }
    if [[ "$MODE" == "ab" ]]; then
        version_a="$(predict | jq -r .model_version)"
        version_b="$(predict -H "x-model-variant: b" | jq -r .model_version)"
        echo "Через Gateway: A = $version_a, B = $version_b"
        [[ "$version_a" != "$version_b" ]] || { echo "::error::A и B отвечают одной версией"; exit 1; }
    else
        tag="smoke-$(date +%s)"
        for i in $(seq 1 20); do predict -H "x-client-id: $tag-$i" >/dev/null; done
        sleep 3
        seen="$(k logs -l "app=$API,track=b" --tail=500 | grep -c "\"client_id\": \"$tag-" || true)"
        echo "До B дошло $seen из 20 зеркальных запросов"
        [[ "$seen" -gt 0 ]] || { echo "::error::Зеркальные запросы не доходят до B"; exit 1; }
    fi
fi
echo "Эксперимент $MODE в $NS: B = $IMAGE, подов $REPLICAS"
