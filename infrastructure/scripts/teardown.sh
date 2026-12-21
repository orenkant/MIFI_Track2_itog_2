#!/usr/bin/env bash
# Удаление окружения staging или production после сессии работы.
# Сначала чищу то, что Kubernetes создаёт в обход Terraform (балансировщик
# от Service type=LoadBalancer у Gateway, его правила firewall, диски от PVC),
# иначе они останутся, будут стоить денег и не дадут удалить VPC.
set -euo pipefail

ENV="${1:-}"
case "$ENV" in
  staging | production) ;;
  *)
    echo "Использование: $0 staging|production (shared этим скриптом не удаляется)"
    exit 1
    ;;
esac

PROJECT_ID="${PROJECT_ID:-credit-scoring-mlops}"
ENV_DIR="$(cd "$(dirname "$0")/../environments/$ENV" && pwd)"
cd "$ENV_DIR"

if [ -z "${TF_VAR_billing_account:-}" ]; then
  TF_VAR_billing_account="$(gcloud billing projects describe "$PROJECT_ID" \
    --format='value(billingAccountName)' | cut -d/ -f2)"
  export TF_VAR_billing_account
fi
# для destroy значение не важно, но без него terraform спросит переменную
export TF_VAR_notification_email="${TF_VAR_notification_email:-$(gcloud config get-value account 2>/dev/null)}"

if [ "${FORCE:-0}" != "1" ]; then
  read -r -p "Удалить окружение $ENV? Введи его имя для подтверждения: " answer
  [ "$answer" = "$ENV" ] || { echo "Отменено"; exit 1; }
fi

CLUSTER="$(terraform output -raw cluster_name 2>/dev/null || true)"
LOCATION="$(terraform output -raw cluster_location 2>/dev/null || true)"
NETWORK="$(terraform output -raw network_name 2>/dev/null || true)"

if [ -n "$CLUSTER" ] && gcloud container clusters describe "$CLUSTER" \
  --location "$LOCATION" --project "$PROJECT_ID" >/dev/null 2>&1; then
  gcloud container clusters get-credentials "$CLUSTER" \
    --location "$LOCATION" --project "$PROJECT_ID" --dns-endpoint

  # удаляю все свои namespace: вместе с ними уходят Service type=LoadBalancer и PVC,
  # а CSI-драйвер удаляет диски, пока кластер ещё жив
  for ns in $(kubectl get ns -o jsonpath='{.items[*].metadata.name}'); do
    case "$ns" in
      default | kube-* | gke-* | gmp-*) ;;
      *) kubectl delete ns "$ns" --wait=true --timeout=10m ||
        echo "Namespace $ns не удалился за 10 минут, продолжаю" ;;
    esac
  done

  # балансировщик и правила k8s-* GKE удаляет асинхронно, жду до 10 минут
  for _ in $(seq 1 60); do
    left="$(gcloud compute forwarding-rules list --project "$PROJECT_ID" \
      --filter='description~kubernetes.io/service-name' --format='value(name)')"
    left+="$(gcloud compute firewall-rules list --project "$PROJECT_ID" \
      --filter="network~/${NETWORK}\$ AND name~^k8s" --format='value(name)')"
    [ -z "$left" ] && break
    sleep 10
  done
fi

if [ "$ENV" = "production" ]; then
  # защиту от удаления снимаю только на время destroy
  terraform apply -input=false -auto-approve -var deletion_protection=false \
    -target=module.kubernetes.google_container_cluster.this
fi

terraform destroy -input=false -auto-approve

echo "Проверка, что платного ничего не осталось:"
gcloud compute instances list --project "$PROJECT_ID" --format="table(name,zone,status)"
gcloud compute disks list --project "$PROJECT_ID" --format="table(name,zone,sizeGb)"
gcloud compute forwarding-rules list --project "$PROJECT_ID" --format="table(name,region,IPAddress)"
gcloud compute addresses list --project "$PROJECT_ID" --format="table(name,region,status)"
gcloud compute firewall-rules list --project "$PROJECT_ID" \
  --filter="network~/${NETWORK}\$" --format="table(name,network)"
