# Инфраструктура (Terraform, Google Cloud)

## Почему GCP

В задании предложены Yandex Cloud, VK Cloud, Selectel и Beget, но ментор разрешил другое облако с обоснованием. Я выбрал Google Cloud.

У меня есть кредиты GCP, поэтому кластер можно реально поднять и прогнать на нём нагрузочные тесты, а не ограничиваться `terraform plan`. Квоту на GPU T4 для spot-узла одобрили сразу, а она нужна для сравнения CPU и GPU на этапе 1. Плата за управление одним зональным кластером GKE (у меня это staging) покрывается бесплатным уровнем.

GitHub Actions подключается к GCP через Workload Identity Federation, поэтому JSON-ключи в секретах репозитория не нужны.

Структура и состав модулей такие же, как в примере из задания: VPC, Kubernetes, Storage, Monitoring.

## Структура

```
infrastructure/
├── modules/
│   ├── network/       VPC, подсеть, Cloud NAT, firewall, статический IP для Gateway
│   ├── kubernetes/    GKE, пулы CPU и GPU, KMS, сервисный аккаунт обучения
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

Production regional: если откажет зона, control plane и узлы в двух других продолжат работать. Узлы production на n2, а не e2: квота E2 в регионе 24 vCPU, и её занимает staging. GPU-пул только в staging, там же бенчмарк.

Бакет DVC и реестр образов вынесены в отдельное окружение `shared`: кластеры я пересоздаю, а данные и образы должны оставаться. У staging и production одинаковые `main.tf` и `variables.tf`, различаются только `terraform.tfvars`.

| Параметр | staging | production |
|---|---|---|
| Кластер | зональный, us-central1-a | regional, три зоны us-central1 |
| Узлы CPU | e2-standard-4, spot, 1–3 | n2-standard-4, обычные, 3–6 |
| Узлы GPU | n1-standard-4 + T4, spot, 0–1 | нет |
| Flow Logs | нет | да |
| SSH через IAP | да | нет |
| Защита от удаления | нет | да |
| Бюджет | $30 | $40 |

## Безопасность

Узлы приватные, без внешних IP, в интернет выходят через Cloud NAT. К API кластера подключаюсь через DNS-эндпоинт с проверкой IAM. Вход по IP закрыт, клиентские сертификаты не выдаются.

Входящий трафик разрешён только изнутри VPC и для health check балансировщика на порт 10256. Всё остальное запрещено правилом с логированием. NetworkPolicy работают через Dataplane V2, сами политики лежат в манифестах (этап 3).

Secrets в etcd шифруются ключом Cloud KMS, ключ ротируется раз в 90 дней. У узлов и у обучения свои сервисные аккаунты с минимальными правами, поды получают их через Workload Identity без ключей. API и frontend в GCP не ходят, поэтому аккаунта GCP у них нет.

Токены GitHub Actions принимаются только из этого репозитория (проверяю и имя, и числовой id: имя можно занять после удаления репозитория) и только из ветки `main` или PR в неё. Образы собирает аккаунт `github-ci`, ему доступны только реестр и чтение DVC. Деплоят отдельные аккаунты `github-deploy-staging` и `github-deploy-production`, каждый доступен только джобам своего GitHub Environment. В IAM у них только подключение к кластеру, права внутри выдаёт RBAC в namespace приложения (`deployment/kubernetes/platform/ci-rbac.yaml`). Email для алертов и платёжный аккаунт в репозиторий не попадают, они передаются через `TF_VAR_notification_email` и `TF_VAR_billing_account`.

Проверка через checkov 3.4.15: 153 проверки пройдено, 0 провалено, 18 пропущено. Причина каждого пропуска записана в коде рядом с ресурсом. Отчёт лежит в `docs/terraform/checkov.txt`.

## Запуск

```bash
gcloud auth login
gcloud auth application-default login
export TF_VAR_billing_account=$(gcloud billing projects describe credit-scoring-mlops \
  --format='value(billingAccountName)' | cut -d/ -f2)
export TF_VAR_notification_email=you@example.com

./infrastructure/scripts/bootstrap_state.sh

cd infrastructure/environments/shared && terraform init && terraform apply
cd ../staging && terraform init && terraform apply
cd ../../.. && ./scripts/gke_platform.sh staging
```

`gke_platform.sh` ставит Istio и создаёт Gateway на статическом IP из Terraform. Uptime check включается после деплоя приложения: `terraform apply -var enable_uptime_check=true`.

Порядок важен: `staging` и `production` выдают права на бакет DVC, а он создаётся в `shared`.

После работы:

```bash
./infrastructure/scripts/teardown.sh staging
```

Скрипт удаляет namespace приложения вместе с балансировщиками и дисками, которые создаёт Kubernetes в обход Terraform. У production он на время снимает защиту от удаления. После `destroy` скрипт показывает, что в проекте не осталось ВМ, дисков и IP.

Логи `terraform plan` для всех окружений и `apply` для shared лежат в `docs/terraform/`. Последний apply shared (`apply_shared_ci.txt`) разделил аккаунты CI на сборку и деплой.
