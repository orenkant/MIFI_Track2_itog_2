#!/usr/bin/env bash
# Проверка алертов Prometheus: синтаксис и unit-тесты promtool.
# Правила лежат в PrometheusRule, promtool нужен обычный файл правил: вынимаю spec.
set -euo pipefail

cd "$(dirname "$0")/.."
PROMETHEUS_IMAGE="${PROMETHEUS_IMAGE:-prom/prometheus:v3.17.0}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

python3 -c "
import sys, yaml
rule = yaml.safe_load(open('deployment/monitoring/alerts.yaml'))
yaml.safe_dump(rule['spec'], open(sys.argv[1], 'w'), allow_unicode=True)
" "$tmp/rules.yaml"
cp deployment/monitoring/tests/alerts_test.yaml "$tmp/"
# promtool в образе работает от nobody
chmod -R a+rX "$tmp"

docker run --rm -v "$tmp:/rules" -w /rules --entrypoint promtool "$PROMETHEUS_IMAGE" check rules rules.yaml
docker run --rm -v "$tmp:/rules" -w /rules --entrypoint promtool "$PROMETHEUS_IMAGE" test rules alerts_test.yaml
