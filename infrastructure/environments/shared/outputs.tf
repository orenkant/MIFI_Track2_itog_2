output "dvc_remote_url" {
  value = module.storage.dvc_remote_url
}

output "registry_url" {
  value = module.storage.registry_url
}

output "ci_service_account" {
  value = module.ci.service_account
}

output "deployer_service_accounts" {
  value = module.ci.deployer_service_accounts
}

output "workload_identity_provider" {
  value = module.ci.workload_identity_provider
}

output "cloud_build_service_account" {
  value = module.ci.cloud_build_service_account
}

output "build_sources_bucket" {
  value = module.ci.build_sources_bucket
}
