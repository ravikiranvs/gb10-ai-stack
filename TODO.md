# TODO

Planned work that is not part of the current setup. Things still to check are in `TO-VERIFY.md`.

## OpenClaw / NemoClaw

- [ ] **Telemetry from the sandbox.** Add a network policy preset allowing the OpenClaw binaries to reach `host.openshell.internal:4318` (see NemoClaw's *Create Custom Policy Presets*: `nemoclaw <sandbox> policy add --from-file …`, no `allowed_ips`), then enable the `diagnostics-otel` plugin (`openclaw plugins install @openclaw/diagnostics-otel`, `diagnostics.otel.endpoint`). Needs a decision on how the private `DOCKER_BRIDGE_IP` is allowed.
- [ ] **Single sign-on into OpenClaw.** Revisit when NemoClaw stops rewriting `gateway.auth.token` at start (then `trusted-proxy` + `deviceAutoApprove` would remove the token and pairing steps).
- [ ] **MCP session close.** The OpenShell MCP policy rejects the `DELETE` that ends an MCP session (`invalid JSON`). Harmless; check a newer NemoClaw.
- [ ] **Put the image note into the repo** as a template that `nemoclaw-setup.sh notes` renders, instead of an inline string.

## Access and onboarding

- [ ] **Remove-user script.** `scripts/add-user.sh` has no counterpart: removing someone means editing `users.yml` through the container, pressing Revoke on their devices, and deleting their LiteLLM key `nb-<login>`, MinIO user and bucket `u-<login>`, notebook volume `jupyter-<login>` and (optionally) their Linux account by hand (README, *Remove a person*). A `scripts/remove-user.sh` could do all of it.
- [ ] **Dashboard user management** (add/remove users, reset second factors) on top of ops-bridge, so no shell is needed.
- [ ] **Per-user OpenClaw access.** The gateway token is shared; real per-user tokens or SSO need the NemoClaw change above.

## Stack

- [ ] **Reboot test and start order.** Make `litellm`/`alloy` start reliably when `${DOCKER_BRIDGE_IP}` belongs to a network NemoClaw creates (or find a stable address).
- [ ] **Dashboard: real ComfyUI state.** The "hot/unloaded" label is the dashboard's own flag; read ComfyUI's GPU use instead (`/system_stats`).
- [ ] **Pin the floating base images** (`ubuntu:24.04`, `python:3.12-slim`).
- [ ] **Image output cleanup.** `data/comfy-output` grows without bound and holds root-owned files.
- [ ] **Ship the sudo audit off the machine.** Root can erase the grant log and recordings; forwarding them (or the auditd stream) somewhere root on this host cannot reach would make the record tamper-evident.
- [ ] **Alerts.** None are provisioned. Candidates: GPU temperature, memory headroom, Magnitude or the loaded model down, gpu-exporter stale, LiteLLM 5xx rate.

- [ ] **Memory cap for Magnitude.** `magnitude` has none: a large model (Qwen3.8 Flash Next NVFP4 is 132 GB, DeepSeek 250 GB) can take the memory ComfyUI and the notebooks need. Set `mem_limit` (about 100g) on the service; Magnitude fits models to the container limit. Needs a Magnitude recreate.
- [ ] **Short LiteLLM aliases** for the other models (only `qwen4` exists), and a default `JUPYTER_AI_MODEL` for the notebook template.
- [ ] **Clean up the vLLM leftovers.** The `ai-stack_vllm_cache` volume, `secrets/hf_token` (Magnitude ignores `HF_TOKEN`; the init script and `compose.yaml` still create and declare it) and `LLAMA_SWAP_VERSION` / `VLLM_IMAGE` in an existing `.env`.
- [ ] **Speech to text.** Whisper went with vLLM and Magnitude serves only GGUF language models, so there is no transcription endpoint. Needs a separate service (for example a Whisper container behind LiteLLM).
- [ ] **Magnitude metrics.** Prometheus no longer scrapes any model server; check whether Magnitude exposes metrics and add a board.
- [ ] **Magnitude behind a path.** Its app cannot be moved under `/magnitude`; a base-path option upstream would remove the root routes in the Caddyfile (`/assets`, `/rpc`, `/health`, `/auth/session`, `/models`, ...).

## Observability

- [ ] **Host network metrics.** node-exporter runs in a container and reports the container's own network interfaces, not the host's, so the dashboard has no host-level traffic numbers. Options to try:
  - run node-exporter with `network_mode: host` (check that it still reaches the `obs` network for Prometheus, for example by publishing `127.0.0.1:9100` and scraping it through the host gateway), or
  - add `--collector.netdev.device-include` filters and mount `/proc/1/net` from the host.

  Then add host traffic panels (per-interface rx/tx, errors) to `observability/grafana/dashboards/gb10-overview.json`. Keep `--no-collector.cpufreq`, which hangs on the GB10.
- [ ] **Fuller dashboards**: Magnitude (its metrics are not scraped yet), LiteLLM and OpenClaw boards (only the overview ships).
