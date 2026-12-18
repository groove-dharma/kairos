resource "kubernetes_manifest" "felix_nft_backend" {
  manifest = {
    apiVersion = "projectcalico.org/v3"
    kind       = "FelixConfiguration"
    metadata = {
      name = "default"
    }
    spec = {
      iptablesBackend = "NFT"
    }
  }
}