# Private values, never in Git and with no default (infrastructure-specification.md,
# "Values kept outside Git"). On your terminal tools/tf.sh reads them from the App
# Configuration store and passes them as TF_VAR_ variables. CI plans with the
# fixed placeholders written in .github/workflows/terraform.yml.

variable "allowlist_cidrs" {
  description = "The address ranges that may reach Rancher on 443 and the AKS API server (REQ-020.1, REQ-021.1). App Configuration key allowlist-cidrs."
  type        = list(string)
  sensitive   = true

  validation {
    condition     = length(var.allowlist_cidrs) > 0 && alltrue([for cidr in var.allowlist_cidrs : can(cidrhost(cidr, 0))])
    error_message = "Give at least one IPv4 range in CIDR form, such as 192.0.2.10/32."
  }

  validation {
    condition     = alltrue([for cidr in var.allowlist_cidrs : try(tonumber(split("/", cidr)[1]) >= 8, false)])
    error_message = "A range wider than /8 is not an allow-list."
  }
}

variable "operator_object_id" {
  description = "Your Entra object ID: Grafana Admin, and cluster admin on AKS through Azure RBAC. App Configuration key operator-object-id."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$", var.operator_object_id))
    error_message = "Give an object ID as a GUID."
  }
}

variable "state_storage_account_name" {
  description = "The Terraform state storage account, where this layer reads the permanent layer's outputs (SC-5). tools/tf.sh finds it in rg-sre-lab-state; CI takes it from the TFSTATE_STORAGE_ACCOUNT variable of its environment."
  type        = string
}

# Not private. Versions are pinned exactly (REQ-112.1); change one in its own PR.

variable "kubernetes_version" {
  description = "AKS Kubernetes minor version. 1.36 is the newest that Rancher 2.15.3 supports for imported clusters (SUSE support matrix). Before the first apply, confirm that AKS lists it in East US 2 without the LTS-only mark: `az aks get-versions --location eastus2 --output table` (REQ-020, BR8.1)."
  type        = string
  default     = "1.36"

  validation {
    condition     = can(regex("^1\\.[0-9]+(\\.[0-9]+)?$", var.kubernetes_version))
    error_message = "Give a Kubernetes version such as 1.36 or 1.36.2."
  }
}

variable "node_vm_size" {
  description = "AKS node size: 2 vCPUs, 8 GiB, x86-64. Standard_D2s_v4 because in East US 2 the subscription has no quota for the v5 families and may not use the AMD v4 and v5 sizes (ADR-0015). Standard_D2as_v6 is allowed too, but its disks are NVMe only."
  type        = string
  default     = "Standard_D2s_v4"
}

variable "node_count" {
  description = "Number of AKS nodes, fixed."
  type        = number
  default     = 2

  validation {
    condition     = var.node_count >= 1 && var.node_count <= 3
    error_message = "The lab runs 1 to 3 nodes."
  }
}

variable "rancher_vm_size" {
  description = "Size of the Rancher host: 2 vCPUs, 8 GiB, x86-64, with a SCSI disk controller (ADR-0015)."
  type        = string
  default     = "Standard_D2s_v4"
}

variable "rancher_shutdown_time" {
  description = "The time each day at which Azure stops and deallocates the Rancher host, as HHmm in rancher_shutdown_timezone (REQ-131). Start the host again with `az vm start --resource-group rg-sre-lab-env --name vm-sre-rancher`."
  type        = string
  default     = "0300"

  validation {
    condition     = can(regex("^([01][0-9]|2[0-3])[0-5][0-9]$", var.rancher_shutdown_time))
    error_message = "Give a time as four digits from 0000 to 2359, such as 0300."
  }
}

variable "rancher_shutdown_timezone" {
  description = "The time zone of rancher_shutdown_time, as a Windows time zone name, which is what Azure's schedules take: for example `UTC` or `E. South America Standard Time`."
  type        = string
  default     = "UTC"
}

variable "rancher_image_version" {
  description = "Exact version of Canonical's Ubuntu 24.04 LTS image (offer ubuntu-24_04-lts, SKU server) for the Rancher host. You pin it for each plan: tools/tf.sh refuses to plan or apply this layer unless TF_VAR_rancher_image_version is set in your terminal to an exact version, and it is never read from App Configuration. List the versions with `az vm image list --publisher Canonical --offer ubuntu-24_04-lts --sku server --all --location eastus2 --query \"[].version\" --output tsv | sort | tail -n 1` and take that line. The default `latest` exists only so that the terraform workflow's placeholder plan, which never applies, has a value; Azure retires old image versions, so no exact version can be a lasting default."
  type        = string
  default     = "latest"

  validation {
    condition     = var.rancher_image_version == "latest" || can(regex("^[0-9]+\\.[0-9]+\\.[0-9]+$", var.rancher_image_version))
    error_message = "Give an exact image version, such as 24.04.202611190."
  }
}

