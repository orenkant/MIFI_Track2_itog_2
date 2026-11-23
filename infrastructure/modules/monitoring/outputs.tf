output "notification_channel" {
  value = google_monitoring_notification_channel.email.id
}

output "alert_policies" {
  value = concat(
    [
      google_monitoring_alert_policy.container_restarts.display_name,
      google_monitoring_alert_policy.memory_limit.display_name,
      google_monitoring_alert_policy.node_cpu.display_name,
      google_monitoring_alert_policy.api_error_logs.display_name,
    ],
    google_monitoring_alert_policy.uptime[*].display_name,
  )
}
