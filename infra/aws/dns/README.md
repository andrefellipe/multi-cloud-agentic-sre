# infra/aws/dns

One Route 53 NS record that delegates `lab.<your domain>` to the Azure DNS zone of `infra/azure/permanent` (REQ-021, infrastructure design Q5). It is the only AWS resource of the Azure build.

You apply it once, with your AWS admin profile, after `infra/azure/permanent` has been applied. The coding agent never applies it.

## What it needs

Three values, none of them in Git:

| Variable | Where it comes from |
|---|---|
| `TF_VAR_route53_zone_id` | the hosted zone of your domain in Route 53 |
| `TF_VAR_domain_name` | your domain, the same value as the App Configuration key `domain-name` |
| `TF_VAR_azure_name_servers` | the output `dns_zone_name_servers` of `infra/azure/permanent` |

## Plan and apply

Set the three values in your admin terminal. Replace each placeholder in angle brackets.

```
export TF_VAR_domain_name='<your domain>'
```

```
export TF_VAR_route53_zone_id="$(aws route53 list-hosted-zones-by-name --dns-name "$TF_VAR_domain_name" --max-items 1 --query 'HostedZones[0].Id' --output text | sed 's|/hostedzone/||')"
```

```
export TF_VAR_azure_name_servers="$(tools/tf.sh permanent output -json dns_zone_name_servers)"
```

Initialise, plan and apply.

```
terraform -chdir=infra/aws/dns init -lockfile=readonly
```

```
terraform -chdir=infra/aws/dns plan -out=dns.tfplan
```

The plan must end with `Plan: 1 to add, 0 to change, 0 to destroy.`

```
terraform -chdir=infra/aws/dns apply dns.tfplan
```

It must end with `Apply complete! Resources: 1 added, 0 changed, 0 destroyed.`

## Check that the delegation works

```
dig +short NS "lab.$TF_VAR_domain_name"
```

It must print the four `azure-dns` name servers. A new delegation can take a few minutes to appear.

## State

The state is a local file, `infra/aws/dns/terraform.tfstate`, which Git ignores. It holds the zone ID and your domain, so do not copy it anywhere public. If it is lost, bring the record back under Terraform with:

```
terraform -chdir=infra/aws/dns import aws_route53_record.lab_delegation "${TF_VAR_route53_zone_id}_lab.${TF_VAR_domain_name}_NS"
```

## Rollback

Removing the record ends the delegation: `rancher.lab.<your domain>` stops resolving and the Rancher certificate can no longer be renewed. Remove it only when the Azure lab is retired, with a plan made by `terraform -chdir=infra/aws/dns plan -destroy -out=dns-destroy.tfplan` that you read first.
