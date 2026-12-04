# ADR-0007: The Kubernetes read server runs in K3s on the Rancher host, behind its own internal load balancer

- Status: Superseded by ADR-0013 and ADR-0014. AgentCore Gateway, ECR and the AWS load balancers are gone. Where the read server runs on Azure is decided in PR 5 of the Azure rebuild.
- Date: 2026-11-14
- Requirements: REQ-050 (REQ-050.1), REQ-102, REQ-103 (REQ-103.1), REQ-110 (REQ-110.1), REQ-111 (REQ-111.1)

## Context

ADR-0002 settled what the agent reads Kubernetes with: `rancher-ai-mcp` v1.2.0-alpha.5 with `--read-only`, behind AgentCore Gateway, signed in with IAM, reached privately through a managed VPC Lattice endpoint and an internal load balancer, with the `sre-agent` token sent in the header `R_token`. It left four things to u1's last pull request, `feat/REQ-034-session-rancher-read`:

- **Where the server runs in the lab** (LC19): on the Rancher host or in EKS. Outside a cluster, its HTTP mode needs `--insecure`, which serves plain HTTP and skips the check of Rancher's certificate. In a cluster it reads Rancher's address and CA from Rancher itself and serves TLS.
- **The header.** Both lab load balancers drop invalid header fields, and `R_token` has an underscore, so either one would strip the token.
- **The token's form.** The credential provider can read the token straight from `sre-lab/rancher-agent-token` (`EXTERNAL`), but only as a key of a JSON value, and `configure_rancher.py` wrote plain text.
- **The catalogue.** A target that synchronizes lists all 29 read tools of the server. Contract C9 and SD-3 allow one tool, `k8s_read`.

The infrastructure specification, written before the spike, offered two placements: a second AgentCore Runtime in VPC mode, or EKS behind a public endpoint with OAuth. ADR-0002's private path replaced the public one.

## Decision

1. **The server runs in K3s on the Rancher host**, Rancher's own cluster, as the Deployment `rancher-mcp-server` in `cattle-ai-agent-system` (`infra/aws/lab/templates/rancher-mcp.yaml.tftpl`):
   - TLS mode, without `--insecure`. It reads Rancher's in-cluster address and CA from the settings `internal-server-url` and `internal-cacerts`, and serves a certificate it issues itself;
   - `--read-only`: its 29 read tools and none of its write tools;
   - the access of the upstream `rancher-ai-agent` chart and no more: `get` on those two settings, and its own two certificate secrets;
   - the image's non-root user, a read-only root filesystem, no capabilities.
2. **The host's first boot installs it**, as it installs Rancher: the user data writes the manifest into K3s's manifests folder, only when the image is in ECR. The image is built from the pinned commit, pushed once to the permanent ECR repository `sre-lab/rancher-ai-mcp`, with immutable tags and scanning, and pulled by digest. K3s's kubelet pulls it with Kubernetes' ECR credential provider (v1.31.7, SHA-256 pinned) and the host role, which may pull from that repository only.
3. **Its own internal load balancer**, `sre-lab-rancher-mcp`, which keeps invalid header fields, with TLS 1.2 or 1.3 and a public ACM certificate for `rancher-mcp.<domain>` from the permanent layer. It forwards HTTPS to the server's node port, 30992. The security groups allow the Gateway's endpoint to reach the load balancer on 443, and the load balancer to reach the host on 30992, and nothing else. The two Rancher load balancers keep dropping invalid headers.
4. **The Gateway target `k8s-read`**, in the lab layer: an MCP server target at `https://rancher-mcp.<domain>/mcp`, through a managed VPC endpoint in the lab's two subnets, routed to that load balancer. Its tool schema is static, with one tool, `listKubernetesResources`, so the Gateway lists and calls no other and never synchronizes. The agent sees it as `k8s-read___listKubernetesResources`.
5. **The credential provider reads the token where `configure_rancher.py` writes it**: `EXTERNAL`, from `sre-lab/rancher-agent-token`, JSON key `token`. The script now writes `{"token": ...}`. The Gateway's role may read that one secret.
6. **The lab cluster's Rancher ID**, which changes on every rebuild, is in the SSM parameter `/sre-lab/rancher-cluster-id`: the lab creates it, `configure_rancher.py` fills it, and the agent runtime reads it at each session.

