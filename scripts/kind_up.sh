#!/usr/bin/env bash
# Локальный стенд в kind: Gateway API + Istio, metrics-server, мониторинг, приложение (overlay local).
# Без мониторинга: MONITORING=0
set -euo pipefail

cd "$(dirname "$0")/.."

CLUSTER=credit-scoring
GATEWAY_API_VERSION=v1.7.0
ISTIO_VERSION=1.32.0
METRICS_SERVER_VERSION=v0.9.1
NS=credit-scoring-local

# модель в образ API приходит через dvc pull из GCS, для этого нужен ADC.
# Без доступа к GCP: dvc repro, затем MODEL_SOURCE=local ./scripts/kind_up.sh
export MODEL_SOURCE="${MODEL_SOURCE:-dvc}"
if [[ "${SKIP_BUILD:-0}" == "1" ]]; then
    :
elif [[ "$MODEL_SOURCE" == "local" ]]; then
    export GOOGLE_APPLICATION_CREDENTIALS=/dev/null
    [[ -f models/nn/pipeline.onnx ]] || { echo "Нет models/nn/pipeline.onnx: dvc repro"; exit 1; }
else
    ADC="${GOOGLE_APPLICATION_CREDENTIALS:-$HOME/.config/gcloud/application_default_credentials.json}"
    if [[ ! -f "$ADC" ]]; then
        echo "Нет учётных данных GCP для dvc pull: gcloud auth application-default login"
        echo "или соберите модель локально: dvc repro, затем MODEL_SOURCE=local $0"
        exit 1
    fi
fi

if ! grep -qx "$CLUSTER" <<<"$(kind get clusters)"; then
    kind create cluster --config deployment/kind/cluster.yaml
fi
kubectl config use-context "kind-$CLUSTER"

kubectl apply --server-side -f \
    "https://github.com/kubernetes-sigs/gateway-api/releases/download/${GATEWAY_API_VERSION}/standard-install.yaml"

helm repo add istio https://blob.istio.io/istio-release/charts >/dev/null 2>&1 || true
helm repo update istio >/dev/null
helm upgrade --install istio-base istio/base -n istio-system --create-namespace \
    --version "$ISTIO_VERSION" --set defaultRevision=default --wait
helm upgrade --install istiod istio/istiod -n istio-system \
    --version "$ISTIO_VERSION" -f deployment/kubernetes/platform/istiod-values.yaml --wait

# в kind у kubelet самоподписанный сертификат
kubectl apply -f \
    "https://github.com/kubernetes-sigs/metrics-server/releases/download/${METRICS_SERVER_VERSION}/components.yaml"
kubectl -n kube-system patch deployment metrics-server --type=json \
    -p='[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]' \
    2>/dev/null || true

kubectl apply -f deployment/kubernetes/platform/gateway.yaml
# в kind нет облачного балансировщика: Service gateway делаю ClusterIP,
# иначе ему не выдадут адрес и Gateway не станет Programmed
kubectl -n gateway annotate gateway public networking.istio.io/service-type=ClusterIP --overwrite
kubectl -n gateway wait --for=condition=Programmed gateway/public --timeout=180s

[[ "${MONITORING:-1}" == "0" ]] || scripts/monitoring_up.sh

# в CI образы уже собраны в отдельном шаге: SKIP_BUILD=1
[[ "${SKIP_BUILD:-0}" == "1" ]] || docker compose build
kind load docker-image credit-scoring-api:dev credit-scoring-frontend:dev --name "$CLUSTER"

kubectl apply -k deployment/kubernetes/overlays/local
kubectl -n "$NS" rollout status deployment/credit-scoring-api --timeout=180s
kubectl -n "$NS" rollout status deployment/credit-scoring-frontend --timeout=180s

echo "Готово. Доступ через gateway:"
echo "  kubectl -n gateway port-forward svc/public-istio 8080:80"
echo "  curl localhost:8080/api/ready ; frontend: http://localhost:8080/"
[[ "${MONITORING:-1}" == "0" ]] || echo "Grafana: kubectl -n monitoring port-forward svc/grafana 3000:80"
