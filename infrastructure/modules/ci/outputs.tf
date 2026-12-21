output "service_account" {
  value = google_service_account.ci.email
}

output "deployer_service_accounts" {
  value = { for env, sa in google_service_account.deployer : env => sa.email }
}

output "workload_identity_provider" {
  description = "Значение для google-github-actions/auth"
  value       = google_iam_workload_identity_pool_provider.github.name
}

output "cloud_build_service_account" {
  value = google_service_account.cloud_build.email
}

output "build_sources_bucket" {
  value = google_storage_bucket.build_sources.name
}
