output "service_account" {
  value = google_service_account.ci.email
}

output "workload_identity_provider" {
  description = "Значение для google-github-actions/auth"
  value       = google_iam_workload_identity_pool_provider.github.name
}
