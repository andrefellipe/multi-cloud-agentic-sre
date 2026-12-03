# Terraform and provider pins for the DNS delegation (REQ-112.1).
#
# The AWS provider is pinned to the same exact version as every other root under
# infra/aws, and .terraform.lock.hcl is committed with the linux_amd64 (CI) and
# darwin_arm64 (your Mac) hashes.
#
# State is local and not committed (.gitignore ignores *.tfstate). This root
# holds one record that is created once, and the AWS build's state bucket
# belongs to infra/aws/bootstrap, which plan Step 37 retires. Keep
# terraform.tfstate on the machine you apply from; if it is lost, import the
# record again with the command in README.md.

terraform {
  required_version = "~> 1.17.1"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.73.0"
    }
  }
}
