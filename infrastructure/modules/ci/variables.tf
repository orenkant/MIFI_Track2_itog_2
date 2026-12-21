variable "project_id" {
  type = string
}

variable "region" {
  type = string
}

variable "github_repository" {
  description = "Репозиторий в формате owner/name"
  type        = string
}

variable "github_repository_id" {
  description = "Числовой id репозитория из api.github.com/repos/<owner>/<name>"
  type        = string
}

variable "github_owner_id" {
  description = "Числовой id владельца репозитория (owner.id в api.github.com)"
  type        = string
}

variable "pool_id" {
  description = "После удаления pool 30 дней числится удалённым, для пересоздания нужен другой id"
  type        = string
  default     = "github"
}

variable "registry_id" {
  type = string
}

variable "dvc_bucket" {
  type = string
}
