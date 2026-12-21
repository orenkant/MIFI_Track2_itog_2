#!/usr/bin/env bash
# Мониторинг в текущем кластере (kubectl context): Prometheus, Alertmanager, Grafana,
# Loki, Alloy и объекты приложения из deployment/monitoring.
# Уведомления в Telegram включаются, если заданы TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID.
set -euo pipefail

cd "$(dirname "$0")/.."
NS=monitoring
KPS_VERSION=96.9.1
LOKI_VERSION=7.7.0
ALLOY_VERSION=1.17.0
DIR=deployment/monitoring

helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null 2>&1 || true
helm repo add grafana https://grafana.github.io/helm-charts >/dev/null 2>&1 || true
helm repo update prometheus-community grafana >/dev/null

kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f -

# пароль Grafana создаю один раз и в git не храню
if ! kubectl -n "$NS" get secret grafana-admin >/dev/null 2>&1; then
    kubectl -n "$NS" create secret generic grafana-admin \
        --from-literal=admin-user=admin \
        --from-literal=admin-password="$(openssl rand -hex 16)"
fi

extra=()
if [[ -n "${TELEGRAM_BOT_TOKEN:-}" && -n "${TELEGRAM_CHAT_ID:-}" ]]; then
    kubectl -n "$NS" create secret generic alertmanager-telegram \
        --from-literal=token="$TELEGRAM_BOT_TOKEN" --dry-run=client -o yaml | kubectl apply -f -
    tmp="$(mktemp)"
    trap 'rm -f "$tmp"' EXIT
    cat >"$tmp" <<EOF
alertmanager:
  alertmanagerSpec:
    secrets: [alertmanager-telegram]
  config:
    receivers:
      - name: "null"
      - name: default
        telegram_configs:
          - bot_token_file: /etc/alertmanager/secrets/alertmanager-telegram/token
            chat_id: ${TELEGRAM_CHAT_ID}
            parse_mode: HTML
            send_resolved: true
EOF
    extra=(-f "$tmp")
fi

helm upgrade --install kps prometheus-community/kube-prometheus-stack -n "$NS" \
    --version "$KPS_VERSION" -f "$DIR/values-kube-prometheus-stack.yaml" "${extra[@]}" --wait --timeout 10m

# ServiceMonitor, правила, дашборды и правила Loki; CRD уже поставил чарт выше
kubectl apply -k "$DIR"

helm upgrade --install loki grafana/loki -n "$NS" \
    --version "$LOKI_VERSION" -f "$DIR/values-loki.yaml" --wait --timeout 10m
helm upgrade --install alloy grafana/alloy -n "$NS" \
    --version "$ALLOY_VERSION" -f "$DIR/values-alloy.yaml" --wait --timeout 5m

echo "Готово. Grafana: kubectl -n $NS port-forward svc/grafana 3000:80"
echo "  логин admin, пароль: kubectl -n $NS get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d"
echo "Prometheus: kubectl -n $NS port-forward svc/kps-prometheus 9090:9090"
echo "Alertmanager: kubectl -n $NS port-forward svc/kps-alertmanager 9093:9093"
