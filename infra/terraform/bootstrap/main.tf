provider "kubernetes" {
  config_path    = var.kubeconfig
  config_context = var.context
}

provider "helm" {
  kubernetes = {
    config_path    = var.kubeconfig
    config_context = var.context
  }
}

resource "kubernetes_namespace_v1" "argocd" {
  metadata { name = "argocd" }
}

resource "kubernetes_namespace_v1" "apps" {
  metadata { name = "apps" }
}

# git over the 9p mount reports "dubious ownership"; the system-level
# gitconfig whitelists it for the repo-server
resource "kubernetes_config_map_v1" "argocd_gitconfig" {
  metadata {
    name      = "argocd-gitconfig"
    namespace = kubernetes_namespace_v1.argocd.metadata[0].name
  }

  data = {
    gitconfig = "[safe]\n\tdirectory = *\n"
  }
}

resource "helm_release" "argocd" {
  name       = "argocd"
  repository = "https://argoproj.github.io/argo-helm"
  chart      = "argo-cd"
  namespace  = kubernetes_namespace_v1.argocd.metadata[0].name
  version    = var.argocd_chart_version

  depends_on = [
    kubernetes_namespace_v1.argocd,
    kubernetes_namespace_v1.apps,
    kubernetes_config_map_v1.argocd_gitconfig,
  ]

  values = [yamlencode({
    repoServer = {
      volumes = [
        {
          name     = "kairos-repo"
          hostPath = { path = "/mnt/kairos", type = "Directory" }
        },
        {
          name = "gitconfig"
          configMap = {
            name  = kubernetes_config_map_v1.argocd_gitconfig.metadata[0].name
            items = [{ key = "gitconfig", path = "gitconfig" }]
          }
        }
      ]
      volumeMounts = [
        { name = "kairos-repo", mountPath = "/mnt/kairos", readOnly = true },
        { name = "gitconfig", mountPath = "/etc/gitconfig", subPath = "gitconfig", readOnly = true }
      ]
    }
  })]
}