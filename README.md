---
title: SZL Frontier Console
emoji: 🪢
colorFrom: green
colorTo: blue
sdk: docker
app_port: 7860
pinned: false
license: apache-2.0
szl:
  source_repo: szl-holdings/frontier-console
  proof_url: https://github.com/szl-holdings/frontier-console
---

# SZL Frontier Console

Receipts-native observability console for the SZL Holdings governed-AI estate. One page: fleet, khipu receipts mesh, models, proofs, governance, standards.

Doctrine v11: deny by default, fail closed, honest UNKNOWN over fabricated green. Every /api/* response carries an X-SZL-Receipt header (sha256 of the raw body). If a live probe fails, the console shows a labeled SNAPSHOT or UNKNOWN, never a fabricated green.

## Scope and data boundary

Whether the repository is non-clinical is UNKNOWN. Personal and confidential data are out of scope. All public endpoints run on public data only.

## Stack

- Back end: FastAPI + uvicorn (app.py). Live probes: HF hub anonymous read, GitHub org API, Salad fleet when SALAD_API_KEY is set. Baked hash-pinned estate receipts.
- Front end: single-file static/index.html, no build step, dark mission-control theme, 30s auto-refresh.
- Deploy: Dockerfile (port 7860) for HF Spaces; any container host for szlholdings.com.

## Endpoints

| Route | Payload |
|---|---|
| /api/health | uptime, version, self sha256 of app.py |
| /api/estate | org stats (live), doctrine, links |
| /api/hf | live HF org inventory: models / datasets / spaces + runtime stages |
| /api/fleet | Reported groups, desired replicas, running counts, coverage and observation time |
| /api/mesh | khipu receipts: scholar-v1 completion, outreach sends, proof results, mesh events, and public review snapshots |
| /api/governance | doctrine, trust ceiling, open/held gates, standards positions |

## Reading fleet evidence

The response timestamp belongs to the HTTP envelope. The provider observation
time in `data.ts` stays fixed across the five-minute cache window. A single
[Salad group listing](https://docs.salad.com/reference/saladcloud-api/container-groups/list-container-groups)
supplies the targets and `current_state.instance_status_counts.running_count`.
In v1.4, `active` means groups with positive targets and `active[].instances`
means running instances only. Clients must check `coverage.metric` for
`running_count` before interpreting that field. Zero-target groups may still
be draining. The counts describe only the returned listing.

`coverage.observed` counts valid running measurements, including zero.
`coverage.requested` counts groups with positive targets. Complete coverage
can still show a deficit or surplus. A missing count is `UNKNOWN`. A missing
or invalid group list withholds live totals. No provider key yields a dated
snapshot. The UI keeps sample rows separate from current observations.

Release admission requires a fresh observation with at least one positive
target, consistent totals and matching counts in every requested group.
This checks demand against reported supply. Application readiness, model
quality and publication authorization remain separate.

## Reviewing public source claims

The Models view reads `data.public_review` from the existing `/api/mesh`
envelope. Each dated snapshot compares two independent judgments on the same
three excerpts. Follow the line links to see exactly what each model read.
An unproven claim may have evidence elsewhere. Agreement does not authorize
deployment, imply service availability or verify an entire codebase.

For a deliberate refresh on the private review host, verify the pinned public
file revisions and cached Ollama Cloud catalog entries first. The explicit
command below sends only the three public claims, selected excerpts and a fixed
instruction to Kimi and Nemotron through Ollama. Cloud usage may incur costs.
The public web server never initiates these requests.

```sh
python3 tools/review_public_sources.py --review-public-excerpts > candidate.json
sha256sum candidate.json
python3 tools/review_contract.py candidate.json
```

A nonzero exit means the candidate is incomplete. Keep it out of the served
snapshot. Review successful output and its source links before replacing
`static/public-review.json`, `REVIEW_SHA256` in app.py (file digest), and
`REVIEW_PIN` in static/index.html (the second command's digest of the displayed
fields) together. Check that the reviewed sources match the review tool's pins.
The browser verifies the displayed fields after checking the API response.
Missing or mismatched reviews are withheld. The installed image and live
admission checks compare the served review with the checkout independently.
The /readyz reviewStatus field reports snapshot availability separately from
the production decision.
The catalog digests identify Ollama manifests, not the cloud provider's model
weights. The input digest covers the normalized request messages. The response
timestamp is separate from the review timestamp. A mismatched snapshot renders
as unavailable. A deployment needs its own publication and readback checks.

## Run locally

```bash
python -m pip install --require-hashes --only-binary=:all: -r requirements.lock
uvicorn app:app --port 7860
```

For pinned source tests, a no-network Docker smoke test and exact publication
hashes, see the [runtime smoke and publication hold](docs/operations/RUNTIME_SMOKE_AND_PUBLICATION_HOLD.md).
Matching `X-SZL-Receipt` authenticates no signer: it checks raw-body bytes only.

## Browser verification

On an isolated Linux test host with the locked console dependencies and
Playwright Chromium installed, run `python3 -m tools.browser_contract` from
the checkout root. It uses a temporary browser context and the FastAPI app in
the same process. The browser receives real application responses with
external inventory providers replaced by fixtures. It checks both layouts,
source links, vote labels, mismatches, outages, recovery, and snapshot labels.
The live deployment check remains a separate read-only command,
`python3 tools/live_admission.py`.

To rehearse a reviewed change to both the backend and the page, run
`python3 tools/rehearse_frontend_rollback.py --with-app <previous-sha> <candidate-sha>`
from an isolated checkout with locked dependencies. Supply two trusted full
commit IDs. This runs each checkout's app code on loopback. It checks the
baseline, candidate and restored versions, rejecting the opposite backend and
HTML hashes at each step. The review, other static files, image definition
and dependencies must be identical. Omit `--with-app` for a page-only change.
A rehearsal does not approve a rollout.

## Deploy to szlholdings.com

The container runs anywhere Docker runs. Recommended path: owner-gated Cloudflare onboarding (billing and DNS are owner-only per doctrine), point szlholdings.com at the console host, HTTPS via Cloudflare or Caddy. No secrets are required for public operation; SALAD_API_KEY (optional) unlocks live fleet telemetry.

## Intended use

- Receipts-native observability of the SZL Holdings governed-AI estate: fleet lanes, khipu receipts mesh, HF org inventory, models, proofs, governance posture, standards positions.
- A public demonstration surface for the fail-closed doctrine: every /api/* response carries a verifiable X-SZL-Receipt header (sha256 of the raw body).
- Read-only public operation; all public endpoints run on public data only.

## Out-of-scope use

- Not a control plane. The console observes; it cannot start, stop, or modify any fleet lane, model, or repository.
- Not an authentication, authorization, payment, or decision system over people.
- Point-in-time telemetry is not the system of record: the khipu receipts mesh is the durable record.
- No personal or confidential data; no adversarial use of estate telemetry.

## System architecture

```mermaid
flowchart LR
  UI["static/index.html, no build step, 30s refresh"] -->|"fetch /api/*"| API["FastAPI app.py, port 7860"]
  API -->|"X-SZL-Receipt sha256 on every response"| UI
  API --> HUB["Hugging Face Hub, anonymous read"]
  API --> GHAPI["GitHub org API, szl-holdings"]
  API -->|"if SALAD_API_KEY set"| FLEET["Salad fleet lanes"]
  API --> BAKED["hash-pinned baked estate receipts"]
  FLEET -.->|"probe fails"| UNKNOWN["labeled SNAPSHOT or UNKNOWN, never fabricated green"]
```

## Evaluation and measured results

- Verified property, not a benchmark claim: every /api/* response carries the receipt header, and every failing probe renders a labeled SNAPSHOT or UNKNOWN (Doctrine v11: honest UNKNOWN over fabricated green).
- /api/health exposes a measurable self sha256 of app.py so the running build can be verified against source.
- No synthetic benchmark scores are claimed on this card.

## Evaluation limitations

- Telemetry is point-in-time (30s auto-refresh), not continuous.
- Fleet data requires SALAD_API_KEY; without it the panel renders a labeled snapshot.
- No load testing, SLA, or uptime data has been measured and published here.

## Ethical considerations

- Fail-closed by design: deny by default, honest UNKNOWN over fabricated green.
- Public data only; the console collects no personal data.
- Anti-deception commitment: state provenance (live, snapshot, unknown) on every panel.

## Deployment recommendations

- The image listens on port 7860. A passing local smoke is not a publication
  approval; the [revision-bound admission report](docs/operations/RUNTIME_SMOKE_AND_PUBLICATION_HOLD.md)
  records the parity, syntax and fleet holds.
- For szlholdings.com, use the owner-gated Cloudflare path described above (billing and DNS are owner-only per doctrine).
- Public operation needs no secrets; keep SALAD_API_KEY server-side only if live fleet telemetry is enabled.

Apache-2.0 aligned with the rest of the estate. (c) SZL Holdings.
