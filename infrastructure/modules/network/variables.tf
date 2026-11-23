variable "project_id" {
  type = string
}

variable "region" {
  type = string
}

variable "name" {
  description = "Префикс имён ресурсов, например cs-staging"
  type        = string
}

variable "subnet_cidr" {
  description = "Диапазон подсети для узлов"
  type        = string
}

variable "pods_cidr" {
  description = "Вторичный диапазон для подов"
  type        = string
}

variable "services_cidr" {
  description = "Вторичный диапазон для сервисов"
  type        = string
}

variable "node_tag" {
  description = "Сетевой тег узлов GKE, на него вешаются правила firewall"
  type        = string
}

variable "enable_flow_logs" {
  description = "VPC Flow Logs (стоят денег, включаю только в production)"
  type        = bool
  default     = false
}

variable "enable_iap_ssh" {
  description = "Разрешить SSH на узлы только через IAP"
  type        = bool
  default     = false
}
