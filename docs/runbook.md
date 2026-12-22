# Runbook

Что делать, когда приходит алерт. Каждый алерт ссылается сюда на свой раздел.

Алерты идут из трёх мест:

- Prometheus (`deployment/monitoring/alerts.yaml`): метрики API, модели и Gateway.
- Loki (`deployment/monitoring/rules/loki-alerts.yaml`): алерты по логам.
- Cloud Monitoring (Terraform, `infrastructure/modules/monitoring`): узлы, память, uptime, ошибки в Cloud Logging.

Первые два уходят в Alertmanager кластера, третий на почту.

Везде ниже `NS=credit-scoring-staging` или `credit-scoring-production`. Перед началом:

```bash
gcloud container clusters get-credentials cs-staging-gke --zone us-central1-a   # или cs-prod-gke --region us-central1
kubectl -n monitoring port-forward svc/grafana 3000:80        # дашборды, папка Credit scoring
kubectl -n monitoring port-forward svc/kps-alertmanager 9093:9093
```

Пароль Grafana: `kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d`.

Если причина в последнем релизе, быстрее всего откатиться: Actions → Rollback (окружение, при желании sha), либо локально `scripts/rollback.sh <env>`. Разбираться лучше уже после отката.

## API недоступен

Алерты: `CreditApiDown` (ни один под не отдаёт метрики или в Deployment 0 готовых реплик), uptime check `/api/health` в Cloud Monitoring.

