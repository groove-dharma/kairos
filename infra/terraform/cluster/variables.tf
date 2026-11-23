variable "cluster_name" {
  description = "minikube profile; also the kubectl context name"
  type        = string
  default     = "kairos"
}

variable "kubernetes_version" {
  type    = string
  default = "v1.35.1"
}

variable "cpus" {
  type    = string
  default = "4"
}

variable "memory" {
  type    = string
  default = "8g"
}

variable "disk_size" {
  type    = string
  default = "40g"
}

variable "repo_host_path" {
  description = "Absolute host path of the repository to mount into the node. Machine-specific: set it in terraform.tfvars (gitignored), never in a committed default."
  type        = string
}