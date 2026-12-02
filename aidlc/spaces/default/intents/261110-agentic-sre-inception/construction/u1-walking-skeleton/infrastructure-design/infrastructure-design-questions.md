# Infrastructure Design questions: u1-walking-skeleton

The NFR design in `construction/u1-walking-skeleton/nfr-design/` settles most of the infrastructure:
- the two layers;
- the functions, queues and table;
- the roles;
- the caps;
- the alert timing.

These three questions are about things only you can decide: what you own, how you sign in, and what you want to spend.

## Q1. [Operations] Where should Rancher's TLS certificate come from?

Rancher must answer only over TLS (REQ-021). A trusted certificate needs a DNS name you control. Rancher accepts connections only from your allow-listed address, so the certificate has to be issued without opening Rancher to the internet; with a DNS name in Route 53, Let's Encrypt can check it through DNS instead.

A. A domain or subdomain you already own, hosted in Route 53 (a hosted zone costs US$0.50 a month). Rancher gets a Let's Encrypt certificate through a DNS check, and nothing is opened to the internet. (Recommended if you have a domain)
B. Register a new domain in Route 53, about US$14 a year for a `.com`, then as in A.
C. No domain. Rancher keeps its own self-signed certificate. Your browser warns on every visit, and the Kubernetes read server must be told to trust Rancher's certificate. It still satisfies TLS-only, but it is not a trusted certificate.
X. Other (please specify)

[Answer]: B

## Q2. [Security] Which sign-in should Rancher use for single sign-on with MFA?

REQ-021 asks for single sign-on with MFA, and its test is that a login without MFA fails.

A. An Amazon Cognito user pool that requires MFA (an authenticator app), with only your user in it. MFA is enforced by our own Terraform, so the "no MFA, no login" test can be run. Free at this size. (Recommended)
B. Your GitHub account, through a GitHub OAuth app limited to you. Nothing new to run, but MFA is enforced by your GitHub settings, not by the lab, so the test only shows what your GitHub account requires.
X. Other (please specify)

[Answer]: A

## Q3. [Operations] Where should Grafana run?

One Grafana dashboard shows the demo's telemetry and the pipeline's metrics (REQ-024). The dashboard itself is kept in Git either way.

A. In the cluster, deployed by Fleet. No extra cost, but it disappears with every teardown and comes back with the rebuild. You open it through Rancher. (Recommended for the budget)
B. Amazon Managed Grafana, signing in with IAM Identity Center, which you already use. It stays up between sessions, at about US$9 a month for one active editor.
X. Other (please specify)

[Answer]: B

## Q4. [Operations] How should the lab keep Rancher's certificate across nightly rebuilds?

Follow-up to Q1. Let's Encrypt issues at most 5 certificates for the same name in 7 days, and the lab is rebuilt from zero every night (REQ-025, REQ-131). Issuing a new certificate on each rebuild would hit that limit by the sixth night.

A. Put a load balancer in front of Rancher, carrying a free AWS Certificate Manager certificate for `rancher.<your domain>`. The certificate sits in the permanent layer and renews itself; the load balancer is in the lab layer and costs about US$3 a month at lab hours. No certificate handling on the Rancher host. (Recommended)
B. Keep Let's Encrypt: the Rancher host saves its certificate to the permanent layer after the first issue and restores it on each rebuild, renewing only when it nears expiry. No load balancer, but a backup-and-restore step the lab must get right every night.
X. Other (please specify)

[Answer]: A

## Revision of 2026-12-02: redone for Azure (repository ADR-0013)

The design is redone for Azure. Q1 to Q4 were answered for AWS: Q1 (a domain you own) and Q3 (a managed Grafana) carry over; Q2 and Q4 are replaced by Q5 and Q6 below.

## Q5. [Operations] Rancher needs a DNS name for its TLS certificate. Your domain is registered and hosted in Route 53 on AWS. Where should Rancher's name live?

A. Keep the domain in Route 53 and delegate one subdomain (for example `lab.<your domain>`) to an Azure DNS zone in the permanent layer; certificates and records then stay inside Azure, and AWS keeps only the registration (recommended)
B. Host the whole domain's DNS in Azure DNS; the registration stays with Route 53
C. No domain: Rancher keeps a self-signed certificate
X. Other (please specify)

[Answer]: A

## Q6. [Security] Which sign-in should Rancher and Azure Managed Grafana use for single sign-on with MFA (REQ-021)?

A. Microsoft Entra ID, your Azure tenant, with MFA; Azure Managed Grafana uses it natively and Rancher supports it as an auth provider (recommended)
B. Keep IAM Identity Center on AWS through SAML or OIDC
C. Rancher local accounts only (breaks REQ-021)
X. Other (please specify)

[Answer]: A
