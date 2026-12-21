# main.tf и variables.tf у staging и production одинаковые,
# окружения отличаются только terraform.tfvars и префиксом state

module "network" {
  source = "../../modules/network"

  project_id    = var.project_id
  region        = var.region
  name          = var.name
  subnet_cidr   = var.subnet_cidr
  pods_cidr     = var.pods_cidr
  services_cidr = var.services_cidr
  node_tag      = "${var.name}-node"

  enable_flow_logs = var.enable_flow_logs
  enable_iap_ssh   = var.enable_iap_ssh
}

module "kubernetes" {
  source = "../../modules/kubernetes"

  project_id  = var.project_id
  region      = var.region
  location    = var.location
  name        = var.name
  environment = var.environment

  network_id          = module.network.network_id
  subnet_id           = module.network.subnet_id
  pods_range_name     = module.network.pods_range_name
  services_range_name = module.network.services_range_name
  node_tag            = module.network.node_tag
  dvc_bucket          = var.dvc_bucket

  cpu_machine_type    = var.cpu_machine_type
  cpu_spot            = var.cpu_spot
  cpu_min_nodes       = var.cpu_min_nodes
  cpu_max_nodes       = var.cpu_max_nodes
  enable_gpu_pool     = var.enable_gpu_pool
  gpu_zones           = var.gpu_zones
  deletion_protection = var.deletion_protection
}

module "monitoring" {
  source = "../../modules/monitoring"

  project_id          = var.project_id
  name                = var.name
  environment         = var.environment
  cluster_name        = module.kubernetes.cluster_name
  app_namespace       = module.kubernetes.app_namespace
  notification_email  = var.notification_email
  billing_account     = var.billing_account
  budget_usd          = var.budget_usd
  enable_uptime_check = var.enable_uptime_check
  uptime_host         = module.network.gateway_ip
}
