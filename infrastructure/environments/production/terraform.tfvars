project_id  = "credit-scoring-mlops"
region      = "us-central1"
zone        = "us-central1-a"
environment = "production"
name        = "cs-prod"

subnet_cidr   = "10.20.0.0/20"
pods_cidr     = "10.21.0.0/16"
services_cidr = "10.22.0.0/20"

# production: обычные ВМ (spot могут забрать в любой момент), минимум 2 узла
# для отказоустойчивости, Flow Logs, без SSH, защита от случайного удаления
enable_flow_logs    = true
enable_iap_ssh      = false
cpu_machine_type    = "e2-standard-4"
cpu_spot            = false
cpu_min_nodes       = 2
cpu_max_nodes       = 5
enable_gpu_pool     = true
deletion_protection = true

dvc_bucket         = "credit-scoring-mlops-dvc"
notification_email = "alerts@example.com"
budget_usd         = 40
