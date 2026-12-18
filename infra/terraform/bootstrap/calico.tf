resource "kubernetes_manifest" "felix_nft_backend" {
  manifest = {
    apiVersion = "crd.projectcalico.org/v1"
    kind       = "FelixConfiguration"
    metadata = {
      name = "default"
    }
    spec = {
      iptablesBackend = "NFT"
    }
  }
}