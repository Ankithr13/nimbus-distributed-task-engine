# Nimbus repository instructions

## Scope and workflow

- Build against the active phase in [the roadmap](docs/roadmap.md). Finish and verify its acceptance criteria before moving on. Phase 0 is documentation only.
- Use `main` as the integration branch and a short-lived `codex/` feature branch for each phase. Stage only relevant files and use small, meaningful local commits. Push and publish only with explicit user approval. GitHub CLI and remote authentication are unnecessary for local work.
- Develop and test locally first. AWS deployment and creation of any billable resource require explicit user approval. Keep the AWS target below $5 and the maximum planned spend at $10. Exclude EC2 instances, NAT gateways, and paid load balancers.
- Keep Python 3.12 code and tests independent of cloud credentials. Before adding runtime files, ignore local environments, secrets, Terraform state and saved plans, caches, and generated output. Commit dependency locks and intentional benchmark evidence only after checking for secrets and sensitive inputs.
- Use the [architecture](docs/architecture.md) as the contract. Update it and the associated acceptance criteria in the same change when behavior changes.

## Correctness and verification

- Treat SQS Standard deliveries as at least once and unordered. Keep execution attempts bounded, use conditional state transitions and per-claim fencing, and keep stored results immutable at a deterministic key.
- Keep AWS calls at service boundaries. Reuse the same application services in local and Lambda adapters. Inject clocks and failures at test boundaries so crash-window and lease tests can be reproduced without cloud access.
- Treat DynamoDB as the authority for job visibility and lifecycle. Keep persistent dispatch intent and verify recovered S3 artifacts before publishing success.
- Keep application inputs, credentials, and underlying service errors out of logs and public responses. Derive ownership from the authenticated principal and test cross-owner access.
- Run the phase checks locally. Measure core backend coverage with Pytest. Report test and benchmark results only from actual runs, identify the environment, and retain failed jobs in reported totals.
