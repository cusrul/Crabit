# OpenCode authoring session (development)

`opencode_local.py` runs one authenticated OpenCode web UI against one Crabit
App draft. It is the authoring half of the Windows App Workshop; the Flutter
page keeps the NanoUI/A7 preview on the left and displays this session in a
WebView on the right. The container does not open a watch or run the writer
directly. Shared web authoring can request a host build or queue a write for
Flutter confirmation. Only the legacy desktop entry exposes the
host-mediated `flash` tool.

Firmware project drafts use the SDK adapter for preview only. The host packages
the frozen STM32 and BW16 firmware sources without injecting an SDK App, so a
watch face stays in the STM32 clock and a BW16 game stays in the game menu.
Standalone SDK App drafts still use the SDK App build. None of these choices
changes the Flutter write confirmation.

## Fixed distribution

- Image: `ghcr.io/anomalyco/opencode:2.3.2`, pinned by the multi-architecture
  index digest
  `sha256:be07cc4afd6d668d91b77accf1bc4338c87b39fbacc0a61666eb003781015f5a`.
- Official V2 documentation lists versioned Docker images at
  <https://opencode.ai/docs/>; `POST /api/pair`, `GET /api/info`,
  `GET /api/session/active` and `GET /api/session/{id}/...` are documented in
  the V2 API reference.
- Verified on 2026-11-23: the tag resolved to that digest, the amd64 image ran
  `opencode v2.3.2`, and the Windows WSL2 host reached its loopback port.

## Run

Inside WSL (the Flutter app starts exactly this command):

```sh
python3 -B sdk/workshop/opencode_local.py serve /absolute/wsl/session-abc
```

The process prints one JSON line on stdout and then keeps running:

```json
{"url":"http://127.0.0.1:43123/","pair_url":"http://127.0.0.1:43123/auth/connect/...","port":43123,"expires_in":300,"version":"2.3.2","container":"crabit-sdk-workshop-...","docs_root":"/opt/crabit"}
```

- `url` is the loopback address of the official web UI.
- `pair_url` is a single-use browser link that signs the WebView in with a
  session cookie. It expires after `expires_in` seconds. Treat it as a bearer
  credential: pass it through the pipe/process boundary only, and do not log or
  persist it.
- API clients without a session are rejected with HTTP 401. The official Basic
  auth user is `opencode`; this runner never prints or exposes its generated
  password, so use `pair_url` rather than a password prompt.
- `docs_root` points at the read-only SDK/NanoUI documentation inside the
  container.

### Stdin commands

Each line is one JSON object. Responses are one JSON object per line.

```json
{"command":"pair"}
{"ok":true,"pair_url":"http://127.0.0.1:43123/auth/connect/...","expires_in":300}
```

Mint a fresh link when the old one was already used or has expired.

```json
{"command":"status"}
{"ok":true,"paused":false,"container":"crabit-sdk-workshop-...","url":"...","version":"2.3.2","active_sessions":0}
```

`active_sessions` comes from the official `GET /api/session/active` route. An
empty `data` map means no foreground session drain is running. OpenCode also
exposes `session.status` / `session.idle` events on `GET /api/event`; the
runner uses the active-session route because it is a direct state query.

```json
{"command":"freeze","snapshot":"/session/version-abc/snapshot","sdk_image_id":"sha256:..."}
{"ok":true,"app_sha256":"...","sdk_image_id":"sha256:..."}
{"ok":false,"error":"OpenCode session is busy; wait for idle before freezing"}
```

The snapshot must be a `.../snapshot` leaf inside a **sibling output directory
of the draft** (the Flutter session layout is `session-*/project` plus
`session-*/version-*/snapshot`). The sibling directory must already exist. The
destination is never trusted as an arbitrary host path, and the snapshot must
not already exist.

Freezing uses the workshop helper only:

```sh
python3 -B sdk/workshop/workspace.py freeze <draft> <snapshot> <sdk_image_id>
```

