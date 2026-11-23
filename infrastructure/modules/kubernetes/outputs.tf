output "cluster_name" {
  value = google_container_cluster.this.name
}

output "cluster_location" {
  value = google_container_cluster.this.location
}

output "cluster_dns_endpoint" {
  value = google_container_cluster.this.control_plane_endpoints_config[0].dns_endpoint_config[0].endpoint
}

output "node_service_account" {
  value = google_service_account.nodes.email
}

output "workload_pool" {
  value = "${var.project_id}.svc.id.goog"
}

output "get_credentials" {
  description = "Команда для kubeconfig"
  value       = "gcloud container clusters get-credentials ${google_container_cluster.this.name} --location ${google_container_cluster.this.location} --project ${var.project_id} --dns-endpoint"
}

output "app_namespace" {
  value = local.app_namespace
}

output "api_service_account" {
  value = google_service_account.api.email
}

output "trainer_service_account" {
  value = google_service_account.trainer.email
}
