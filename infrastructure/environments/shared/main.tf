# Долгоживущие ресурсы, общие для staging и production. Кластеры можно
# пересоздавать сколько угодно, данные DVC и образы при этом остаются.

module "storage" {
  source = "../../modules/storage"

  project_id = var.project_id
  region     = var.region
}

module "ci" {
  source = "../../modules/ci"

  project_id        = var.project_id
  region            = var.region
  github_repository = var.github_repository
  registry_id       = module.storage.registry_id
  dvc_bucket        = module.storage.dvc_bucket
}