1. `kubectl -n $NS get pods -l app=credit-scoring-api`. Если поды в `CrashLoopBackOff` или `ImagePullBackOff`, см. [Перезапуски](#перезапуски).
2. Если поды `Running` и готовы, а uptime check падает, проблема на пути к ним: `kubectl -n gateway get gateway public`, `kubectl -n $NS get httproute`. Условия `Accepted` и `Programmed` должны быть `True`.
3. Если подов нет: `kubectl -n $NS get deploy,hpa,events`. Частая причина в нехватке узлов (`FailedScheduling`), см. [CPU узлов](#cpu-узлов).
4. Если всё сломалось сразу после релиза, откатиться.

## Ошибки API

Алерты: `CreditApiHighErrorRate` (больше 5% ответов 5xx на `/predict*` за 5 минут), `CreditApiErrorLogs` (записи `ERROR` в Loki), ошибки в Cloud Logging.

1. Дашборд «Credit scoring: логи», панель «Ошибки и предупреждения API». У необработанных ошибок в записи есть поле `traceback`.
2. Тот же запрос в Explore: `{namespace="$NS", app="credit-scoring-api", level="ERROR"}`.
3. Если ошибки идут только с одного пода (метка `pod`), удалить под, его пересоздаст Deployment.
4. Если ошибки начались с релиза (сверить `revision` в таблице «Загруженная модель»), откатиться.
5. 5xx без записей в логах API значат, что ответ отдаёт Gateway (503, нет живых подов). Тогда см. [API недоступен](#api-недоступен).

## Ошибки canary

Алерт: `CreditCanaryErrors` (больше 5% 5xx у `credit-scoring-api-canary` на Gateway).

Во время релиза `scripts/canary_release.sh` сам проверяет эти метрики и при новом критичном алерте возвращает трафик на stable. Если алерт горит вне релиза, значит canary-Deployment остался после прерванного джоба.

1. `kubectl -n $NS get httproute credit-scoring-api -o yaml`: вес canary в правиле с весами должен быть 0.
2. Если не 0, вернуть весь трафик на stable: `scripts/rollback.sh <env>` (рендер и apply, веса 100/0).
3. Удалить остаток: `kubectl -n $NS delete deployment credit-scoring-api-canary`.
4. Логи canary перед удалением: `kubectl -n $NS logs -l app=credit-scoring-api,track=canary --tail=200`.

## Высокая задержка

Алерты: `CreditApiHighLatency` (p95 `/predict*` выше 500 мс 10 минут), `CreditApiSlowRequests` (больше 10 запросов дольше секунды за 5 минут, по логам).

1. Дашборд «API и модель». Сравнить «Время инференса onnxruntime» с «Задержка /predict»:
   - растёт инференс: модель или CPU пода;
   - инференс ровный, а запрос медленный: очередь в поде, см. «Запросов в обработке».
2. «CPU подов API»: если поды упираются в limit, а HPA не добавляет реплик, см. [HPA на максимуме](#hpa-на-максимуме).
3. «Средний размер батча»: большие батчи по 1000 клиентов законно идут дольше. Это не авария, если они от одного клиента.
4. Медленные запросы по логам: `{namespace="$NS", app="credit-scoring-api"} | json | duration_ms > 1000`.

## Сдвиг доли дефолтов

Алерт: `CreditModelDefaultShareShift`. За час модель отнесла к дефолту меньше 10% или больше 35% клиентов, а на тестовой выборке было 20%. Алерт срабатывает, только если за час было больше 200 предсказаний.

Само по себе это ещё не ошибка: может смениться поток заявок. Но так же выглядит и сломанная модель или поменявшийся формат входа.

1. Таблица «Загруженная модель»: какая `model_version` и какой `md5`, совпадают ли они с ожидаемыми (`/api/ready`).
2. Если сдвиг начался вместе с релизом новой модели, откатиться.
3. «Распределение вероятности дефолта»: если все предсказания собрались в одном месте (0 или 1), проблема во входных данных. Например, клиент шлёт суммы не в той валюте или с пропусками, заменёнными нулями.
4. Если поток действительно поменялся, прогнать отчёт дрифта по свежему батчу (`docker compose run --rm drift data/incoming/<дата>.csv`, см. [drift.md](drift.md)): какие признаки сдвинулись и упало ли качество. При `retrain_recommended` нужно переобучение. Порог в алерте менять только после этого.
5. Если идёт A/B или shadow, сравнить долю дефолтов по `model_version` в ряду «Версии модели». Сдвиг только у версии B - это проблема кандидата: `scripts/model_experiment.sh <overlay> stop`.

## Перезапуски

Алерты: `CreditApiPodRestarts` (больше 2 перезапусков за 15 минут), «перезапуски контейнеров» в Cloud Monitoring.

1. `kubectl -n $NS describe pod <под>`, раздел `Last State`:
   - `OOMKilled`: см. [Память](#память);
   - `Error` с кодом выхода: смотреть логи прошлого запуска, `kubectl -n $NS logs <под> --previous`;
   - падает liveness probe: под не успевает ответить на `/health`, обычно из-за перегрузки CPU.
2. Если API падает при старте, в логах не будет строки «модель загружена». Значит, в образе нет модели или повреждён `meta.json`. Такой образ нужно откатить.

## Память

Алерт Cloud Monitoring: память контейнера выше 90% лимита 5 минут.

1. Дашборд «API и модель», панель «Память подов API». Если память растёт ровно и не падает, похоже на утечку. Рестарт пода даст время, а причину ищем по релизам.
2. Если скачки совпадают с большими батчами, это ожидаемо. В этом случае поднять лимит памяти в `deployment/kubernetes/base/api-deployment.yaml` и выкатить через CI.

## CPU узлов

Алерт Cloud Monitoring: CPU узла выше 85% доступного 15 минут.

1. `kubectl top nodes`, `kubectl top pods -A --sort-by=cpu`. Нужно понять, кто ест CPU: API или системные поды и мониторинг.
2. Если автоскейлер пула упёрся в максимум, поднять `max_node_count` в `infrastructure/environments/<env>` и сделать `terraform apply`. Перед этим проверить квоту CPU в регионе.

## HPA на максимуме

Алерт: `CreditApiHpaAtMax` (HPA 15 минут держит максимум реплик).

1. Если нагрузка настоящая (дашборд Gateway, «Запросов в секунду всего»), поднять `maxReplicas` в overlay окружения.
2. Если трафик обычный, а CPU подов высокий, вероятно, новая версия стала медленнее. Сравнить с прошлым релизом и при необходимости откатиться.

## Неверный API-ключ

Алерт: `CreditApiAuthFailures` (больше 20 ответов 401 за 5 минут, по логам).

1. Адрес клиента API в лог не пишет, поэтому смотрю на характер потока. Если запросы идут ровно, скорее всего это клиент со старым ключом после смены секрета.
2. Если похоже на подбор ключа, сменить `API_KEY` в GitHub Environment и выкатить релиз. Ключ берётся из Secret, а у Secret хеш в имени, поэтому поды перезапустятся.

## Проверка, что алерты вообще доходят

В Alertmanager всегда горит `Watchdog`. Если его нет, Prometheus не отправляет алерты. Правила Prometheus проверяются в CI: `scripts/test_alerts.sh` (`promtool check rules` и unit-тесты из `deployment/monitoring/tests`). Правила Loki видны так: `kubectl -n monitoring port-forward svc/loki 3100:3100`, затем `curl localhost:3100/prometheus/api/v1/rules`.
