variable "project_id" {
  type = string
}

variable "region" {
  type = string
}

variable "registry_name" {
  type    = string
  default = "credit-scoring"
}

variable "immutable_tags" {
  description = "Запрет перезаписи тегов. latest тогда не используется, только sha коммита"
  type        = bool
  default     = true
}
