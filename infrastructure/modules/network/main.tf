terraform {
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
}

resource "google_compute_network" "vpc" {
  project                 = var.project_id
  name                    = "${var.name}-vpc"
  auto_create_subnetworks = false
  routing_mode            = "REGIONAL"
}

resource "google_compute_subnetwork" "gke" {
  project       = var.project_id
  region        = var.region
  name          = "${var.name}-gke"
  network       = google_compute_network.vpc.id
  ip_cidr_range = var.subnet_cidr

  # узлы без внешних IP ходят в Artifact Registry и GCS по внутренней сети Google
  private_ip_google_access = true

  secondary_ip_range {
    range_name    = "pods"
    ip_cidr_range = var.pods_cidr
  }

  secondary_ip_range {
    range_name    = "services"
    ip_cidr_range = var.services_cidr
  }

  dynamic "log_config" {
    for_each = var.enable_flow_logs ? [1] : []
    content {
      aggregation_interval = "INTERVAL_10_MIN"
      flow_sampling        = 0.5
      metadata             = "INCLUDE_ALL_METADATA"
    }
  }
}

# у узлов нет внешних IP, выход в интернет (Docker Hub, Helm-чарты) через NAT
resource "google_compute_router" "router" {
  project = var.project_id
  region  = var.region
  name    = "${var.name}-router"
  network = google_compute_network.vpc.id
}

resource "google_compute_router_nat" "nat" {
  project                            = var.project_id
  region                             = var.region
  name                               = "${var.name}-nat"
  router                             = google_compute_router.router.name
  nat_ip_allocate_option             = "AUTO_ONLY"
  source_subnetwork_ip_ranges_to_nat = "LIST_OF_SUBNETWORKS"

  subnetwork {
    name                    = google_compute_subnetwork.gke.id
    source_ip_ranges_to_nat = ["ALL_IP_RANGES"]
  }

  log_config {
    enable = true
    filter = "ERRORS_ONLY"
  }
}

# аналог security groups: правила firewall на тег узлов
resource "google_compute_firewall" "allow_internal" {
  project   = var.project_id
  name      = "${var.name}-allow-internal"
  network   = google_compute_network.vpc.name
  direction = "INGRESS"
  priority  = 1000

  source_ranges = [var.subnet_cidr, var.pods_cidr, var.services_cidr]

  allow {
    protocol = "tcp"
  }
  allow {
    protocol = "udp"
  }
  allow {
    protocol = "icmp"
  }
}

# Gateway Istio - это Service типа LoadBalancer, перед ним сетевой балансировщик
# (passthrough). Он проверяет узлы на порту 10256 с диапазонов Google
resource "google_compute_firewall" "allow_health_checks" {
  project   = var.project_id
  name      = "${var.name}-allow-health-checks"
  network   = google_compute_network.vpc.name
  direction = "INGRESS"
  priority  = 1000

  source_ranges = ["35.191.0.0/16", "209.85.152.0/22", "209.85.204.0/22"]
  target_tags   = [var.node_tag]

  allow {
    protocol = "tcp"
    ports    = ["10256"]
  }
}

resource "google_compute_firewall" "allow_iap_ssh" {
  count     = var.enable_iap_ssh ? 1 : 0
  project   = var.project_id
  name      = "${var.name}-allow-iap-ssh"
  network   = google_compute_network.vpc.name
  direction = "INGRESS"
  priority  = 1000

  source_ranges = ["35.235.240.0/20"]
  target_tags   = [var.node_tag]

  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
}

# всё остальное снаружи запрещено явно, с логированием попыток
resource "google_compute_firewall" "deny_all_ingress" {
  project   = var.project_id
  name      = "${var.name}-deny-all-ingress"
  network   = google_compute_network.vpc.name
  direction = "INGRESS"
  priority  = 65534

  source_ranges = ["0.0.0.0/0"]

  deny {
    protocol = "all"
  }

  log_config {
    metadata = "EXCLUDE_ALL_METADATA"
  }
}

# постоянный внешний IP для Gateway (Service type=LoadBalancer): адрес не меняется
# при пересоздании сервиса, на него смотрит uptime check
resource "google_compute_address" "gateway" {
  project      = var.project_id
  region       = var.region
  name         = "${var.name}-gateway-ip"
  address_type = "EXTERNAL"
  network_tier = "PREMIUM"
}