There is no fallback to `sdk/container/local_app.py`, because that baseline
accepts files the workshop policy rejects. A missing or broken `workspace.py`
fails closed with `{"ok":false,...}`.

Before pausing, the runner confirms twice that the official active-session map
is empty. The caller must also disable the WebView/UI before sending `freeze`;
the runner cannot prevent a click that lands between the idle check and
`docker pause`. While paused, the helper copies and validates the draft; the
runner always unpauses in a `finally` block, including on failure. The helper
has a 30-second cap within the pane's 90-second command timeout; a timed-out
snapshot is incomplete and must be discarded.

`{"command":"stop"}` and end of stdin both stop and remove the container.
`SIGTERM`/`SIGINT` run the same cleanup.

## Legacy desktop isolation model

The settings below apply to the direct `serve` command above. Shared web
authoring uses the development image described under Scoped LAN sessions.

- Fixed official image pinned by digest; no mutable tag after the first pull.
- Container runs **non-root**. DrvFS drafts under `%LOCALAPPDATA%` are
  world-writable and use UID/GID `10001`; a WSL-native draft uses its non-root
  owner. Root-owned drafts are refused.
- Read-only container root filesystem. `/tmp` is a per-session tmpfs
  (`size=1g,mode=1777`) that holds `HOME` and other ephemeral state. OpenCode's
  data directory is one dedicated Docker named volume
  (`crabit-sdk-workshop-opencode-v1` by default): it holds the account database
  used by `/connect` so a container or owner restart does not require the
  provider to be connected again. It is not a host bind, the draft, the
  repository or the shared LAN stage.
- The named volume is created with ownership labels and reused only when those
  labels match. A one-time init container uses the same pinned image with no
  network, a read-only rootfs, and a fixed `chown`/`chmod 0700` script; a
  non-root probe then proves the workshop user can write it. A failed init
  closes the start instead of silently falling back to ephemeral storage.
- The whole project draft is mounted read-write at `/workspace`; vendor SDK and binary asset trees are supplied by the image, not the draft.
- The read-only managed [OpenCode policy](author_policy.json) restricts the
  agent to project draft edits, SDK references and managed workshop tools. Shell, Code Mode, subagents,
  and externally configured MCP servers, skills and plugins are disabled.
  This is defense in depth, not an OS sandbox or a way to run untrusted Apps.
- Read-only mounts: `sdk/README.md`, `sdk/CONTRACT.md`, `sdk/DESIGN.md`,
  `sdk/app.schema.json`, `sdk/include`, `sdk/examples`,
  `libraries/NanoUI/README.md`, `libraries/NanoUI/docs`,
  `libraries/NanoUI/src/NanoUI` (the public headers included by
  `crabit/sdk.h`), `docs/nanoui`, `docs/guide/nanoui.md`,
  `docs/guide/assets.md`. No whole `docs`, `sdk`, or firmware tree is exposed.
  These are source-checkout references. The Windows installer includes only
  the reviewed host allowlist; it does not include `docs/nanoui` or
  `docs/guide/assets.md`.
- `--cap-drop ALL`, `--security-opt no-new-privileges`, `--pids-limit 512`,
  `--memory 2g`. No Docker socket, no host config directory, no devices, no
  privileged mode, no host network.
- The port is published as `127.0.0.1:<ephemeral>:4096` only. WSL2's default
  localhost forwarding makes the same `127.0.0.1` port reachable from Windows;
  no LAN interface is opened. After `docker run`, the runner reads the complete
  `docker port` output and accepts exactly one mapping whose address equals the
  requested host. A wildcard, extra line, other address, invalid literal or a
  port different from an explicit `--port` fails the start and removes this
  session's own container.
- `--log-driver none`: container stdout/stderr cannot become a Docker log, so
  the generated password cannot leak through `docker logs`. The runner also
  redacts `OPENCODE_PASSWORD=...` and Basic auth fragments from errors.
- The generated password is written to a `0600` env file only for the
  `docker run` call and deleted immediately. It is not printed and not passed in
  argv. Like any container environment value it is visible to the Docker
  control plane (`docker inspect`) for the live container; it is not stored in
  runner logs, the readiness line, or a host config file.

