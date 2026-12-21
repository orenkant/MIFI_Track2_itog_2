#!/usr/bin/env bash
# Разовая подготовка проекта до terraform init: API и бакет для remote state.
# Бакет не в Terraform: ему негде было бы хранить состояние самого бакета.
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-credit-scoring-mlops}"
REGION="${REGION:-us-central1}"
BUCKET="${BUCKET:-${PROJECT_ID}-tfstate}"

gcloud config set project "$PROJECT_ID"

gcloud services enable \
  compute.googleapis.com container.googleapis.com cloudkms.googleapis.com \
  artifactregistry.googleapis.com storage.googleapis.com iam.googleapis.com \
  iamcredentials.googleapis.com sts.googleapis.com cloudresourcemanager.googleapis.com \
  monitoring.googleapis.com logging.googleapis.com billingbudgets.googleapis.com \
  cloudbuild.googleapis.com cloudquotas.googleapis.com

if gcloud storage buckets describe "gs://${BUCKET}" >/dev/null 2>&1; then
  echo "Бакет gs://${BUCKET} уже есть"
else
  gcloud storage buckets create "gs://${BUCKET}" \
    --location="$REGION" \
    --default-storage-class=STANDARD \
    --uniform-bucket-level-access \
    --public-access-prevention
fi

# версии state нужны, чтобы откатиться, если state испортится
gcloud storage buckets update "gs://${BUCKET}" --versioning
gcloud storage buckets describe "gs://${BUCKET}" \
  --format="yaml(name,location,versioning_enabled,public_access_prevention)"
