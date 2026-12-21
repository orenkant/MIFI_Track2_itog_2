#!/usr/bin/env bash
# Бенчмарк инференса как Job на узле нужного пула (этап 1).
#   ./scripts/run_benchmark.sh cpu credit-scoring-benchmark:cpu local-kind
#   ./scripts/run_benchmark.sh gpu <AR>/benchmark:gpu-<sha> gke-n1-t4
# Результат: reports/benchmark/inference_<метка>.csv
set -euo pipefail

POOL="${1:?пул: cpu или gpu}"
IMAGE="${2:?образ бенчмарка}"
TAG="${3:?метка прогона, например gke-e2-standard-4}"
NS="${NS:-benchmark}"
CPU="${CPU:-2}"

cd "$(dirname "$0")/.."
JOB="bench-${POOL}-$(date +%s)"

kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl label namespace "$NS" --overwrite \
  pod-security.kubernetes.io/enforce=restricted >/dev/null

# потоки: 1 (под с одним vCPU) и столько, сколько CPU выдано Job
if [[ "$POOL" == "gpu" ]]; then
  DEVICE_ARGS="\"--device\", \"cuda\", \"--threads\", \"1\", \"${CPU}\""
  GPU_LIMIT='nvidia.com/gpu: "1"'
else
  DEVICE_ARGS="\"--device\", \"cpu\", \"--threads\", \"1\", \"${CPU}\""
  GPU_LIMIT=""
fi

# в kind у узлов нет метки pool, там Job встаёт на любой узел
NODE_SELECTOR=""
if [[ -n "$(kubectl get nodes -l "pool=${POOL}" -o name 2>/dev/null)" || "$POOL" == "gpu" ]]; then
  NODE_SELECTOR="nodeSelector: {pool: ${POOL}}"
fi

kubectl -n "$NS" apply -f - <<EOF
apiVersion: batch/v1
kind: Job
metadata:
  name: ${JOB}
spec:
  backoffLimit: 0
  ttlSecondsAfterFinished: 3600
  template:
    metadata:
      labels:
        app: benchmark
    spec:
      restartPolicy: Never
      ${NODE_SELECTOR}
      tolerations:
        - key: nvidia.com/gpu
          operator: Exists
          effect: NoSchedule
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: benchmark
          image: ${IMAGE}
          imagePullPolicy: IfNotPresent
          args: ["--tag", "${TAG}", "--out-dir", "/tmp", "--print-csv", "--record-hardware", ${DEVICE_ARGS}]
          resources:
            requests:
              cpu: "${CPU}"
              memory: 2Gi
            limits:
              cpu: "${CPU}"
              memory: 4Gi
              ${GPU_LIMIT}
          securityContext:
            allowPrivilegeEscalation: false
            capabilities:
              drop: ["ALL"]
EOF
echo "Job ${JOB} запущен, жду завершения..."
kubectl -n "$NS" wait --for=condition=complete "job/${JOB}" --timeout=45m

mkdir -p reports/benchmark
kubectl -n "$NS" logs "job/${JOB}" |
  sed -n '/=== CSV BEGIN ===/,/=== CSV END ===/p' | sed '1d;$d' \
    >"reports/benchmark/inference_${TAG}.csv"
kubectl -n "$NS" logs "job/${JOB}" | grep -E "^Железо" || true
echo "Сохранено: reports/benchmark/inference_${TAG}.csv"
