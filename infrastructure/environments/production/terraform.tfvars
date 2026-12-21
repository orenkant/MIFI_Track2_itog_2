project_id  = "credit-scoring-mlops"
region      = "us-central1"
location    = "us-central1"
environment = "production"
name        = "cs-prod"

subnet_cidr   = "10.20.0.0/20"
pods_cidr     = "10.21.0.0/16"
services_cidr = "10.22.0.0/20"

# production: regional-кластер (control plane и узлы в трёх зонах), обычные ВМ
# (spot могут забрать в любой момент), от 3 до 6 узлов, Flow Logs, без SSH,
# защита от удаления. n2 вместо e2: у E2 квота 24 vCPU на регион, её занимает staging.
# GPU в production не нужен, бенчмарк делаю в staging.
enable_flow_logs    = true
enable_iap_ssh      = false
cpu_machine_type    = "n2-standard-4"
cpu_spot            = false
cpu_min_nodes       = 3
cpu_max_nodes       = 6
enable_gpu_pool     = false
deletion_protection = true

dvc_bucket = "credit-scoring-mlops-dvc"
budget_usd = 40
