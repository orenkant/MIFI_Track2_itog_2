output "network_name" {
  value = module.network.network_name
}

output "subnet_name" {
  value = module.network.subnet_name
}

output "cluster_name" {
  value = module.kubernetes.cluster_name
}

output "get_credentials" {
  value = module.kubernetes.get_credentials
}

output "app_namespace" {
  value = module.kubernetes.app_namespace
}

output "api_service_account" {
  value = module.kubernetes.api_service_account
}

output "cluster_location" {
  value = module.kubernetes.cluster_location
}