## Scoped LAN sessions

`backend.py serve --lan --authoring` reuses this session class with
`tools=False`, but always passes `host="127.0.0.1"` and starts it lazily on the
first authenticated chat request. Even when the operator chooses a private LAN
address for the backend, the container is published only on loopback; the
phone never receives its port or a pairing link. The LAN listener exposes only
the bounded text routes documented in `README.md`, and the official web UI,
pairing page, PTY, provider and config APIs stay unreachable from the phone.
The desktop four-tool MCP channel is not started. A scoped LAN session exposes
only one bounded server with `propose_phone_write`, which can record a pending
offer to open the phone's OTG flow for one exact cached release. It cannot
preview, build, publish or flash, and the offer contains no bytes, path, URL or
credential. The phone uses the backend's normal `/api/freeze` and
`/api/local-release` routes, and only a user tap hands the verified cached
bundle to the existing Android writer.

### Shared web authoring

`--author-web` uses a development image derived from the same pinned OpenCode
image. Docker builds it on the first use of a new recipe and then reuses the
cached image. There is still one OpenCode authoring container; preview and
packaging keep their existing SDK build path. The authoring root filesystem is
writable, OpenCode can run development tools without approval, and the draft
owner can use `sudo` inside the container. Outbound networking lets it install
dependencies and fetch assets. The shared launcher does not apply the legacy
read-only root, all-capabilities drop, `no-new-privileges`, or Crabit-specific
PID and memory limits. Its project and account volume persist across
container recreation; package installs and other container-local changes do
not.

The web path still publishes OpenCode only on loopback. Desktop and paired
phone browsers use the same dedicated instance and forward OpenCode HTTP
features without a per-route allowlist or session filtering. Crabit still
checks pairing and origin; OpenCode's own pairing endpoints are not proxied.
Pair only with people you trust to use the whole authoring instance. The
HTTP proxy does not tunnel OpenCode terminal WebSockets.

The launcher does not mount the host repository, Docker socket
or USB devices. Aside from the draft, account volume and existing MCP mailbox,
the launcher exposes only selected read-only SDK references, including the
STM32 preview files; it does not use Docker privileged mode. The scoped tool
`request_flash` only queues a request; the executing Flutter client still
requires the user's confirmation. The legacy desktop `flash` tool calls the
host writer directly, so that path keeps its original hardened policy.

Lazy start keeps its long Docker pull/run/readiness work outside the backend's
`_chat_lock`. `Session.cancel()` stops the current subprocess or readiness
loop, and the owner-only cleanup stops and removes the named container and
then verifies its absence. A failed cleanup is reported and leaves the session
handle intact so a later stop can retry; `chat_stop` does not return
`started:false` until removal is confirmed. The same cleanup runs after a
failed or cancelled start, including a rejected `docker port` mapping, so no
half-started container survives a normal launcher shutdown. This is bounded by
subprocess and HTTP timeouts; it is not a broad container sweep and never
touches another session's container.

## Provider credentials

The Windows WebView path lets the user connect a provider inside the official
web UI. Same-origin links stay in the pane; external HTTPS links and popup
targets open in the system browser. OpenCode V2 stores a successful `/connect` account in the server's SQLite
database under `$XDG_DATA_HOME/opencode/opencode.db`; the runner points that
variable at the root of one dedicated Docker named volume:

- default name: `crabit-sdk-workshop-opencode-v1`
- `CRABIT_WORKSHOP_OPENCODE_VOLUME` overrides it with another explicit Docker
  volume name; a host path or drive prefix is rejected, never reinterpreted.

The volume is created and verified with workshop ownership labels. A volume
that already has the name but foreign or missing labels is refused and left
untouched. On first use, a fixed one-shot container based on the pinned
OpenCode image runs with no network, a read-only rootfs, and only the
capabilities needed to `chown` the volume to the non-root workshop user and set
mode `0700`; a second fixed probe runs as that user and checks write access. If
either step fails, the session does not start. OpenCode still runs as the draft
owner in shared web authoring; that mode also grants access to the container's
root account and therefore to the workshop's own model data.

