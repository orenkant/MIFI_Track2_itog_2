# Инфраструктура (Terraform, Google Cloud)

## Почему GCP

В задании предложены Yandex Cloud, VK Cloud, Selectel и Beget, но ментор разрешил другое облако с обоснованием. Я выбрал Google Cloud:

- у меня есть кредиты GCP, поэтому кластер можно было реально поднять и прогнать на нём нагрузочные тесты, а не ограничиваться `terraform plan`;
- в GCP квоту на GPU T4 для spot-узла одобрили сразу, а она нужна для сравнения CPU и GPU на этапе 1;
- плата за управление одним зональным кластером GKE покрывается бесплатным уровнем, платить нужно только за узлы;
- GitHub Actions подключается к GCP через Workload Identity Federation, без JSON-ключей в секретах репозитория.

Структура и состав модулей такие же, как в примере из задания: VPC, Kubernetes, Storage, Monitoring.

## Структура

```
infrastructure/
├── modules/
│   ├── network/       VPC, подсеть, Cloud NAT, firewall
│   ├── kubernetes/    GKE, пулы CPU и GPU, KMS, сервисные аккаунты подов
│   ├── storage/       бакет DVC, Artifact Registry
│   ├── monitoring/    алерты Cloud Monitoring, uptime check, бюджет
│   └── ci/            доступ GitHub Actions (Workload Identity Federation)
├── environments/
│   ├── shared/        долгоживущее: storage + ci
│   ├── staging/
│   └── production/
└── scripts/
    ├── bootstrap_state.sh   API и бакет для state, один раз
    └── teardown.sh          удаление staging/production
```

Remote state лежит в `gs://credit-scoring-mlops-tfstate`, у каждого окружения свой префикс. У бакета включено версионирование.

Бакет DVC и реестр образов вынесены в отдельное окружение `shared`: кластеры я пересоздаю, а данные и образы должны оставаться. У staging и production одинаковые `main.tf` и `variables.tf`, различаются только `terraform.tfvars`.

| Параметр | staging | production |
|---|---|---|
| Узлы CPU | e2-standard-4, spot, 1–3 | e2-standard-4, обычные, 2–5 |
| Узлы GPU | n1-standard-4 + T4, spot, 0–1 | так же |
| Flow Logs | нет | да |
| SSH через IAP | да | нет |
| Защита от удаления | нет | да |
| Бюджет | $30 | $40 |

## Безопасность

- Узлы приватные, без внешних IP, в интернет выходят через Cloud NAT.
- Доступ к API кластера идёт через DNS-эндпоинт с проверкой IAM. Вход по IP закрыт, клиентские сертификаты не выдаются.
- Входящий трафик разрешён только изнутри VPC и от health check балансировщика, всё остальное запрещено правилом с логированием.
- NetworkPolicy применяются через Dataplane V2, сами политики лежат в манифестах (этап 3).
- Secrets в etcd шифруются ключом Cloud KMS с ротацией раз в 90 дней.
- У узлов, API и обучения свои сервисные аккаунты с минимальными правами. Поды получают их через Workload Identity, ключей нет.
- GitHub Actions принимается только из этого репозитория и только из ветки `main`.

Проверка через checkov: 110 проверок пройдено, 0 провалено, 16 пропущено. Причина каждого пропуска записана в коде рядом с ресурсом. Отчёт лежит в `docs/terraform/checkov.txt`.

## Запуск

```bash
gcloud auth login
gcloud auth application-default login
export TF_VAR_billing_account=$(gcloud billing projects describe credit-scoring-mlops \
  --format='value(billingAccountName)' | cut -d/ -f2)

./infrastructure/scripts/bootstrap_state.sh

cd infrastructure/environments/shared && terraform init && terraform apply
cd ../staging && terraform init && terraform apply
$(terraform output -raw get_credentials)
```

Порядок важен: `staging` и `production` выдают права на бакет DVC, а он создаётся в `shared`.

После работы:

```bash
./infrastructure/scripts/teardown.sh staging
```

Скрипт удаляет namespace приложения вместе с балансировщиками и дисками, которые создаёт Kubernetes в обход Terraform. У production он на время снимает защиту от удаления. После `destroy` скрипт показывает, что в проекте не осталось ВМ, дисков и IP.

Логи `terraform plan` для всех окружений лежат в `docs/terraform/`.
