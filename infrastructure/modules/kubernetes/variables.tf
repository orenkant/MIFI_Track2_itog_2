variable "project_id" {
  type = string
}

variable "region" {
  type = string
}

variable "location" {
  description = "Зона (зональный кластер) или регион (regional-кластер)"
  type        = string
}

variable "gpu_zones" {
  description = "Зоны GPU-пула, во всех должны быть T4"
  type        = list(string)
  default     = ["us-central1-a"]
}

variable "name" {
  description = "Префикс имён ресурсов"
  type        = string
}

variable "environment" {
  type = string
}

variable "network_id" {
  type = string
}

variable "subnet_id" {
  type = string
}

variable "pods_range_name" {
  type = string
}

variable "services_range_name" {
  type = string
}

variable "node_tag" {
  type = string
}

variable "release_channel" {
  type    = string
  default = "REGULAR"
}

variable "master_authorized_cidrs" {
  description = "IP-адреса с доступом к публичному IP control plane. Пусто - только через DNS-эндпоинт с проверкой IAM"
  type        = list(string)
  default     = []
}

variable "deletion_protection" {
  type    = bool
  default = false
}

variable "cpu_machine_type" {
  type    = string
  default = "e2-standard-4"
}

variable "cpu_spot" {
  description = "Spot-ВМ дешевле в 3-4 раза, но их могут забрать в любой момент"
  type        = bool
  default     = true
}

variable "cpu_min_nodes" {
  description = "Минимум узлов во всём пуле (во всех зонах вместе)"
  type        = number
  default     = 1
}

variable "cpu_max_nodes" {
  description = "Максимум узлов во всём пуле (во всех зонах вместе)"
  type        = number
  default     = 3
}

variable "enable_gpu_pool" {
  type    = bool
  default = true
}

variable "gpu_machine_type" {
  type    = string
  default = "n1-standard-4"
}

variable "gpu_type" {
  type    = string
  default = "nvidia-tesla-t4"
}

variable "gpu_max_nodes" {
  description = "Квота проекта на T4 - 1 штука"
  type        = number
  default     = 1
}

variable "disk_size_gb" {
  type    = number
  default = 50
}

variable "dvc_bucket" {
  description = "Бакет DVC из окружения shared"
  type        = string
}