Closing the OpenCode page does not stop the one owner session; reopening it
reuses the same container, and if the owner or container is restarted, OpenCode
reopens the same account database instead of asking for the provider again.
`close()` removes only this session's container (and its lease); it never
removes the account volume.

The WebView itself remains a private/incognito browser store: its short-lived
pairing cookie is deliberately not shared between workshop servers. A fresh
same-origin ticket is issued each time the page opens, so that browser state is
not the credential store. The runner never reads, prints, copies or migrates
the database, and never places a key in argv, an environment value, a log, the
draft or a response.

To disconnect the provider or reset the workshop account store, stop the
workshop and explicitly remove the named volume (for example
`docker volume rm crabit-sdk-workshop-opencode-v1`). Do not point the override
at a path or a normal personal OpenCode volume. Each Docker context or daemon
has its own volume; data is not shared across contexts.

The phone chat has no credential form. It creates its fixed session with the
documented official free model `opencode/deepseek-v4.1-flash-free` and never
accepts provider configuration through the LAN API. Free-model availability is
not guaranteed; a Windows session with a personal provider remains the path
for other models.

## Verified checks

Run on WSL Ubuntu 22.04, Docker Engine 28.4.0, Windows 11:

- `curl.exe` from Windows: `/api/info` returned 401 without a session and `/`
  returned the official web app shell; the same loopback port worked for a
  fixed and an ephemeral Docker-assigned port.
- Unauthenticated `GET /api/info`, `GET /api/session` and
  `POST /api/session` returned 401.
- Opening `pair_url` with `Accept: text/html` (cookie jar) landed on `/`, set
  the session cookie, and then `GET /api/info` and
  `GET /api/session/active` returned 200. The page contained the official
  `id="root"` app shell.
- No provider was configured and no prompt was sent, so the check made no
  model request and incurred no model charge.
- The container user (`10001:10001`) created a file in a draft under
  `%LOCALAPPDATA%` through the DrvFS mount; the file was visible on the
  Windows path.
- `docker pause` stopped API responses (connection timeout) and `docker unpause`
  restored authenticated `GET /api/info` to 200. The freeze path paused,
  created a valid `snapshot/snapshot.json` with matching `app_sha256`, reported
  `paused:false` afterwards, and removed the container on EOF.
- The exact Windows boundary used by Flutter was exercised: `wsl.exe ...
  python3 -B ... serve <draft>` relayed the readiness line, the Windows client
  opened `pair_url`, authenticated `/api/info`, froze into a Windows-created
  `version-*/snapshot`, and received a clean exit on stdin EOF.
- No named volume was mounted by this earlier acceptance run, no password
  appeared in the readiness line or container logs, and `docker inspect` showed
  `User=10001:10001`, `ReadonlyRootfs=true`. The current named-volume path has
  not yet been exercised against a real Docker engine.

The unit tests do not need Docker:

```sh
python -m unittest discover -s sdk/workshop -p "opencode_local_test.py"
```

## Limits

- Requires the WSL2 `localhostForwarding` default. If it is disabled, the URL
  is only reachable inside WSL; do not replace it with a LAN bind.
- The Flutter pane allows 60 seconds for the first stdout line, so pull the
  pinned OpenCode image once before the first workshop run; the runner also
  pulls it when missing, which may exceed that first-line timeout on a slow
  network.
- The pairing link is single-use and short-lived; the WebView profile must
  consume it promptly. Mint a new link with `{"command":"pair"}`.
- Provider accounts persist in the dedicated workshop named volume, so removing
  that volume (after stopping the workshop) is the way to force a fresh
  provider connection.
- OpenCode can edit only the draft mount, but it is a coding agent, not a
  sandbox for untrusted C++: review generated source before building it.
- No model login, AI-authored edit, firmware execution or hardware acceptance
  is claimed here. The idle gate reduces, but cannot eliminate, a
  user-clicked prompt racing the pause.
