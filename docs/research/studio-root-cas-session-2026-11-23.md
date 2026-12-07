## Parallel bucket session — studio-root-cas

**Date:** 2026-11-23
**Integration branch:** `feat/studio-root-cas` @ `94ac456`
**Coordinator:** Cursor
**Spec:** `docs/superpowers/specs/2026-11-23-studio-root-cas-design.md`
**Tracker:** `docs/research/studio-root-cas-buckets.md`

### Session summary (required — post in chat)

| Bucket | Owner | Planned backend | Resolved backend | Cost pool | Model | Exec | Sub-agent ID | Branch | Commit | Tests | Status |
|--------|-------|-----------------|------------------|-----------|-------|------|--------------|--------|--------|-------|--------|
| SRC0 Root CAS | claude-sonnet | claude-cli | claude-cli | claude_subscription | sonnet | farm | — | `feat/studio-root-cas-bucket-SRC0` | `eb35a4a` — extract shared root Inputs CAS helper | unit pass | merged |
| SRC1 MSS adapter | claude-sonnet | claude-cli | claude-cli | claude_subscription | sonnet | farm | — | `feat/studio-root-cas-bucket-SRC1` | `a0ce562` — route MSS writer through root CAS | unit pass | merged |
| SRC2 Campus adapter | codex-default | codex-cli | codex-cli | chatgpt_plus_codex | gpt-5.1-codex | farm | — | `feat/studio-root-cas-bucket-SRC2` | `ffb9fda` — route campus SVI through root CAS | unit pass | merged |
| SRC3 Telemetry writer | claude-opus | claude-cli | claude-cli | claude_subscription | opus | farm | — | `feat/studio-root-cas-bucket-SRC3` | `f5ab3a3` — CAS-write telemetry studio inputs | unit pass | merged |
| SRC4 MCP wiring | cursor-auto | inline | inline | cursor_included | auto | inline | — | `feat/studio-root-cas` | `94ac456` — expose set_telemetry_inputs | grouped-tool pass | merged |
| SRC5 Agent-fence | cursor-auto | cursor-cli | inline | cursor_included | auto | inline | — | `main` / `approver-v0.1.32` | `dd19eff` — allow set_telemetry_inputs | n/a | merged+deployed |
| SRC6 Live dry-run | cursor-auto | inline | inline | cursor_included | auto | inline | — | — | — | confirm+build SUCCESS | done |

### Integration health (required)

| Check | Result |
|-------|--------|
| Combined tests | `uv run pytest tests/test_studio_root_cas.py tests/test_studio_telemetry_inputs.py tests/test_grouped_tool.py` → **92 passed** |
| Unmerged bucket branches | none on cloudvision-mcp; agent-fence `feat/studio-root-cas-set-telemetry-inputs` not on main |
| Stashed WIP | `tmp-wip-before-studio-root-cas` (pre-feature WIP) |
| Worktrees active | none (integration tree only) |
| Claude capacity at farm | 6% session / 7% week |
| Ollama at farm | banned this feature (no ollama-cloud) |
| Cursor at farm | 36% total / 37% API |
| Capacity source | burnbar |
| Portfolio notes | Claude (SRC0/1/3) + Codex (SRC2) + Cursor auto (SRC4–6); no mtplx-local |

### Economics (required — machine-readable snapshots)

| Provider | Before | After | Delta | Source |
|----------|--------|-------|-------|--------|
| anthropic | 5% / 7% | 6% / 7% | +1 pt / +0 pt | burnbar |
| cursor | 36% / 37% | 36% / 37% | +0 pt / +0 pt | burnbar |
| ollama-cloud | — | — | — | — |
| codex | 7% / 0% | 8% / 4% | +1 pt / +4 pt | burnbar |

| Metric | Value |
|--------|-------|
| Cost pools active | `claude` / `codex` / `cursor` |
| Wall clock (snapshot span) | 23.5 min |
| Buckets / Exec mix | farm ×4 (SRC0–3) / inline ×3 (SRC4–6) |
| Double-burn class | `cross_pool` |
| Snapshot paths | `docs/research/pb-sessions/studio-root-cas/{before,after,economics}.*` |

### Deliverables detail

#### SRC6 — Live dry-run + confirm/build

- **Workspace:** `ws-mcp-ztx-terminattr-20261123` (PENDING; not submitted)
- **Deploy:** `cloudvision_mcp:1.77` + `agent-fence-approver:0.1.32` on strongpod
- **Confirm:** `outcome=accepted` for telemetry root CAS write
- **Build:** `7c80f16d-ea72-4133-add0-0a4ae97a4751` → `BUILD_STATE_SUCCESS`
- **Profiles:** `staging-mgmt-ztx`; assignment `device:WTW23350044`; token `/tmp/cv-onboarding-token`; VRF `mgmt`
- **Stop:** no submit / no Change Control from MCP

### Next buckets

| Bucket | Owner | Model | Blocked by | Action |
|--------|-------|-------|------------|--------|
| human CC | human | — | device token path live | UI review → submit / Change Control |
