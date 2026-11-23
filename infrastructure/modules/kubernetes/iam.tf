data "google_project" "this" {
  project_id = var.project_id
}

# у узлов свой сервисный аккаунт с минимумом прав вместо Compute Engine default
resource "google_service_account" "nodes" {
  project      = var.project_id
  account_id   = "${var.name}-nodes"
  display_name = "GKE nodes (${var.environment})"
}

resource "google_project_iam_member" "nodes" {
  for_each = toset([
    "roles/logging.logWriter",
    "roles/monitoring.metricWriter",
    "roles/monitoring.viewer",
    "roles/stackdriver.resourceMetadata.writer",
    "roles/artifactregistry.reader",
  ])

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.nodes.email}"
}

# ключ для шифрования Secrets в etcd (application-layer secrets encryption)
resource "random_id" "kms_suffix" {
  byte_length = 2
}

# key ring в GCP удалить нельзя, поэтому суффикс: после destroy можно создать заново
resource "google_kms_key_ring" "gke" {
  project  = var.project_id
  name     = "${var.name}-gke-${random_id.kms_suffix.hex}"
  location = var.region
}

resource "google_kms_crypto_key" "secrets" {
  # checkov:skip=CKV_GCP_82:кластеры пересоздаются через destroy, prevent_destroy бы это сломал; версии ключа GCP и так удаляет только через 30 дней
  name            = "secrets"
  key_ring        = google_kms_key_ring.gke.id
  rotation_period = "7776000s"
}

resource "google_kms_crypto_key_iam_member" "gke_agent" {
  crypto_key_id = google_kms_crypto_key.secrets.id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:service-${data.google_project.this.number}@container-engine-robot.iam.gserviceaccount.com"
}
