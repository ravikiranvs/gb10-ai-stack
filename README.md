# GB10 AI stack

A self-hosted AI agent stack for one NVIDIA GB10 (DGX Spark class, arm64, Ubuntu 24.04). Everything is Docker Compose except NemoClaw, a host CLI that creates the OpenShell sandbox the OpenClaw agent runs in.

- **Language models:** [Magnitude](https://github.com/magnitudedev/magnitude) (GGUF models spread over GPU, RAM and SSD) behind LiteLLM (OpenAI API, virtual keys, MCP gateway). Every model you pull is reachable through LiteLLM under its own name.
- **Images:** FLUX schnell on ComfyUI, exposed to the agent as an MCP tool.
- **Speech:** Kokoro text to speech (CPU), on the same LiteLLM endpoint. There is no speech-to-text since the move away from vLLM.
- **Agent:** OpenClaw in a NemoClaw/OpenShell sandbox.
- **Notebooks and storage:** JupyterHub with one GPU JupyterLab container per person (own LiteLLM and S3 keys), MinIO buckets per person plus `shared`.
- **Terminal:** a browser shell on the machine itself, one unprivileged Linux account per person; admins can take time-boxed, recorded sudo from the dashboard.
- **Access:** one public HTTPS port (Tailscale Funnel) → Caddy → Authelia (password + TOTP/passkey), which is also the single sign-on provider for Portainer, Grafana, LiteLLM, JupyterHub and MinIO.
- **Ops:** dashboard (landing page for everyone), Portainer (containers for admins; private containers for users), Grafana/Prometheus/Loki/Tempo, `ops-bridge` for allow-listed container actions and notebook containers.

| Doc | Read it for |
|---|---|
| this file | Bring-up, daily operations, troubleshooting |
| [`gb10-agent-stack.md`](gb10-agent-stack.md) | How it fits together: routing, auth, security, model lifecycle |
| [`VARIABLES.md`](VARIABLES.md) | Every setting, and which values must match across files |
| [`host/README.md`](host/README.md) | The root-owned host side: browser-terminal accounts, network block, temporary sudo |
| [`TO-VERIFY.md`](TO-VERIFY.md) / [`TODO.md`](TODO.md) | What was tested, what is open / planned work |

## Requirements

- GB10 host, NVIDIA driver working, Docker 29 with GPU support (`docker run --rm --gpus all ubuntu:24.04 nvidia-smi`), your user in the `docker` group.
- Tailscale logged in, HTTPS certificates and Funnel enabled for the tailnet.
- Internet access to Docker Hub, `nvcr.io`, GHCR, Hugging Face, GitHub, npm. About 100 GB of disk for models.
- `sudo mkdir -p /srv/models/{hf,comfy/checkpoints} && sudo chown -R "$USER" /srv/models`

## Bring-up

Run from the repository root. A full first run takes about an hour, mostly downloads and builds.

**1. Secrets and config**
```bash
bash scripts/init-secrets.sh                 # secrets/, data/, .env, authelia/users.yml (asks for an optional HF token)
$EDITOR .env                                 # set PUBLIC_HOST (your *.ts.net name); leave DOCKER_BRIDGE_IP for now
docker run --rm -it authelia/authelia:4.39.28 authelia crypto hash generate argon2   # paste the hash into authelia/users.yml
$EDITOR authelia/users.yml                   # your login, e-mail, group `admins`, the hash
```

**2. Image model weights** (not gated; language models are pulled into Magnitude in step 3)
```bash
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -e HF_HOME=/tmp/hf -v /srv/models/comfy:/models/comfy \
  python:3.12-slim sh -c 'pip install -q huggingface_hub && hf download Comfy-Org/flux1-schnell flux1-schnell-fp8.safetensors --local-dir /models/comfy/checkpoints'
rm -rf /srv/models/comfy/checkpoints/.cache
```

**3. Start the stack**
```bash
docker compose up -d --build authelia litellm-db magnitude litellm comfyui comfy-mcp comfy-gate
bash scripts/create-litellm-keys.sh          # → secrets/litellm_keys.json: openclaw-sandbox, laptop, scripts
docker compose up -d --build alloy prometheus loki tempo grafana node-exporter cadvisor gpu-exporter docker-socket-proxy ops-bridge caddy admin-dashboard portainer jupyterhub kokoro minio minio-mc ttyd
docker compose --profile images build notebook-image   # the per-user JupyterLab image (about 38 GB, mostly NVIDIA's PyTorch base); the Hub starts people's containers from it
```
**Models.** Magnitude starts empty. Pull what you want to serve (or use its web app at `/magnitude/`, admins only, also a dashboard tile), then check LiteLLM:
```bash
docker compose exec magnitude magnitude hardware
docker compose exec magnitude magnitude models recommend --limit 5
docker compose exec magnitude magnitude models pull "<MODEL_ID>"
docker compose exec magnitude magnitude models list          # state, size, context, speed estimate, model id
```
Clients call LiteLLM (`/llm/v1`) with a model's id as `model` (the long `hf:...gguf` string): the `*` route in `litellm/config.yaml` forwards any name to Magnitude, so nothing needs adding per model. The dashboard's *Models* tab lists every installed model with **copy id** and **copy curl** buttons. A model that is *unloaded* is loaded by its first request, which can take minutes. It is a reasoning model: use `max_tokens` of 1000 or more, or `reasoning_effort` `none` for a direct answer. Short names are LiteLLM entries: `qwen4` (the agent model) is one. Magnitude's web app asks for the network key in `secrets/magnitude.env`. Enter through `/magnitude/` (the app rewrites its address to `/`, so reloading there lands on the dashboard); it needs a few root paths too (see `gb10-agent-stack.md`, section 2). **Do not generate images while a model loads** (the memory a model gets is sized from what is free).

**Switching the OpenClaw model.** LiteLLM must know the name and allow it for the `openclaw-sandbox` key (its model list is `*`). Then, on the host:
```bash
nemoclaw inference set --provider compatible-endpoint --model <litellm-name> --sandbox nemoclaw-assistant --no-verify   # verification cannot pass: host.openshell.internal only resolves inside the sandbox
# the new model entry has no context window; set it and drop the old entry (patch built from the live openclaw.json):
docker exec -i -u sandbox -e HOME=/sandbox <sandbox container> openclaw config patch --stdin --replace-path models.providers.inference.models < patch.json
nemoclaw nemoclaw-assistant agent --agent main -m "Reply with exactly the word: pong"
```
Thinking is shown because `agents.defaults.thinkingDefault` is `low` and the model entry sends `reasoning_effort` (see `openclaw/openclaw.patch.json5`); `/think` changes it per session.

**4. Go public and sign in**
```bash
sudo tailscale funnel --bg http://127.0.0.1:9080        # off again: tailscale funnel --https=443 off
```
Open `https://<PUBLIC_HOST>/`, sign in, and enrol a second factor (register two: TOTP and/or passkeys). Without SMTP the one-time link is in `docker compose exec authelia cat /data/notification.txt`. Browsing `127.0.0.1:9080` directly returns 400; use the `*.ts.net` name.

**5. NemoClaw sandbox**
```bash
scripts/nemoclaw-setup.sh install            # NemoClaw CLI; ends with an expected CDI warning
scripts/nemoclaw-setup.sh ca                 # exports Caddy's root CA (the sandbox must trust it)
scripts/nemoclaw-setup.sh onboard            # 3 to 8 minutes
```
The first `onboard` ends with `inference.local returned transient HTTP 503`. Expected: `host.openshell.internal` is the gateway of the `openshell-docker` network that NemoClaw just created, not `docker0`. Point LiteLLM and Alloy at it, then resume (the model must be loaded):
```bash
GW=$(docker network inspect openshell-docker --format '{{(index .IPAM.Config 0).Gateway}}')
sed -i "s/^DOCKER_BRIDGE_IP=.*/DOCKER_BRIDGE_IP=$GW/" .env
docker compose up -d litellm alloy
nemoclaw onboard --resume                    # ends "OpenClaw is ready"
```
Then:
```bash
scripts/nemoclaw-setup.sh mcp                # registers the image tool; ends "credential resolution verified … HTTP 200"
scripts/nemoclaw-setup.sh config             # OpenClaw public origin and base path
scripts/nemoclaw-setup.sh notes              # tells the agent to use the image tool
```

**6. Portainer**
```bash
scripts/portainer-setup.sh config            # environment, restrictions for regular users, `users` team, OAuth settings
```
Open `https://<PUBLIC_HOST>/portainer/`, sign in as `admin` (password in `secrets/portainer_admin_password`) and enter your license under *Settings → Licenses*. Portainer refuses every non-admin login until a license is present. Then `scripts/portainer-setup.sh sso` switches login to Authelia. After that, `admins` are Portainer administrators and `users` are Standard Users.

**7. Use OpenClaw**

Open `https://<PUBLIC_HOST>/connect`. It signs you into OpenClaw. The first connection from a browser shows "Device pairing required": approve it in the dashboard (`/home/`, *OpenClaw devices* card). Ask the agent for an image; the first one takes a minute or two while FLUX loads.

**8. Host side: terminal and temporary sudo** (needs root; see [`host/README.md`](host/README.md))
```bash
sudo bash host/setup.sh                      # gb10-users group, dedicated sshd on 172.17.0.1:2222, network block, account sync every 5 min
sudo bash host/elevate-setup.sh              # optional: the Temporary sudo tab for admins (root daemon, sudo recordings, auditd rule)
docker compose up -d --build admin-dashboard # picks up /run/gb10-elevate
```
Then `/term/` opens a shell as your own account (created within 5 minutes of the account sync).

## Daily operations

| Task | How |
|---|---|
| Add a person | `scripts/add-user.sh <login> <email> [users\|admins]`. They press **Reset password** on the sign-in page, then open `/connect`; you approve their browser. `users` get the landing page (`/home/`, read-only status), OpenClaw, Grafana (Viewer), Portainer (own containers only), Jupyter notebooks, Storage and the Terminal (a Linux account is created within 5 minutes; their storage bucket and notebook keys appear at their first notebook start, so ask them to start Jupyter once); `admins` also get the dashboard controls, device approval, ComfyUI, Grafana Admin and Portainer admin. LiteLLM UI is for `admins` and the `litellm` group: add `,litellm` (`users,litellm`) to give someone a seat. LiteLLM's SSO is free for 5 people and Authelia only lets the `litellm` group sign in, so keep that group to 5. SSO users start as LiteLLM viewers; promote admins in its UI |
| Dashboard | `/home/` for everyone: app tiles, *Notebooks* links, system status and the tabs *Models* (LiteLLM model names and API base URL, click to copy; admins load/unload and warm/free ComfyUI), *Agent runtime* (sandbox and OpenClaw devices) and, for admins, *Temporary sudo*. *Account* (top right) opens Authelia's settings: password, authenticators, security keys. Containers are in Portainer |
| Let a group of people in quickly | Dashboard → *OpenClaw devices* → **Open for 10 min**: new browsers approve themselves and are labelled by who opened `/connect` |
| Remove a person | Delete their block in `authelia/users.yml` (via `docker compose exec authelia`, see [VARIABLES](VARIABLES.md#users-authelia)) and **Revoke** their devices in the dashboard. Then: the Linux account loses terminal access within 5 minutes (files kept; remove with `sudo userdel -r` if wanted); a running notebook server stops at its next idle cull (stop it at `/jupyter/hub/admin`, then delete the volume `jupyter-<login>` if wanted). **Not removed automatically:** their LiteLLM key `nb-<login>` (delete it in the LiteLLM UI, *Virtual Keys*) and their MinIO key and bucket `u-<login>` (`docker compose exec minio-mc mc admin user list local`, then `mc admin user remove`; `mc rb --force local/u-<login>` for the data) |
| Portainer | `admins` see and manage everything. `users` can create, run and delete their own containers (private to them by default; they can choose to share with the `users` team) but cannot see or change anyone else's or the stack's, and cannot use bind mounts, privileged mode, host namespaces, device mappings, extra capabilities or stacks. They can also build their own images (*Images → Build a new image*: Dockerfile editor, upload or URL; *Import* for a saved image) and start containers from them, so custom software deploys through Portainer without a registry. Images are shared, not private, and users cannot delete or push them: admins remove or prune old ones (*Images*). Because `users` cannot use stacks, a multi-container app is deployed as separate containers. GPU containers (`--gpus`) are allowed; published ports and resource use are not limited. **Known gap, accepted:** Portainer cannot stop a user's container from using host networking or joining `ai-stack_ai`, nor an image build from using the host network (`networkmode=host` through the API; the UI does not offer it); from there it can reach services that trust Authelia's `Remote-*` headers (the dashboard, Grafana), so a `users` account that is willing to can act as an admin. Treat `users` as trusted. Break-glass: `scripts/portainer-setup.sh local`, then sign in as `admin` |
| SSO sign-in | Portainer, Grafana and LiteLLM sign in through Authelia OIDC (clients in `authelia/configuration.yml`). Break-glass: Portainer `scripts/portainer-setup.sh local`; Grafana `/grafana/login?disableAutoLogin=true` (user `admin`, `secrets/grafana_admin_password`); LiteLLM `/llm/fallback/login` (master key) |
| Lost second factor | `docker compose exec authelia authelia storage user totp delete <login> --config /config/configuration.yml` (and `webauthn delete <login> --all`); they sign in and enrol again |
| API access | `secrets/litellm_keys.json` → `Authorization: Bearer <key>` to `https://<PUBLIC_HOST>/llm/v1/…` |
| Notebooks | `admins` and `users`: `/jupyter/` (dashboard tile; **Start or stop my server** at `/jupyter/hub/home`, admins also `/jupyter/hub/admin`). JupyterHub signs people in through Authelia (client `jupyterhub`) and starts one JupyterLab container each on NVIDIA's PyTorch image with CUDA torch. Each person has their own volume `jupyter-<username>` (`/work`; anything outside it is lost when the server stops), a memory cap (`NOTEBOOK_MEM_LIMIT`, default 16g, no swap) shown in the status bar, and the GPU. Servers nobody uses for an hour are stopped. **In the notebook, ready to use:** `OPENAI_API_KEY` is the person's own LiteLLM key (10 requests a minute; models `agent`, `whisper`, `kokoro`) with `OPENAI_BASE_URL` / `OPENAI_API_BASE` set, so `openai` and LangChain work directly; `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `AWS_ENDPOINT_URL` give boto3, s3fs, pandas and papermill access to `s3://u-<username>/` (50 GiB) and `s3://shared/`. **Extensions:** Git panel, jupyter-ai chat (default model `agent` through LiteLLM with Qwen's thinking off, about 0.5 s a reply instead of 10 s; the picker also has a "thinking" variant; in your own code the same switch is `extra_body={"chat_template_kwargs": {"enable_thinking": False}}` on the `openai` call, or `model_kwargs={"extra_body": ...}` on LangChain's `ChatLiteLLM`; the LiteLLM *library* in the image is held at 1.105.3 because 1.106 breaks tool calls, see `jupyter/Dockerfile`), storage browser (jupyter-fsspec), Voilà (the **Render with Voilà** button in the notebook toolbar opens a live preview panel beside the notebook, refreshed on save; that panel is an iframe, which JupyterHub's single-user server forbids by default, so `jupyter/jupyter_server_config.py` sets `frame-ancestors 'self'`; the app is also at `/jupyter/user/<name>/voila/render/<notebook>.ipynb`; only that person can open it; two examples, `voila-basic.ipynb` and `voila-showcase.ipynb`, are copied into `/work/examples` at the first start and never overwritten, delete the folder to get them back), papermill (`papermill in.ipynb out.ipynb -p name value`; it can write `s3://` paths; there is no scheduler, and a run stops with the server). The Hub has no Docker access: it asks ops-bridge to run the `notebook` template (`ops-bridge/actions.yaml`), which fixes the image, network, limits and volume, plus `litellm.key` and `s3.provision`, which create the person's keys (derived from `secrets/jupyterhub_cred_secret`, so they are stable and nothing is stored). Notebook containers sit on their own `notebooks` network with LiteLLM and MinIO only; they can reach the internet (and your LAN). **Limits:** the GPU and the GB10's memory cannot be partitioned, so a large notebook competes with Qwen; a person's volume and bucket are not deleted when their account is removed. After changing `jupyter/` or `JUPYTERHUB_VERSION`, rebuild with `docker compose --profile images build notebook-image` and `docker compose up -d --build jupyterhub` (running servers keep the old image until stopped). Back up `jupyterhub_data` and the `jupyter-*` volumes |
| Terminal (host shell) | `/term/` (admins and users, Authelia with two-factor) opens a terminal in the browser on **the machine itself**, as the person's own Linux account with no sudo or docker access (admins: see *Temporary sudo*). **The stack side and the host side (`sudo bash host/setup.sh`, see `host/README.md`) are installed.** ttyd listens on a Unix socket (`data/ttyd/run`) and trusts the `Remote-User` header, which only Caddy can set (it removes any copy the client sent); with no header it refuses the connection. For each browser connection `ttyd/gb10-shell` signs a one-minute SSH certificate for that person with `secrets/ssh_ca` and logs in to a dedicated `sshd` on `172.17.0.1:2222` (certificates only, `AllowGroups gb10-users`, no forwarding), as a plain login shell. **The session ends when you type `exit` (or press Ctrl+D) or close the browser tab:** bash hangs up its background jobs both ways (`huponexit`); only jobs started with `nohup` or `setsid`, or inside a `tmux` you start yourself, keep running. After `exit` the page waits for Enter before opening a new shell (it does not restart by itself). **Shift+Enter inserts a new line in Claude Code** (a browser terminal cannot tell it from Enter, so `ttyd/shift-enter.js`, added to ttyd's page, sends a backslash plus Enter, Claude Code's "new line" shortcut; in bash that is a line continuation). Accounts are created from Authelia's `users.yml` every 5 minutes (names that already exist on the machine are skipped, removed people keep their files), with limits of 16G memory / 1024 tasks / 400% CPU each, and the GPU open. **Without the per-user network block (`host/gb10-users.nft`, installed by the script) a shell on this machine can forge `Remote-User` and reach the dashboard, ComfyUI and Portainer.** Disable an account by removing it from `gb10-users`, not with `passwd -l` (a locked account can still log in with a certificate). ttyd's limit of 20 connections is shared by everyone |
| Temporary sudo | Admins only, after `host/elevate-setup.sh`: dashboard → *Temporary sudo* tab, a reason (5-200 characters) and 5/15/30/60 minutes; then `sudo` works in that admin's `/term/` session. **End now** or `gb10-elevate drop` ends it early; `gb10-elevate status` shows whether you are elevated. When it ends the grant file is removed and that login's root processes are killed. Every grant and every sudo session is recorded for 30 days (grant log, sudo I/O recordings, auditd); the tab lists them and offers downloads. Root can remove its own traces, so this is a record, not a guarantee. Details in `host/README.md` |
| Storage | Everyone signed in: `/s3/` (dashboard tile "Storage"), the MinIO console with Authelia SSO. The group names the policy: `users` see only their own bucket `u-<username>` and `shared` (everyone reads `shared`; each person writes only under `shared/<username>/`, so ownership stays clear); `admins` see and manage everything, which is also how you see who owns what. Each bucket has a 50 GiB hard quota (`actions.yaml`, `s3.provision`). The S3 API is reachable only from the `notebooks` network. This is the **pgsty community fork** of MinIO: upstream's open-source edition is archived and its images are gone, so the tags are pinned (`MINIO_IMAGE`, `MC_IMAGE`) and security fixes depend on that fork. Break-glass: with SSO on the console offers only the Authelia button, so use the root account `S3ROOT` (password in `secrets/minio.env`) through `docker compose exec minio-mc mc ...`. Back up `minio_data` |
| Image API (scripts) | For a machine that cannot do the browser login: `https://<PUBLIC_HOST>/comfy-api` with `Authorization: Bearer <COMFY_API_TOKEN>` (from `.env`). Only `POST /prompt`, `GET /history/<id>`, `GET /view` and `GET /system_stats`. `POST /prompt` takes **FLUX schnell graphs only** (the node types of `comfyui/workflows/flux-schnell-api.json`, up to 2048×2048, 4 images, 20 steps; other keys are dropped) and answers 429 when 4 jobs are queued. Images are saved under `output/api/`, so fetch them from `/view` with exactly `filename`, `subfolder=api` and `type=output` (history entries also carry `metadata`: leave it out); nothing else can be read. Do not submit while a language model is loading (§4 of [the architecture](gb10-agent-stack.md)). **Rotate the token** (the old one stops working at once; Caddy restarts, a few seconds' outage): `sed -i '/^COMFY_API_TOKEN=/d' .env && printf 'COMFY_API_TOKEN=%s\n' "$(openssl rand -hex 32)" >> .env && setsid -f docker compose up -d --no-deps caddy >/dev/null 2>&1`, then update the client (`setsid` matters: restarting Caddy closes a `/term/` session, which would otherwise kill compose halfway and leave the site down; from anywhere else it is harmless). A plain `docker compose restart` does **not** pick up a new token |
| Speech | Same endpoint and keys: `POST /llm/v1/audio/speech` (model `kokoro`, alias `tts-1`, voices such as `af_heart`). Speech-to-text is not offered. |
| Read an Authelia link without SMTP | `docker compose exec authelia cat /data/notification.txt` |
| Everything off the internet | `tailscale funnel --https=443 off` |

**E-mail (optional).** Authelia sends reset links and one-time codes by SMTP. Without it they go to a file. To enable (Brevo shown; any SMTP service works): create an SMTP key, put it in `secrets/authelia_smtp_password` (`read -rs k && printf '%s' "$k" > secrets/authelia_smtp_password`, no trailing newline), set `SMTP_ADDRESS` (`smtp://smtp-relay.brevo.com:587`), `SMTP_USERNAME` and `SMTP_SENDER` (a verified sender) in `.env`, then `docker compose up -d authelia`. If the service has IP allow-listing and your IP changes, switch it off. A sender and recipient on the same freemail domain (for example both `@protonmail.com`) can be silently dropped: use a different recipient domain or your own domain.

## Things that will surprise you

- **OpenClaw needs its own gateway token** on top of Authelia (NemoClaw rewrites it at every start, so single sign-on is impossible). `/connect` hands it to signed-in users; the token is shared, control is by Authelia group and the device list. The Control UI strips `#token=` from the address bar after reading it: normal.
- **Re-onboarding the sandbox** (needed to change image input, reasoning, context window or the CA) resets OpenClaw config, MCP registration, the gateway token and the device list. Re-run `mcp`, `config`, `notes`; everyone reconnects via `/connect`.
- **Never set OpenClaw `gateway.auth` to `trusted-proxy`.** The sandbox container then exits at start.
- **`DOCKER_BRIDGE_IP` must equal the `openshell-docker` gateway.** `nemoclaw-setup.sh` warns when it does not.
- **GitHub drops HTTP/2 clones from this host**: `nemoclaw-setup.sh install` forces HTTP/1.1 and retries.
- Secrets, `.env`, `authelia/users.yml` and `data/` are git-ignored. Nothing prints secret values.

- **Portainer's user isolation is not a security boundary.** It keeps users' containers private from each other and blocks bind mounts, privileged mode and the like, but a user can still start a container on the host network or on `ai-stack_ai` and forge the `Remote-*` headers that the dashboard and Grafana trust. Only give `users` to people you would trust with admin access. Fix, if that changes: a filtering proxy in front of Portainer's Docker socket, and a shared secret from Caddy for header-trusting services.

## Troubleshooting

| Symptom | Check |
|---|---|
| Login loops or lands on `http://` | `PUBLIC_HOST` in `.env` must be the exact `*.ts.net` name; `docker compose logs authelia caddy` |
| `/connect` or dashboard says the bridge/sandbox is down | `docker compose ps ops-bridge`; `docker ps` shows `openshell-default--<sandbox>-…`; `nemoclaw <sandbox> status` |
| Agent never answers | Model still loading (`/running`), or `DOCKER_BRIDGE_IP` is wrong |
| Agent draws SVG instead of calling the image tool | `scripts/nemoclaw-setup.sh notes` |
| `mcp` says "non-prefix partial state" | `nemoclaw <sandbox> mcp remove comfy_image`, delete the leftover provider (`openshell provider list` / `delete`), rerun |
| No reset e-mail | `docker compose logs authelia`, then the SMTP service's log; see the same-domain note above |
| Grafana / LiteLLM / Portainer sign-in fails with `invalid_client` | `docker compose logs authelia` names the mismatch: the client secret (`secrets/*_oidc_secret` must be readable by the app) or `token_endpoint_auth_method`. After editing `authelia/configuration.yml`, `docker compose restart authelia` |
| Portainer: "No valid Portainer License found" | Non-admins cannot sign in until the license is entered (see step 6) |
| LiteLLM UI refuses a signed-in `users` account | Only `admins` and the `litellm` group (5 seats) may use it: `add-user.sh <login> <email> users,litellm` for new accounts |
| Magnitude web app says "Reconnecting to Magnitude" | `docker compose logs --since 10m caddy \| grep -c '"status":502'`: 502s on `/rpc` meant Authelia timing out, so `/rpc`, `/health` and `/assets` skip `forward_auth` (Caddyfile). Magnitude itself: `docker compose ps magnitude`, `magnitude hardware` |
| A call to an old name (`agent`, `qwen3.6-35b`, `whisper`) fails | Those models are gone. Use a Magnitude model id or `qwen4`; keys made earlier may still list the old names: `/key/update` with models `["*"]` (notebook keys are fixed at the next server start) |
| Edited `Caddyfile` (or another single-file mount) but nothing changed | Single-file bind mounts keep the old file when an editor or `sed -i` replaces it: `docker compose up -d --force-recreate caddy`, or `docker compose restart caddy` (Caddy's admin API is off) |
| *Temporary sudo* tab says the service is unreachable | `systemctl status gb10-elevated`; `ls -l /run/gb10-elevate/web.sock` (owner uid 10001); the dashboard must have been (re)created after `elevate-setup.sh` ran: `docker compose up -d --force-recreate admin-dashboard` |

## Layout

```text
compose.yaml  .env.example  scripts/  secrets/ data/ (git-ignored)
branding/  caddy/  authelia/  litellm/  comfyui/  comfy-mcp/  jupyter/  jupyterhub/  minio/  ttyd/  host/  dashboard/  ops-bridge/  openclaw/  observability/
```
