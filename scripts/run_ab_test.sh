#!/usr/bin/env bash
# Клиент A/B или shadow (src/monitoring/ab_test.py) подом внутри кластера.
# Так в задержку не попадает сеть от моего компьютера до региона.
# Сам эксперимент перед этим включает scripts/model_experiment.sh.
#   APP_NS=credit-scoring-staging ./scripts/run_ab_test.sh ab|shadow <файл JSON>
set -euo pipefail

MODE="${1:?ab или shadow}"
OUT="${2:?файл JSON с результатом}"
APP_NS="${APP_NS:-credit-scoring-local}"
NS=loadtest
POD=ab-client

cd "$(dirname "$0")/.."

SECRET="$(kubectl -n "$APP_NS" get deploy credit-scoring-api \
  -o jsonpath='{.spec.template.spec.containers[0].envFrom[?(@.secretRef)].secretRef.name}')"
API_KEY="$(kubectl -n "$APP_NS" get secret "$SECRET" -o jsonpath='{.data.API_KEY}' | base64 -d)"

kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl label namespace "$NS" --overwrite pod-security.kubernetes.io/enforce=restricted >/dev/null
kubectl -n "$NS" create secret generic ab-api-key --from-literal=API_KEY="$API_KEY" \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null

if ! kubectl -n "$NS" get pod "$POD" >/dev/null 2>&1; then
  kubectl -n "$NS" apply -f - <<YAML
apiVersion: v1
kind: Pod
metadata:
  name: ${POD}
spec:
  restartPolicy: Never
  activeDeadlineSeconds: 7200
  securityContext:
    runAsNonRoot: true
    runAsUser: 1000
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: client
      image: python:3.14-slim
      command: ["sleep", "7200"]
      env:
        - name: PYTHONPATH
          value: /tmp/lib:/tmp/app
        - name: API_KEY
          valueFrom:
            secretKeyRef:
              name: ab-api-key
              key: API_KEY
      resources:
        requests:
          cpu: 500m
          memory: 512Mi
        limits:
          cpu: "1"
          memory: 1Gi
      securityContext:
        allowPrivilegeEscalation: false
        capabilities:
          drop: ["ALL"]
YAML
  kubectl -n "$NS" wait --for=condition=Ready "pod/$POD" --timeout=180s
  # версии те же, что в проекте
  grep -E '^(pandas|scikit-learn|scipy|PyYAML|requests)==' requirements.txt |
    kubectl -n "$NS" exec -i "$POD" -- sh -c \
      'cat >/tmp/req.txt && pip install -q --no-cache-dir --target /tmp/lib -r /tmp/req.txt'
fi

tar cf - --exclude=__pycache__ src params.yaml scripts/release_check.py scripts/sample_request.json \
  data/processed/test.csv |
  kubectl -n "$NS" exec -i "$POD" -- sh -c 'mkdir -p /tmp/app && tar xf - -C /tmp/app'

kubectl -n "$NS" exec "$POD" -- sh -c "cd /tmp/app && python -m src.monitoring.ab_test $MODE \
  --url http://public-istio.gateway --api-key \"\$API_KEY\" --namespace $APP_NS \
  --loki-url http://loki.monitoring:3100 --out /tmp/result.json"
kubectl -n "$NS" exec "$POD" -- cat /tmp/result.json >"$OUT"
echo "Сохранено: $OUT"
