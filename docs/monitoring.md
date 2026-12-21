# Мониторинг (этап 5)

В каждом кластере стоит свой стек в namespace `monitoring`. Его ставит `scripts/monitoring_up.sh`: в GKE из `scripts/gke_platform.sh`, локально и в CI из `scripts/kind_up.sh`. Всё одинаково в kind и в GKE, поэтому managed Prometheus в GKE выключен.

Состав стека:

- kube-prometheus-stack 96.9.1: Prometheus, Alertmanager, Grafana, node-exporter, kube-state-metrics;
- Loki 7.7.0, одним процессом с файловым хранилищем, логи хранятся 3 дня;
- Grafana Alloy 1.17.0 собирает логи подов. Promtail не взял: он объявлен устаревшим.

Values чартов и объекты приложения лежат в `deployment/monitoring`. Пароль Grafana генерируется при установке и в git не попадает.

## Метрики API

API отдаёт метрики на отдельном порту 9000 (`src/api/observability.py`). Наружу через Gateway он не выходит, а NetworkPolicy пускает к нему только namespace `monitoring`.

Метрики сервиса: `http_requests_total`, `http_request_duration_seconds` и `http_requests_in_progress`. Метка `route` в них хранит шаблон пути, а не сам путь, чтобы случайные URL не плодили серии.

Метрики модели:

- `model_inference_duration_seconds`: время onnxruntime без HTTP;
- `model_batch_size`;
- `model_predictions_total` по классам;
- `model_default_probability`: распределение вероятности дефолта;
- `model_info`: версия модели, коммит и md5;
- `api_auth_failures_total`.

Prometheus собирает их через ServiceMonitor с метки `track`, так stable и canary различаются на графиках и в проверках релиза. С Istio Gateway снимается `istio_requests_total` по сервису назначения. Это трафик глазами пользователя, в том числе 503 при отсутствии живых подов, которых API сам не увидит. Узлы, поды и HPA дают node-exporter, cadvisor и kube-state-metrics из чарта.

## Логи

API запускается через `src/api/serve.py`, поэтому JSON идёт с первой строки, включая сообщения uvicorn и предупреждения Python. Это понадобилось после первого деплоя в staging. Uvicorn писал стартовые строки текстом в stderr, GKE пометил их как ERROR, и сработал алерт Cloud Monitoring по ошибкам в логах.

На каждый запрос API пишет одну строку JSON: `severity`, `route`, `status`, `duration_ms`, `batch_size`, `model_version`. При необработанной ошибке добавляется `traceback`. Пробы `/health` и `/ready` не логируются.

Alloy читает логи через API Kubernetes, без hostPath на узлах, и вешает метки `namespace`, `pod`, `app`, `track` и `level` (из `severity`). Остальные поля разбираются запросом: `{app="credit-scoring-api"} | json | duration_ms > 200`. В GKE те же строки попадают в Cloud Logging, и `severity` там тоже распознаётся. На этом построен алерт по ошибкам из Terraform.

## Дашборды

Три дашборда в папке Credit scoring, лежат как JSON в `deployment/monitoring/dashboards`, их подхватывает sidecar Grafana.

- «API и модель»: RPS, доля 5xx, p50/p95/p99, p95 по stable и canary, предсказания по классам, доля дефолтов за час против 20% на тестовой выборке, тепловая карта вероятностей, время инференса, CPU и память подов, реплики HPA, перезапуски.
- «Gateway и canary»: доля трафика на canary, 5xx у canary и stable, запросы, коды ответов и p95 по сервисам назначения.
- «Логи»: записи по уровням, коды ответов и p95 по логам, ошибки и предупреждения, медленные запросы.

## Алерты

У каждого алерта есть `runbook_url` на свой раздел в [runbook.md](runbook.md).

Prometheus (`alerts.yaml`):

- `CreditApiDown`: нет ни одного живого пода;
- `CreditApiHighErrorRate`: больше 5% 5xx на `/predict*`;
- `CreditApiHighLatency`: p95 выше 500 мс;
- `CreditModelDefaultShareShift`: доля дефолтов за час вне 10–35%;
- `CreditApiPodRestarts`, `CreditApiHpaAtMax`;
- `CreditCanaryErrors`: 5xx у canary на Gateway.

Loki (`rules/loki-alerts.yaml`):

- `CreditApiErrorLogs`: записи `ERROR`;
- `CreditApiAuthFailures`: больше 20 ответов 401 за 5 минут;
- `CreditApiSlowRequests`: запросы дольше секунды.

Loki отправляет алерты в тот же Alertmanager. Там же правило: пока горит `CreditApiDown`, алерты на ошибки и задержку не отправляются.

Алерты Cloud Monitoring из Terraform (узлы, память, uptime, ошибки в Cloud Logging) остаются. Они работают вне кластера и сработают, даже если упадёт сам стек мониторинга. Уведомления от них идут на почту. Для Alertmanager можно включить Telegram: `TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... scripts/monitoring_up.sh`.

Правила проверяются в CI: `scripts/test_alerts.sh` запускает `promtool check rules` и unit-тесты из `deployment/monitoring/tests/alerts_test.yaml`. В тестах есть случаи, когда алерт должен сработать, и когда не должен (1% ошибок, 20% дефолтов).

## Проверка canary по метрикам

`scripts/canary_release.sh` на каждом шаге весов после синтетической проверки ждёт два scrape и спрашивает у Prometheus:

- долю 5xx у canary на Gateway: по разнице счётчиков до и после шага, а не через `rate()`. Серия canary на Gateway появляется с первым запросом, а шаг может уложиться в один scrape;
- p95 canary и stable по метрикам приложения за 2 минуты;
- критичные алерты в namespace, которых не было до начала релиза.

Шаг не проходит, если ошибок больше 1%, p95 выше 500 мс или в 1,5 раза выше, чем у stable, либо появился новый критичный алерт. Тогда трафик возвращается на stable. После promote проверяются только новые алерты.

CI ходит в Prometheus через proxy API-сервера. В RBAC у аккаунта деплоя право `services/proxy` только на `kps-prometheus:9090`, к Grafana и Alertmanager доступа нет. В CI стоит `REQUIRE_PROMETHEUS=1`: без Prometheus релиз не пойдёт.

Чтобы первый всплеск запросов был виден в `rate()`, API при старте создаёт серии для `/predict`, `/predict_batch` и обоих классов с нулями. Без этого у свежих подов stable p95 выходил пустым.

## Что проверил в kind

Prometheus видит оба пода API и Gateway, все правила в состоянии `ok`, Grafana подключила Prometheus и Loki, все запросы дашбордов возвращают данные.

Проверил и срабатывание алертов:

- 30 запросов с неверным ключом вызвали `CreditApiAuthFailures` из Loki;
- после `kubectl scale --replicas=0` загорелся `CreditApiDown`;
- тестовый критичный алерт во время canary вернул трафик на stable (веса 100/0) с причиной «новые критичные алерты в namespace»;
- тот же алерт, загоревшийся до релиза, релиз не остановил.
