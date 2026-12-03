# The DNS child zone lab.<your domain> (infrastructure design Q5). Route 53
# delegates it with one NS record, in infra/aws/dns. The lab layer adds the
# `rancher` A record on each rebuild.

resource "azurerm_dns_zone" "lab" {
  name                = local.lab_zone_name
  resource_group_name = azurerm_resource_group.permanent.name
  tags                = local.tags
}

# The Rancher host answers Let's Encrypt's DNS-01 challenge in the TXT record
# set _acme-challenge.rancher (infrastructure-specification.md, "The certificate
# across nightly rebuilds"). Terraform does not manage that record set: the
# host's ACME client, lego, creates it for each challenge and deletes the whole
# record set afterwards, so a Terraform resource for it would show as missing
# after every issue.
#
# Read the zone, and read, write and remove TXT record sets in it. Nothing else:
# no A, CNAME or NS record, and no change to the zone itself. The definition
# lives at the resource group; the one assignment is on the zone (identity.tf).
#
# Why the zone and not the one record set (security review L1, left open): a
# holder of this role can pass DNS-01 for any name under lab.<your domain>, not
# only rancher. Narrowing the assignment to the record set was looked at and
# not done, because lego v5.8.2's azuredns provider (public.go,
# servicediscovery.go) needs two things a record-set assignment cannot be shown
# to give: it always finds the zone through an Azure Resource Graph query,
# which returns only zones the identity can read, and it deletes the record set
# after each challenge, so the scope of the assignment would stop existing
# between issues. Nothing else in the zone is at risk today: it holds the
# rancher A record only, and the role cannot touch A records.
resource "azurerm_role_definition" "dns_txt_writer" {
  name        = "dns-txt-writer"
  scope       = azurerm_resource_group.permanent.id
  description = "Read a DNS zone and manage only its TXT record sets, for the Rancher host's DNS-01 challenge."

  permissions {
    actions = [
      "Microsoft.Network/dnsZones/read",
      "Microsoft.Network/dnsZones/TXT/read",
      "Microsoft.Network/dnsZones/TXT/write",
      "Microsoft.Network/dnsZones/TXT/delete",
    ]
  }

  assignable_scopes = [azurerm_resource_group.permanent.id]
}