## Options considered

- **In EKS, deployed by Fleet.** The server's TLS mode reads Rancher's settings through its in-cluster API, and EKS has no Rancher settings, so it would run with `--insecure`, or with Rancher's address and CA supplied by hand. It also needs an internal load balancer in EKS, which needs the AWS Load Balancer Controller the lab does not run, and ECR pulls from the nodes. More parts, and a weaker check of Rancher's certificate.
- **A second AgentCore Runtime in VPC mode** (the infrastructure specification's first placement). The server would run outside any cluster, so again `--insecure` or a CA by hand. It needs VPC endpoints, about US$11 a month without a NAT gateway, and OAuth between the Gateway and the runtime. Not tested.
- **A process on the host with `--insecure`**, as in the spike. Proven, but ADR-0002 says the lab must not keep what the spike loosened: no check of Rancher's certificate, and plain HTTP behind the load balancer.
- **The existing internal Rancher load balancer.** Dropping invalid headers is a setting of the whole load balancer, not of a listener, so keeping `R_token` there would weaken Rancher's own entry point. The extra load balancer costs about US$0.0225 an hour, only while the lab runs.
- **The server's OAuth mode**, whose bearer token survives the header check. Not tested in the spike, and it needs Rancher set up as the authorization server.
- **A synchronized catalogue.** It would list all 29 read tools, and any tool a new server release adds. C9 asks for one, and a catalogue change is safety-relevant, so it changes in Terraform, in a reviewed pull request.

## Consequences

- The server sits beside Rancher, checks Rancher's certificate, and nothing of it is open to the internet. No cluster add-on and no new VPC endpoint.
- It shares the Rancher host's t3.large, and the host's user data grows.
- **Order matters.** The image must be in ECR before you apply the lab. Pushing it later changes the user data, and that replaces the Rancher host. The lab plan warns when the image is missing (`read_server_image_is_in_ecr`).
- A third load balancer while the lab runs.
- The ECR credential provider comes from artifacts.k8s.io at v1.31.7: the newer releases checked are not published there. The kubelet's credential provider API has been stable since Kubernetes 1.26.
- Adding a read tool for u5 means changing the target's static schema in Terraform.
- **Not yet proven, until the first apply:**
  - the shape of the static schema, `{"tools": [...]}` as in an MCP `tools/list` result: AWS documents only that it must follow the MCP specification;
  - that the Gateway's role reads an `EXTERNAL` secret as it read the provider's own in the spike;
  - that Rancher 2.15.3 with external TLS fills `internal-server-url` and `internal-cacerts`;
  - that K3s v1.36 passes the credential provider's default paths to its kubelet;
  - the shape of the server's answer to a pod listing, which `agents/investigator/k8s_read.py` reads as `{"llm": ...}`: ADR-0002 recorded only that HTTP mode returns `uiContext` beside `llm`. Any other shape ends every read `read_failed` (`invalid_response`), so the first live run records a real answer as a test fixture;
  - that AgentCore does not create the runtime's log group before Terraform does. If it does, the apply of `permanent` stops, and runbook step 14 imports the group.

  `tools/skeleton/verify.py` proves the path end to end with a real call, as ADR-0002 requires, and the runbook's "When something fails" lists what to look at for each.

### Security and compliance

- **Exposure:** the server answers only on the host's node port, to its load balancer, and the load balancer only to the Gateway's endpoint. The Gateway accepts only signed calls.
- **The token:** it stays in Secrets Manager. The Gateway reads it at call time and sends it on the private hop; the server holds none of its own. The coding agent's and CI's roles are refused it (REQ-013.1).
- **Least privilege, in four layers:** the Gateway's catalogue holds one listing tool; the server registers no write tool; Rancher's RBAC refuses Secrets and every write verb; and the server's own service account can read two Rancher settings and its two certificate secrets.

## AI involvement

Claude, in u1's Code Generation for PR 4 (plan Step 36):
- proposed this placement, the third load balancer, the static one-tool catalogue and the JSON form of the token;
- wrote the Terraform, the manifest, the user data changes and their tests, and the changes to `configure_rancher.py`;
- checked the upstream chart's RBAC, the server's TLS code and the provider's schema at the pinned versions.

You accepted it as written on 2026-11-14, after the architecture review of u1's code asked for the placement to be decided before PR 4 opens.
