# Cluster credentials, all in one place.
#
# MinIO passwords are generated in memory by ephemeral resources and
# written through write-only arguments: no secret value is ever stored
# in the plan or state files. The values live only inside the k8s
# Secrets.
#
# Rotation: increment the data_wo_revision counter of the secret to
# rewrite. The revision is also the workaround for provider issue
# #2833: data_wo without a revision >= 1 is silently dropped.

# The data namespace hosts the vault services (elasticsearch, minio).
# Declaring it here guarantees the secrets below find their namespace
# at bootstrap time; the CreateNamespace sync option on the ArgoCD
# apps becomes a harmless redundancy.
resource "kubernetes_namespace_v1" "data" {
  metadata {
    name = "data"
  }
}

# One generated password per credential, alphanumeric only: these
# values end up in env vars and console logins.
ephemeral "random_password" "minio_root" {
  length  = 32
  special = false
}

ephemeral "random_password" "delta_daemon" {
  length  = 32
  special = false
}

ephemeral "random_password" "pipeline" {
  length  = 32
  special = false
}

# MinIO root credentials. rootUser is a username, not a secret: same
# pattern as the non-secret access keys in the deployment manifests.
resource "kubernetes_secret_v1" "minio_root" {
  metadata {
    name      = "minio-root"
    namespace = kubernetes_namespace_v1.data.metadata[0].name
  }

  data_wo = {
    rootUser     = "minio-root"
    rootPassword = ephemeral.random_password.minio_root.result
  }
  data_wo_revision = 1
}

# delta-daemon: the same secretKey in two namespaces. The MinIO chart
# post-install jobs read the data copy to create the user; the daemon
# pod reads the apps copy. One ephemeral password feeds both, so the
# copies can never drift apart.
resource "kubernetes_secret_v1" "minio_delta_daemon_data" {
  metadata {
    name      = "minio-delta-daemon"
    namespace = kubernetes_namespace_v1.data.metadata[0].name
  }

  data_wo = {
    secretKey = ephemeral.random_password.delta_daemon.result
  }
  data_wo_revision = 1
}

resource "kubernetes_secret_v1" "minio_delta_daemon_apps" {
  metadata {
    name      = "minio-delta-daemon"
    namespace = kubernetes_namespace_v1.apps.metadata[0].name
  }

  data_wo = {
    secretKey = ephemeral.random_password.delta_daemon.result
  }
  data_wo_revision = 1
}

# pipeline (the api uploads, the worker fetches): same shape as
# delta-daemon.
resource "kubernetes_secret_v1" "minio_pipeline_data" {
  metadata {
    name      = "minio-pipeline"
    namespace = kubernetes_namespace_v1.data.metadata[0].name
  }

  data_wo = {
    S3_SECRET_KEY = ephemeral.random_password.pipeline.result
  }
  data_wo_revision = 1
}

resource "kubernetes_secret_v1" "minio_pipeline_apps" {
  metadata {
    name      = "minio-pipeline"
    namespace = kubernetes_namespace_v1.apps.metadata[0].name
  }

  data_wo = {
    S3_SECRET_KEY = ephemeral.random_password.pipeline.result
  }
  data_wo_revision = 1
}

# The Tinfoil API key: the single credential this system cannot
# generate. It arrives via the auto-loaded terraform.tfvars file
# (gitignored) or, when the file is absent, the interactive prompt.
resource "kubernetes_secret_v1" "tinfoil_api_key" {
  metadata {
    name      = "tinfoil-api-key"
    namespace = kubernetes_namespace_v1.apps.metadata[0].name
  }

  data_wo = {
    apiKey = var.tinfoil_api_key
  }
  data_wo_revision = 1
}