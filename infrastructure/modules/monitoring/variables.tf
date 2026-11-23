variable "project_id" {
  type = string
}

variable "name" {
  type = string
}

variable "environment" {
  type = string
}

variable "cluster_name" {
  type = string
}

variable "app_namespace" {
  type = string
}

variable "notification_email" {
  type = string
}

variable "billing_account" {
  description = "ID платёжного аккаунта. В репозиторий не кладу, передаю через TF_VAR_billing_account"
  type        = string
  sensitive   = true
}

variable "budget_usd" {
  type    = number
  default = 30
}

variable "uptime_host" {
  description = "Хост Ingress для uptime check, пусто - проверка не создаётся"
  type        = string
  default     = ""
}

variable "uptime_validate_ssl" {
  description = "false, пока сертификат самоподписанный"
  type        = bool
  default     = false
}
