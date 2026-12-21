project_id  = "credit-scoring-mlops"
region      = "us-central1"
location    = "us-central1-a"
environment = "staging"
name        = "cs-staging"

subnet_cidr   = "10.10.0.0/20"
pods_cidr     = "10.11.0.0/16"
services_cidr = "10.12.0.0/20"

# staging дешёвый: зональный кластер (управление покрывает free tier GKE), spot-узлы,
# без Flow Logs, можно удалить, SSH через IAP для отладки; здесь же GPU-пул для бенчмарка
enable_flow_logs = false
enable_iap_ssh   = true
cpu_machine_type = "e2-standard-4"
cpu_spot         = true
cpu_min_nodes    = 1
cpu_max_nodes    = 3
enable_gpu_pool  = true
# все зоны региона с T4: в одной зоне spot T4 бывает не достать
gpu_zones           = ["us-central1-a", "us-central1-b", "us-central1-c", "us-central1-f"]
deletion_protection = false

dvc_bucket = "credit-scoring-mlops-dvc"
budget_usd = 30
