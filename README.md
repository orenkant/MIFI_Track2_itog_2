# Кредитный скоринг: промышленное развертывание с MLOps-циклом

Итоговый проект по дисциплине «Автоматизация процессов доставки и развертывания моделей машинного обучения».

Модель оценивает вероятность дефолта клиента по кредитной карте. Датасет - [Default of Credit Card Clients](https://www.kaggle.com/datasets/uciml/default-of-credit-card-clients-dataset) (30 тысяч клиентов, 23 признака). Проект продолжает прошлую работу, где была модель и простой API. Здесь модель заменена на нейронную сеть в ONNX, а вокруг неё собраны облачная инфраструктура, CI/CD, мониторинг, контроль дрифта и переобучение.

## Архитектура

```mermaid
flowchart LR
    user[Клиент] --> gw

    subgraph gke[GKE: staging и production]
        gw[Istio Gateway<br/>Gateway API] --> front[Frontend<br/>Streamlit]
        gw -->|веса, A/B, shadow| api[API<br/>FastAPI + ONNX]
        front --> api
        api --> obs[Prometheus, Loki,<br/>Grafana, Alertmanager]
    end

    subgraph ci[GitHub Actions]
        test[тесты, сканеры] --> build[сборка] --> e2e[E2E в kind] --> push[пуш] --> deploy[canary]
    end

    subgraph gcp[Google Cloud: shared]
        dvc[(DVC в GCS)]
        ar[(Artifact Registry)]
    end

    dvc --> build
    push --> ar --> gke
    deploy --> gke

    subgraph loop[Переобучение: Airflow]
        batch[батч недели] --> drift[отчёт Evidently] --> train[обучение и проверки] --> reg[(MLflow Registry)]
    end
    reg -.->|вручную через DVC и CI| dvc
```

Модель лежит в DVC и попадает в образ API при сборке, поэтому версия образа однозначно задаёт версию модели. API не хранит состояние и масштабируется числом подов. Релизы, A/B и shadow делаются правилами Gateway API, приложение про них не знает.

Облако - Google Cloud. В задании были другие провайдеры, но ментор разрешил взять GCP с обоснованием: у меня есть кредиты GCP, квота на GPU T4 и бесплатное управление одним зональным кластером, поэтому всё можно было поднять и проверить по-настоящему. Подробнее в [infrastructure/README.md](infrastructure/README.md). Логи `terraform plan` и `apply` лежат в [docs/terraform](docs/terraform).

## Что сделано по этапам

### 1. Подготовка модели

Нейронная сеть на PyTorch, экспорт в ONNX вместе с предобработкой, INT8-квантизация, скрипт проверки конвертации, бенчмарк на e2, n2 и T4, нагрузочный тест Locust. Код в `src/models`, отчёт в [reports/benchmark/README.md](reports/benchmark/README.md).

| Модель | ROC-AUC на тесте | Размер |
|---|---|---|
| Прошлая модель, HistGradientBoosting | 0.7774 | - |
| PyTorch | 0.7756 | 56.2 КБ |
| pipeline.onnx, FP32 (в production) | 0.7756 | 76.4 КБ |
| pipeline.onnx, INT8 | 0.7754 | 34.4 КБ |

Сеть чуть уступает бустингу, но нейронная сеть требовалась по заданию. Перенос предобработки в граф ONNX ускорил ответ на одного клиента примерно в 90 раз. GPU для этой модели не нужен: на одном клиенте он в 5 раз медленнее CPU.

### 2. Инфраструктура

Terraform-модули для сети, Kubernetes, хранилища, мониторинга и доступов CI, окружения shared, staging и production, remote state в GCS. Пулы узлов CPU и GPU, приватные узлы, firewall, шифрование секретов через KMS. Код и описание в [infrastructure](infrastructure/README.md).

### 3. Контейнеры и Kubernetes

Многостадийные Dockerfile для API и frontend, модель в образ приходит через `dvc pull`. Манифесты на kustomize: rolling update, ConfigMap и Secret, HPA, PodDisruptionBudget, NetworkPolicy. Вместо Ingress взял Gateway API на Istio: ingress-nginx снят с поддержки, а веса для canary нужны всё равно. Файлы в `deployment/docker` и `deployment/kubernetes`.

### 4. CI/CD

Тесты и сканеры безопасности, сборка, проверка образов, полный прогон в kind, пуш и canary-релиз в staging и production с автоматическим откатом. Описание в [docs/cicd.md](docs/cicd.md).

### 5. Мониторинг

Prometheus, Grafana, Loki и Alertmanager, три дашборда, алерты по метрикам и логам с тестами. Описание в [docs/monitoring.md](docs/monitoring.md), действия при алертах в [docs/runbook.md](docs/runbook.md).

![API и модель в production](docs/screenshots/grafana-api-production.png)

### 6. Дрифт и версии модели

Отчёты и дашборд Evidently, проверки data drift, concept drift и падения качества. A/B и shadow для FP32 и INT8 проверены в kind и на GKE, версии ведутся в MLflow. Seldon Core не ставил: всё нужное есть в Gateway API. Описание в [docs/drift.md](docs/drift.md).

### 7. Переобучение и масштабирование

Airflow DAG раз в неделю проверяет новые данные, переобучает модель при дрифте или накоплении данных и сравнивает её с текущей. На шести неделях имитации переобучение запускалось трижды, текущую модель заменила одна новая версия. Автомасштабирование подов и узлов проверено на GKE под нагрузкой. Описание в [docs/retraining.md](docs/retraining.md).

## Запуск

Нужны Python 3.14, Docker, а для Kubernetes ещё kind, kubectl и helm.

```bash
python3.14 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
```

Данные и модель хранятся в закрытом бакете GCS. Если доступ есть, хватит `gcloud auth application-default login` и `dvc pull`. Без доступа скачайте `UCI_Credit_Card.csv` с Kaggle в `data/raw/` и соберите модель сами:

```bash
dvc repro
export MODEL_SOURCE=local   # образы возьмут модель из models/, а не из DVC
```

API и frontend в Docker:

```bash
./scripts/build_and_run.sh
# API: http://localhost:8000/docs, frontend: http://localhost:8501
```

Kubernetes локально, со всем стеком мониторинга:

```bash
./scripts/kind_up.sh
kubectl -n gateway port-forward svc/public-istio 8080:80
curl -H "X-API-Key: local-dev-key" -H "Content-Type: application/json" \
  -d @scripts/sample_request.json http://localhost:8080/api/predict
```

Отчёты дрифта и переобучение:

```bash
python -m src.monitoring.simulate   # недельные батчи в data/incoming
./scripts/airflow_up.sh             # Airflow: http://localhost:8081
```

Скрипт в конце печатает команды, которые запускают DAG на все шесть недель.

Облако: порядок `terraform apply` и удаления описан в [infrastructure/README.md](infrastructure/README.md), приложение дальше разворачивает CI. Для ручного деплоя скопируйте `secrets.env.example` в `secrets.env` в папке overlay и впишите свой ключ API.

Тесты: `pytest`. Тесты отчётов Evidently и DAG требуют своих окружений и без них пропускаются, в CI они запускаются отдельно.

## Структура

```
src/                 данные, обучение, ONNX, API, мониторинг дрифта, переобучение
frontend/            форма скоринга на Streamlit
airflow/             DAG переобучения и стенд для него
infrastructure/      Terraform
deployment/          Dockerfile, манифесты Kubernetes, мониторинг
scripts/             запуск стендов, релиз, эксперименты, нагрузка
loadtest/            сценарий Locust
tests/               тесты
reports/             результаты бенчмарков, дрифта, A/B, переобучения
docs/                описание этапов, runbook, скриншоты, логи Terraform
```

## Ограничения

Кластеры включены только на время проверок, поэтому постоянного адреса у сервиса нет, а деплой в CI без кластера пропускается.

Потока новых клиентов у меня нет, недельные батчи собраны из тестовой выборки, а concept drift в них сделан искусственно.

Airflow работает локально, в GKE я его не переносил. Новая модель из реестра попадает в production вручную, через DVC и обычный релиз.

Репликации в другие регионы и кеша на Redis нет, причины описаны в [docs/retraining.md](docs/retraining.md).
