terraform {
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }
}

# location - зона (staging, плата за control plane покрывается free tier GKE)
# или регион (production: control plane и узлы в трёх зонах)
resource "google_container_cluster" "this" {
  # checkov:skip=CKV_GCP_12:NetworkPolicy обеспечивает Dataplane V2, блок network_policy с ним несовместим
  # checkov:skip=CKV_GCP_69:дефолтного пула нет, GKE_METADATA задан в node_config каждого node pool
  # checkov:skip=CKV_GCP_65:Google Groups for RBAC требует Google Workspace, у меня личный аккаунт
  # checkov:skip=CKV_GCP_66:Binary Authorization без подписи образов даёт только политику allow-all; образы проверяет Trivy в CI
  # checkov:skip=CKV_GCP_61:intranode visibility заметно увеличивает объём flow logs, для учебного проекта не включаю
  project  = var.project_id
  name     = "${var.name}-gke"
  location = var.location

  network         = var.network_id
  subnetwork      = var.subnet_id
  networking_mode = "VPC_NATIVE"

  ip_allocation_policy {
    cluster_secondary_range_name  = var.pods_range_name
    services_secondary_range_name = var.services_range_name
  }

  # Dataplane V2 (Cilium): NetworkPolicy применяются без отдельного Calico
  datapath_provider = "ADVANCED_DATAPATH"

  # кластер без узлов GKE создаёт только с 1.37.1-gke.1153000, в REGULAR сейчас 1.36.4,
  # поэтому дефолтный пул создаётся и сразу удаляется, узлы - в node pool ниже
  remove_default_node_pool = true
  initial_node_count       = 1

  release_channel {
    channel = var.release_channel
  }

  # узлы без внешних IP
  private_cluster_config {
    enable_private_nodes = true
  }

  # kubectl и CI ходят через DNS-эндпоинт, доступ проверяется по IAM, а не по IP
  control_plane_endpoints_config {
    dns_endpoint_config {
      allow_external_traffic = true
    }
    ip_endpoints_config {
      enabled = true
    }
  }

  master_authorized_networks_config {
    gcp_public_cidrs_access_enabled = false

    dynamic "cidr_blocks" {
      for_each = var.master_authorized_cidrs
      content {
        cidr_block   = cidr_blocks.value
        display_name = "admin-${cidr_blocks.key}"
      }
    }
  }

  # CRD Gateway API ставит GKE, сам Gateway реализует Istio (deployment/kubernetes/platform)
  gateway_api_config {
    channel = "CHANNEL_STANDARD"
  }

  workload_identity_config {
    workload_pool = "${var.project_id}.svc.id.goog"
  }

  database_encryption {
    state    = "ENCRYPTED"
    key_name = google_kms_crypto_key.secrets.id
  }

  enable_shielded_nodes = true

  # вход в кластер только через IAM, клиентские сертификаты не выдаются
  master_auth {
    client_certificate_config {
      issue_client_certificate = false
    }
  }

  resource_labels = {
    component = "gke"
  }

  cluster_autoscaling {
    autoscaling_profile = "OPTIMIZE_UTILIZATION"
  }

  addons_config {
    http_load_balancing {
      disabled = false
    }
    horizontal_pod_autoscaling {
      disabled = false
    }
    gce_persistent_disk_csi_driver_config {
      enabled = true
    }
  }

  logging_config {
    enable_components = ["SYSTEM_COMPONENTS", "WORKLOADS"]
  }

  # свои метрики собираю Prometheus внутри кластера, managed-вариант выключен
  monitoring_config {
    enable_components = ["SYSTEM_COMPONENTS"]
    managed_prometheus {
      enabled = false
    }
  }

  maintenance_policy {
    daily_maintenance_window {
      start_time = "02:00"
    }
  }

  deletion_protection = var.deletion_protection

  depends_on = [google_kms_crypto_key_iam_member.gke_agent]
}

locals {
  node_metadata = {
    disable-legacy-endpoints = "true"
  }
}

resource "google_container_node_pool" "cpu" {
  project  = var.project_id
  name     = "cpu"
  location = var.location
  cluster  = google_container_cluster.this.name

  # в regional-кластере это число узлов на каждую зону
  initial_node_count = 1

  # границы общие на весь пул, поэтому одинаково работают для зоны и региона
  autoscaling {
    total_min_node_count = var.cpu_min_nodes
    total_max_node_count = var.cpu_max_nodes
    location_policy      = "BALANCED"
  }

  management {
    auto_repair  = true
    auto_upgrade = true
  }

  upgrade_settings {
    max_surge       = 1
    max_unavailable = 0
  }

  node_config {
    machine_type    = var.cpu_machine_type
    spot            = var.cpu_spot
    disk_type       = "pd-balanced"
    disk_size_gb    = var.disk_size_gb
    image_type      = "COS_CONTAINERD"
    service_account = google_service_account.nodes.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    tags            = [var.node_tag]
    metadata        = local.node_metadata

    labels = {
      pool = "cpu"
    }

    workload_metadata_config {
      mode = "GKE_METADATA"
    }

    shielded_instance_config {
      enable_secure_boot          = true
      enable_integrity_monitoring = true
    }
  }

  lifecycle {
    ignore_changes = [initial_node_count]
  }
}

# GPU-пул держу на 0 узлов, узел появляется только под под с запросом nvidia.com/gpu
resource "google_container_node_pool" "gpu" {
  count    = var.enable_gpu_pool ? 1 : 0
  project  = var.project_id
  name     = "gpu-t4"
  location = var.location
  cluster  = google_container_cluster.this.name

  # spot T4 часто заканчиваются в отдельной зоне (GCE out of resources), поэтому
  # пул в нескольких зонах, автоскейлер с политикой ANY берёт ту, где есть ёмкость
  node_locations     = var.gpu_zones
  initial_node_count = 0

  autoscaling {
    total_min_node_count = 0
    total_max_node_count = var.gpu_max_nodes
    location_policy      = "ANY"
  }

  management {
    auto_repair  = true
    auto_upgrade = true
  }

  node_config {
    machine_type    = var.gpu_machine_type
    spot            = true
    disk_type       = "pd-balanced"
    disk_size_gb    = var.disk_size_gb
    image_type      = "COS_CONTAINERD"
    service_account = google_service_account.nodes.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    tags            = [var.node_tag]
    metadata        = local.node_metadata

    guest_accelerator {
      type  = var.gpu_type
      count = 1
      gpu_driver_installation_config {
        # CUDA 13 (onnxruntime-gpu 1.32) требует драйвер 580+, беру последний
        gpu_driver_version = "LATEST"
      }
    }

    # taint nvidia.com/gpu GKE ставит на GPU-узлы сам, обычные поды туда не попадут
    labels = {
      pool = "gpu"
    }

    workload_metadata_config {
      mode = "GKE_METADATA"
    }

    shielded_instance_config {
      enable_secure_boot          = true
      enable_integrity_monitoring = true
    }
  }

  lifecycle {
    ignore_changes = [initial_node_count]
  }
}
