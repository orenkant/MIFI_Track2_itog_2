#!/usr/bin/env bash
# Сборка GPU-образа бенчмарка в Cloud Build (CUDA-библиотеки - несколько гигабайт,
# локально их качать и потом пушить в Artifact Registry долго)
set -euo pipefail

cd "$(dirname "$0")/.."
PROJECT_ID="${PROJECT_ID:-credit-scoring-mlops}"
REGION="${REGION:-us-central1}"
TAG="gpu-$(git rev-parse --short HEAD)"
SA="cloud-build@${PROJECT_ID}.iam.gserviceaccount.com"

gcloud builds submit . \
  --project "$PROJECT_ID" \
  --region "$REGION" \
  --config deployment/cloudbuild/benchmark-gpu.yaml \
  --substitutions "_TAG=${TAG}" \
  --service-account "projects/${PROJECT_ID}/serviceAccounts/${SA}" \
  --gcs-source-staging-dir "gs://${PROJECT_ID}-cloudbuild/source"

echo "Образ: ${REGION}-docker.pkg.dev/${PROJECT_ID}/credit-scoring/benchmark:${TAG}"