variable "rancher_pod_cidr" {
  description = "The pod network of the K3s cluster on the Rancher host: K3s's default. It is the one value both K3s (cluster-cidr) and the host's rule that keeps pods away from the instance metadata service are configured with. It must not overlap the virtual network."
  type        = string
  default     = "10.42.0.0/16"

  validation {
    condition     = can(cidrhost(var.rancher_pod_cidr, 0)) && !startswith(var.rancher_pod_cidr, "10.40.")
    error_message = "Give an IPv4 CIDR outside the virtual network 10.40.0.0/16."
  }
}

variable "k3s_version" {
  description = "K3s on the Rancher host: the newest stable v1.36 release (2026-11-03; v1.36.7 was still a pre-release on 2026-12-02). Rancher 2.15.3 supports K3s v1.34 to v1.36 for its own cluster, and its chart requires Kubernetes below 1.37."
  type        = string
  default     = "v1.36.6+k3s1"
}

variable "k3s_sha256" {
  description = "SHA-256 of the k3s amd64 binary of k3s_version, as published in that release's sha256sum-amd64.txt (read again on 2026-12-02)."
  type        = string
  default     = "66ceb8e67edfa547195135d74783bfadc2ecc04a91059e90ae5f70a3dbc98c15"

  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.k3s_sha256))
    error_message = "Give a SHA-256 as 64 lowercase hex digits."
  }
}

variable "k3s_airgap_images_sha256" {
  description = "SHA-256 of k3s-airgap-images-amd64.tar.zst of k3s_version: the images K3s itself runs (CoreDNS, Traefik, the Helm controller's job image and the rest), loaded from this file instead of pulled by tag. As published in that release's sha256sum-amd64.txt (read on 2026-12-02)."
  type        = string
  default     = "b3029b1a682b8597587e89f5b1c48493e579a6ea1d0ec6a9aac718a8c356e5be"

  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.k3s_airgap_images_sha256))
    error_message = "Give a SHA-256 as 64 lowercase hex digits."
  }
}

variable "rancher_image_digest" {
  description = "Digest of the image docker.io/rancher/rancher:v<rancher_chart_version>: the multi-architecture index, which is what containerd resolves the tag to. Read from Docker Hub's registry API (the Docker-Content-Digest header of the manifest for the tag v2.15.3, 2026-12-02). Change it together with rancher_chart_version."
  type        = string
  default     = "sha256:3f3a50c6e49c1cf5b4673bef236e0f260f36055de4d073438e38c441dc97aa9b"

  validation {
    condition     = can(regex("^sha256:[0-9a-f]{64}$", var.rancher_image_digest))
    error_message = "Give a digest as sha256: and 64 lowercase hex digits."
  }
}

variable "k3s_install_script_sha256" {
  description = "SHA-256 of install.sh at the k3s_version tag of k3s-io/k3s. The project publishes no checksum for the script, so this one was computed from the tagged file (2026-11-11, and again on 2026-12-02)."
  type        = string
  default     = "46177d4c99440b4c0311b67233823a8e8a2fc09693f6c89af1a7161e152fbfad"

  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.k3s_install_script_sha256))
    error_message = "Give a SHA-256 as 64 lowercase hex digits."
  }
}

variable "rancher_chart_version" {
  description = "Rancher Helm chart: 2.15.3 (2026-10-29), the newest 2.15 release in the stable chart repository on 2026-12-02. 2.16.0 appeared there on 2026-11-30; it is left for its own PR. The K3s Helm controller installs the chart, so no Helm client is pinned."
  type        = string
  default     = "2.15.3"
}

variable "rancher_chart_sha256" {
  description = "SHA-256 of rancher-<version>.tgz: the digest the stable chart repository's index.yaml publishes for it."
  type        = string
  default     = "343888c66421a9f5666b562cdfeca751d63da994edbe7b1b36752f8ffcf5ecd4"

  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.rancher_chart_sha256))
    error_message = "Give a SHA-256 as 64 lowercase hex digits."
  }
}

variable "lego_version" {
  description = "lego, the ACME client that gets Rancher's certificate through a DNS-01 challenge in Azure DNS: v5.8.2 (2026-11-30), the newest release on 2026-12-02."
  type        = string
  default     = "v5.8.2"
}

variable "lego_sha256" {
  description = "SHA-256 of lego_<version>_linux_amd64.tar.gz, as published in that release's checksums file."
  type        = string
  default     = "01ed18fc73c85dba576ebeba4d29e685be975dbacb305831dd353c9f8b6f6907"

  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.lego_sha256))
    error_message = "Give a SHA-256 as 64 lowercase hex digits."
  }
}

variable "acme_server" {
  description = "The ACME server lego asks, by its lego short name. `letsencrypt-staging` issues untrusted test certificates with far higher limits; use it only to rehearse the certificate flow, because Rancher's cluster agents refuse an untrusted certificate."
  type        = string
  default     = "letsencrypt"

  validation {
    condition     = contains(["letsencrypt", "letsencrypt-staging"], var.acme_server)
    error_message = "Use letsencrypt or letsencrypt-staging."
  }
}

variable "grafana_major_version" {
  description = "Grafana major version of the Azure Managed Grafana workspace."
  type        = string
  default     = "12"
}
