output "dvc_bucket" {
  value = google_storage_bucket.dvc.name
}

output "dvc_remote_url" {
  value = "gs://${google_storage_bucket.dvc.name}"
}

output "registry_id" {
  value = google_artifact_registry_repository.docker.repository_id
}

output "registry_url" {
  value = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.docker.repository_id}"
}
