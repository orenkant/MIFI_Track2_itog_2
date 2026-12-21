#!/usr/bin/env bash
# Подготовка кластера GKE после terraform apply: Istio (реализация Gateway API),
# общий Gateway на статическом IP из Terraform, мониторинг и права CI.
# Приложение деплоит CI.
set -euo pipefail

ENV="${1:-}"
case "$ENV" in
  staging | production) ;;
  *)
    echo "Использование: $0 staging|production"
    exit 1
    ;;
esac

cd "$(dirname "$0")/.."
ISTIO_VERSION=1.32.0
TF_DIR="infrastructure/environments/$ENV"

GET_CREDENTIALS="$(terraform -chdir="$TF_DIR" output -raw get_credentials)"
GATEWAY_IP="$(terraform -chdir="$TF_DIR" output -raw gateway_ip)"
$GET_CREDENTIALS

# CRD Gateway API в GKE ставит сам кластер (gateway_api_config в Terraform)
helm repo add istio https://blob.istio.io/istio-release/charts >/dev/null 2>&1 || true
helm repo update istio >/dev/null
helm upgrade --install istio-base istio/base -n istio-system --create-namespace \
  --version "$ISTIO_VERSION" --set defaultRevision=default --wait
helm upgrade --install istiod istio/istiod -n istio-system \
  --version "$ISTIO_VERSION" -f deployment/kubernetes/platform/istiod-values.yaml --wait

kubectl apply -f deployment/kubernetes/platform/gateway.yaml
# адрес задаю здесь, а не в yaml: он свой у каждого окружения и известен после apply
kubectl -n gateway patch gateway public --type merge \
  -p "{\"spec\":{\"addresses\":[{\"type\":\"IPAddress\",\"value\":\"${GATEWAY_IP}\"}]}}"
kubectl -n gateway wait --for=condition=Programmed gateway/public --timeout=300s

# Prometheus, Grafana, Loki; до ci-rbac.yaml, там есть Role в namespace monitoring
scripts/monitoring_up.sh

# namespace приложения и права CI в нём (аккаунт деплоя из окружения shared)
NS="$(terraform -chdir="$TF_DIR" output -raw app_namespace)"
DEPLOYER="github-deploy-${ENV}@${PROJECT_ID:-credit-scoring-mlops}.iam.gserviceaccount.com"
sed -e "s/__NS__/${NS}/g" -e "s/__DEPLOYER__/${DEPLOYER}/g" \
  deployment/kubernetes/platform/ci-rbac.yaml | kubectl apply -f -

echo "Gateway готов: http://${GATEWAY_IP}/"
