provider "minikube" {
  kubernetes_version = var.kubernetes_version
}

resource "minikube_cluster" "kairos" {
  cluster_name = var.cluster_name
  driver       = "docker"
  cpus         = var.cpus
  memory       = var.memory
  disk_size    = var.disk_size

  cni = "calico"

  addons = [
    "default-storageclass",
    "storage-provisioner",
    "ingress",
  ]

  # the branch mount: Argo CD's repo-server reads it inside the node
  # (9p mount: WSL path -> node path)
  mount_string = "${var.repo_host_path}:/mnt/kairos"

  wait         = ["apiserver", "system_pods"]
  wait_timeout = 15
}