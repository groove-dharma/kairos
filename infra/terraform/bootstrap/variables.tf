variable "kubeconfig" {
  type    = string
  default = "~/.kube/config"
}

variable "context" {
  type    = string
  default = "kairos"
}

variable "argocd_chart_version" {
  type    = string
  default = "10.18.2"
}