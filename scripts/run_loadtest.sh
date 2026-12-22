#!/usr/bin/env bash
# Нагрузочный тест API через Gateway: Locust как Job внутри кластера.
# Число подов API фиксирую через HPA (min=max), после теста возвращаю как было.
#   ./scripts/run_loadtest.sh <подов> <пользователей> <длительность> <метка>
#   ./scripts/run_loadtest.sh 2 100 3m kind
# Подов auto - HPA не трогаю, так проверяю масштабирование (scripts/autoscale_test.sh).
# Результат: reports/benchmark/loadtest_<метка>_r<подов>_u<пользователей>.csv
set -euo pipefail

REPLICAS="${1:?число подов API или auto}"
USERS="${2:?число пользователей Locust}"
DURATION="${3:?длительность, например 3m}"
TAG="${4:?метка прогона}"
APP_NS="${APP_NS:-credit-scoring-local}"
HOST="${HOST:-http://public-istio.gateway/api}"
NS=loadtest
LOCUST_IMAGE=locustio/locust:2.47.0

cd "$(dirname "$0")/.."

if [[ "$REPLICAS" != "auto" ]]; then
  ORIG_MIN="$(kubectl -n "$APP_NS" get hpa credit-scoring-api -o jsonpath='{.spec.minReplicas}')"
  ORIG_MAX="$(kubectl -n "$APP_NS" get hpa credit-scoring-api -o jsonpath='{.spec.maxReplicas}')"
  restore() {
    kubectl -n "$APP_NS" patch hpa credit-scoring-api --type merge \
      -p "{\"spec\":{\"minReplicas\":${ORIG_MIN},\"maxReplicas\":${ORIG_MAX}}}" >/dev/null
  }
  trap restore EXIT

  kubectl -n "$APP_NS" patch hpa credit-scoring-api --type merge \
    -p "{\"spec\":{\"minReplicas\":${REPLICAS},\"maxReplicas\":${REPLICAS}}}" >/dev/null
  for _ in $(seq 1 60); do
    ready="$(kubectl -n "$APP_NS" get deploy credit-scoring-api -o jsonpath='{.status.readyReplicas}')"
    [[ "${ready:-0}" == "$REPLICAS" ]] && break
    sleep 5
  done
  echo "Подов API: ${ready:-0}"
fi

# ключ API беру из того же Secret, что у приложения
SECRET="$(kubectl -n "$APP_NS" get deploy credit-scoring-api \
  -o jsonpath='{.spec.template.spec.containers[0].envFrom[?(@.secretRef)].secretRef.name}')"
API_KEY="$(kubectl -n "$APP_NS" get secret "$SECRET" -o jsonpath='{.data.API_KEY}' | base64 -d)"

kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl label namespace "$NS" --overwrite pod-security.kubernetes.io/enforce=restricted >/dev/null

# клиенты для сидинга - реальные строки тестовой выборки
CLIENTS="$(mktemp)"
.venv/bin/python -c "
import pandas as pd
from src.data.columns import FEATURE_COLS
pd.read_csv('data/processed/test.csv')[FEATURE_COLS].head(2000).to_csv('$CLIENTS', index=False)
"
kubectl -n "$NS" create configmap locust-files --from-file=locustfile.py=loadtest/locustfile.py \
  --from-file=clients.csv="$CLIENTS" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl -n "$NS" create secret generic locust-api-key --from-literal=API_KEY="$API_KEY" \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null
rm -f "$CLIENTS"

JOB="locust-r${REPLICAS}-u${USERS}-$(date +%s)"
kubectl -n "$NS" apply -f - <<EOF
apiVersion: batch/v1
kind: Job
metadata:
  name: ${JOB}
spec:
  backoffLimit: 0
  ttlSecondsAfterFinished: 3600
  template:
    spec:
      restartPolicy: Never
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: locust
          image: ${LOCUST_IMAGE}
          command: ["sh", "-c"]
          # Locust завершается с кодом 1, если были ошибки, - их видно в CSV
          args:
            - >
              locust -f /mnt/locust/locustfile.py --headless --only-summary
              -u ${USERS} -r ${USERS} -t ${DURATION} --host ${HOST}
              --csv /tmp/out || true;
              echo '=== CSV BEGIN ==='; cat /tmp/out_stats.csv; echo '=== CSV END ==='
          env:
            - name: CLIENTS_CSV
              value: /mnt/locust/clients.csv
            - name: API_KEY
              valueFrom:
                secretKeyRef:
                  name: locust-api-key
                  key: API_KEY
          resources:
            requests:
              cpu: "1"
              memory: 512Mi
            limits:
              cpu: "2"
              memory: 1Gi
          securityContext:
            allowPrivilegeEscalation: false
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - name: files
              mountPath: /mnt/locust
      volumes:
        - name: files
          configMap:
            name: locust-files
EOF
echo "Job ${JOB}: ${USERS} пользователей, ${DURATION}, подов API ${REPLICAS}"
kubectl -n "$NS" wait --for=condition=complete "job/${JOB}" --timeout=30m

OUT="reports/benchmark/loadtest_${TAG}_r${REPLICAS}_u${USERS}.csv"
mkdir -p reports/benchmark
kubectl -n "$NS" logs "job/${JOB}" | sed -n '/=== CSV BEGIN ===/,/=== CSV END ===/p' | sed '1d;$d' >"$OUT"
kubectl -n "$NS" logs "job/${JOB}" | grep -E "^Сидинг|^API готов" || true
echo "Сохранено: $OUT"
