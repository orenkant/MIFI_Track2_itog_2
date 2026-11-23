project_id  = "credit-scoring-mlops"
region      = "us-central1"
zone        = "us-central1-a"
environment = "staging"
name        = "cs-staging"

subnet_cidr   = "10.10.0.0/20"
pods_cidr     = "10.11.0.0/16"
services_cidr = "10.12.0.0/20"

# staging дешёвый: spot-узлы, без Flow Logs, можно удалить, SSH через IAP для отладки
enable_flow_logs    = false
enable_iap_ssh      = true
cpu_machine_type    = "e2-standard-4"
cpu_spot            = true
cpu_min_nodes       = 1
cpu_max_nodes       = 3
enable_gpu_pool     = true
deletion_protection = false

dvc_bucket         = "credit-scoring-mlops-dvc"
notification_email = "alerts@example.com"
budget_usd         = 30
