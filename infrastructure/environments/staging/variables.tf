variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "us-central1"
}

variable "location" {
  description = "Зона - зональный кластер, регион - regional (три зоны)"
  type        = string
}

variable "environment" {
  type = string
}

variable "name" {
  description = "Префикс имён ресурсов"
  type        = string
}

variable "subnet_cidr" {
  type = string
}

variable "pods_cidr" {
  type = string
}

variable "services_cidr" {
  type = string
}

variable "enable_flow_logs" {
  type    = bool
  default = false
}

variable "enable_iap_ssh" {
  type    = bool
  default = false
}

variable "dvc_bucket" {
  description = "Создаётся в environments/shared, его нужно применить раньше"
  type        = string
}

variable "cpu_machine_type" {
  type    = string
  default = "e2-standard-4"
}

variable "cpu_spot" {
  type    = bool
  default = true
}

variable "cpu_min_nodes" {
  type    = number
  default = 1
}

variable "cpu_max_nodes" {
  type    = number
  default = 3
}

variable "enable_gpu_pool" {
  type    = bool
  default = true
}

variable "gpu_zones" {
  description = "Зоны GPU-пула, во всех должны быть T4"
  type        = list(string)
  default     = ["us-central1-a"]
}

variable "deletion_protection" {
  type    = bool
  default = false
}

variable "notification_email" {
  description = "Передаётся через TF_VAR_notification_email"
  type        = string
  sensitive   = true
}

variable "billing_account" {
  description = "Передаётся через TF_VAR_billing_account"
  type        = string
  sensitive   = true
}

variable "budget_usd" {
  type    = number
  default = 30
}

variable "enable_uptime_check" {
  description = "Включаю после деплоя приложения"
  type        = bool
  default     = false
}
