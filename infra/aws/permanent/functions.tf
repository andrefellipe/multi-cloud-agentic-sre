# What the pipeline's functions share: their package and their trust policy.
#
# The intake (intake.tf), the notifier (notifier.tf) and the session starter
# (starter.tf) run from one package, and the agent runtime (session.tf) from a
# second one. `make package` builds both with tools/build/package.py before you
# apply. Their names carry the hash of the sources they are built from:
# agents/**/*.py, pyproject.toml, uv.lock and tools/build/package.py. This file
# computes the same hash, so:
# - CI plans with no package: the provider reads `filename` only when it creates
#   or updates a function, and `source_code_hash` is a value of this
#   configuration, which the provider keeps in state as given (AWS provider 6.x).
#   The runtime's package is read, the same way, only when it is uploaded;
# - a plan after a real apply shows no change until those sources change;
# - after they change, the apply fails until you build the matching packages,
#   instead of uploading older ones.
# Python 3.13 on arm64, outside any VPC: the functions call only AWS endpoints
# and Slack (PD-3). Each function reserves its own cap (SC-1), out of the
# account's Lambda limit of 1,000; Lambda keeps 100 of it unreserved. The limit
# was 10 until 2026-11-13, too low to reserve any.

locals {
  repo_root = "${path.module}/../../.."

  package_source_files = sort(concat(
    tolist(fileset(local.repo_root, "agents/**/*.py")),
    ["pyproject.toml", "tools/build/package.py", "uv.lock"],
  ))
  package_source_hash = sha256(join("\n", [
    for name in local.package_source_files : "${name} ${filesha256("${local.repo_root}/${name}")}"
  ]))
  functions_package = "${local.repo_root}/build/lambda/functions-${local.package_source_hash}.zip"
  runtime_package   = "${local.repo_root}/build/lambda/runtime-${local.package_source_hash}.zip"

  dead_letter_alarm_name = "sre-lab-dead-letters-waiting"
  slack_webhook_secret   = "sre-lab/slack-webhook-url"
}

data "aws_iam_policy_document" "lambda_trust" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}
