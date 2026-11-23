terraform {
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
}

# Алерты уровня инфраструктуры в Cloud Monitoring. Метрики приложения
# (задержка, 5xx, дрифт) собирает Prometheus в кластере, это этап 5.

locals {
  container_filter = join(" AND ", [
    "resource.type = \"k8s_container\"",
    "resource.label.cluster_name = \"${var.cluster_name}\"",
    "resource.label.namespace_name = \"${var.app_namespace}\"",
  ])
  # в Cloud Logging метки ресурса пишутся как resource.labels, в метриках - resource.label
  log_filter = join(" AND ", [
    "resource.type = \"k8s_container\"",
    "resource.labels.cluster_name = \"${var.cluster_name}\"",
    "resource.labels.namespace_name = \"${var.app_namespace}\"",
    "labels.\"k8s-pod/app\" = \"credit-scoring-api\"",
    "severity >= ERROR",
  ])
  runbook = "Порядок действий: docs/runbook.md"
}

resource "google_monitoring_notification_channel" "email" {
  project      = var.project_id
  display_name = "${var.name} email"
  type         = "email"

  labels = {
    email_address = var.notification_email
  }
}

resource "google_monitoring_alert_policy" "container_restarts" {
  project      = var.project_id
  display_name = "${var.name}: перезапуски контейнеров"
  combiner     = "OR"
  severity     = "ERROR"

  conditions {
    display_name = "Больше 3 перезапусков за 10 минут"
    condition_threshold {
      filter          = "metric.type = \"kubernetes.io/container/restart_count\" AND ${local.container_filter}"
      comparison      = "COMPARISON_GT"
      threshold_value = 3
      duration        = "0s"

      aggregations {
        alignment_period     = "600s"
        per_series_aligner   = "ALIGN_DELTA"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.label.pod_name"]
      }
    }
  }

  notification_channels = [google_monitoring_notification_channel.email.id]

  documentation {
    content   = "Под перезапускается по кругу (OOM, падение при старте, liveness probe). ${local.runbook}#перезапуски"
    mime_type = "text/markdown"
  }
}

resource "google_monitoring_alert_policy" "memory_limit" {
  project      = var.project_id
  display_name = "${var.name}: память близко к лимиту"
  combiner     = "OR"
  severity     = "WARNING"

  conditions {
    display_name = "Память контейнера > 90% лимита 5 минут"
    condition_threshold {
      filter          = "metric.type = \"kubernetes.io/container/memory/limit_utilization\" AND ${local.container_filter}"
      comparison      = "COMPARISON_GT"
      threshold_value = 0.9
      duration        = "300s"

      aggregations {
        alignment_period   = "60s"
        per_series_aligner = "ALIGN_MEAN"
      }
    }
  }

  notification_channels = [google_monitoring_notification_channel.email.id]

  documentation {
    content   = "Контейнеру скоро не хватит памяти, его убьёт OOM. ${local.runbook}#память"
    mime_type = "text/markdown"
  }
}

resource "google_monitoring_alert_policy" "node_cpu" {
  project      = var.project_id
  display_name = "${var.name}: CPU узлов"
  combiner     = "OR"
  severity     = "WARNING"

  conditions {
    display_name = "CPU узла > 85% доступного 15 минут"
    condition_threshold {
      filter          = "metric.type = \"kubernetes.io/node/cpu/allocatable_utilization\" AND resource.type = \"k8s_node\" AND resource.label.cluster_name = \"${var.cluster_name}\""
      comparison      = "COMPARISON_GT"
      threshold_value = 0.85
      duration        = "900s"

      aggregations {
        alignment_period   = "60s"
        per_series_aligner = "ALIGN_MEAN"
      }
    }
  }

  notification_channels = [google_monitoring_notification_channel.email.id]

  documentation {
    content   = "Узлы перегружены, автомасштабирование упёрлось в максимум пула. ${local.runbook}#cpu-узлов"
    mime_type = "text/markdown"
  }
}

# алерт по логам: ошибки в логах API
resource "google_monitoring_alert_policy" "api_error_logs" {
  project      = var.project_id
  display_name = "${var.name}: ошибки в логах API"
  combiner     = "OR"
  severity     = "ERROR"

  conditions {
    display_name = "Запись с severity >= ERROR"
    condition_matched_log {
      filter = local.log_filter
    }
  }

  # для алертов по логам обязателен лимит уведомлений
  alert_strategy {
    notification_rate_limit {
      period = "300s"
    }
    auto_close = "1800s"
  }

  notification_channels = [google_monitoring_notification_channel.email.id]

  documentation {
    content   = "В логах API ошибки. ${local.runbook}#ошибки-api"
    mime_type = "text/markdown"
  }
}

# проверка доступности API снаружи, включается, когда известен адрес Ingress
resource "google_monitoring_uptime_check_config" "api" {
  count        = var.uptime_host == "" ? 0 : 1
  project      = var.project_id
  display_name = "${var.name}: /health"
  timeout      = "10s"
  period       = "60s"

  http_check {
    path         = "/health"
    port         = 443
    use_ssl      = true
    validate_ssl = var.uptime_validate_ssl
  }

  monitored_resource {
    type = "uptime_url"
    labels = {
      project_id = var.project_id
      host       = var.uptime_host
    }
  }
}

resource "google_monitoring_alert_policy" "uptime" {
  count        = var.uptime_host == "" ? 0 : 1
  project      = var.project_id
  display_name = "${var.name}: API недоступен"
  combiner     = "OR"
  severity     = "CRITICAL"

  conditions {
    display_name = "Uptime check не проходит 2 минуты"
    condition_threshold {
      filter          = "metric.type = \"monitoring.googleapis.com/uptime_check/check_passed\" AND resource.type = \"uptime_url\" AND metric.label.check_id = \"${google_monitoring_uptime_check_config.api[0].uptime_check_id}\""
      comparison      = "COMPARISON_GT"
      threshold_value = 1
      duration        = "120s"

      aggregations {
        alignment_period     = "60s"
        per_series_aligner   = "ALIGN_NEXT_OLDER"
        cross_series_reducer = "REDUCE_COUNT_FALSE"
        group_by_fields      = ["resource.label.host"]
      }
    }
  }

  notification_channels = [google_monitoring_notification_channel.email.id]

  documentation {
    content   = "API не отвечает на /health. ${local.runbook}#api-недоступен"
    mime_type = "text/markdown"
  }
}

# бюджет окружения: считаю расходы по метке environment, которую провайдер
# ставит на все ресурсы (default_labels)
resource "google_billing_budget" "env" {
  billing_account = var.billing_account
  display_name    = "${var.name}-budget"

  budget_filter {
    projects               = ["projects/${data.google_project.this.number}"]
    labels                 = { environment = var.environment }
    calendar_period        = "MONTH"
    credit_types_treatment = "INCLUDE_SPECIFIED_CREDITS"
    # промо-кредиты не вычитаю, чтобы видеть реальный расход
    credit_types = ["FREE_TIER", "DISCOUNT", "SUSTAINED_USAGE_DISCOUNT"]
  }

  amount {
    specified_amount {
      currency_code = "USD"
      units         = tostring(var.budget_usd)
    }
  }

  dynamic "threshold_rules" {
    for_each = [0.25, 0.5, 0.9, 1.0]
    content {
      threshold_percent = threshold_rules.value
    }
  }

  all_updates_rule {
    monitoring_notification_channels = [google_monitoring_notification_channel.email.id]
    disable_default_iam_recipients   = false
  }
}

data "google_project" "this" {
  project_id = var.project_id
}
