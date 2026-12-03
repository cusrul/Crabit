"""Run one authenticated OpenCode web session against one Crabit App draft.

The session is the fixed official OpenCode V2 image, reached only through a
loopback-published port. The draft directory is the only writable bind mount;
a dedicated Docker named volume holds OpenCode's provider-account database,
and a small set of SDK/NanoUI documentation is mounted read-only. Provider
credentials are entered by the user in the official web UI and are stored by
OpenCode in that volume, so they survive a container or owner restart and
remain outside the draft, repository and shared stage. This runner never reads
or prints them.

Protocol (stdout, one JSON object per line):

    {"url": ..., "pair_url": ..., "port": ..., "expires_in": ...}

    {"command": "freeze", "snapshot": "/session/version-*/snapshot", "sdk_image_id": "sha256:..."}
    {"ok": true, "app_sha256": "...", "sdk_image_id": "sha256:..."}
    {"ok": false, "error": "..."}

    {"command": "pair"}                  -> {"ok": true, "pair_url": ...}
    {"command": "status"}                -> session state, no secrets
    {"command": "stop"}                  -> stop and exit

End of stdin stops the container. The pairing link is a short-lived, single-use
bearer URL for the browser and is never written to a log file.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tool_dispatch import ToolDispatch  # noqa: E402
from workshop_mcp import (  # noqa: E402
    PROPOSAL_INSTRUCTIONS,
    PROPOSAL_TOOL_NAMES,
    PROPOSAL_TOOLS,
    LAN_AUTHOR_TOOLS,
    SHARED_AUTHOR_INSTRUCTIONS,
    MailboxRelay,
    WorkshopMcp,
    create_mailbox,
)

VERSION = "2.3.2"
IMAGE = "ghcr.io/anomalyco/opencode"
# The multi-architecture index digest published for the 2.3.2 tag on
# 2026-11-18. Pinning the digest makes the tag mutable-state irrelevant.
IMAGE_DIGEST = "sha256:be07cc4afd6d668d91b77accf1bc4338c87b39fbacc0a61666eb003781015f5a"
IMAGE_REF = f"{IMAGE}@{IMAGE_DIGEST}"
AUTHOR_IMAGE_BUILD_TIMEOUT = 1200
CONTAINER_PORT = 4096
CONTAINER_UID = "10001:10001"
CONTAINER_HOME = "/tmp/oc-home"
# OpenCode V2 keeps connected provider accounts in its data database
# ($XDG_DATA_HOME/opencode/opencode.db). Mount one stable Docker named volume
# there so a container or owner restart keeps the user's own provider
# connection without exposing a host directory or the normal OpenCode home.
CONTAINER_DATA_HOME = "/var/lib/crabit-opencode"
DATA_VOLUME_PREFIX = "crabit-sdk-workshop-opencode-v1"
DATA_VOLUME_ENV = "CRABIT_WORKSHOP_OPENCODE_VOLUME"
DATA_VOLUME_LABEL = "crabit.sdk-workshop.opencode-data"
DATA_VOLUME_LABEL_VALUE = "1"
DATA_VOLUME_SCOPE_LABEL = "crabit.sdk-workshop.opencode-scope"
DATA_VOLUME_SCOPE_VALUE = "sdk-workshop-v1"
CONTAINER_VOLUME_LABEL = "crabit.sdk-workshop.opencode-volume"
OFFLINE_AUTHOR_BASE_IMAGE_ENV = "CRABIT_WORKSHOP_OFFLINE_AUTHOR_BASE_IMAGE"
OFFLINE_AUTHOR_IMAGE_ENV = "CRABIT_WORKSHOP_OFFLINE_AUTHOR_IMAGE"
LEASE_NAME_PREFIX = "crabit-sdk-workshop-opencode-lease-"
LEASE_VOLUME_LABEL = "crabit.sdk-workshop.opencode-lease"
LEASE_OWNER_LABEL = "crabit.sdk-workshop.opencode-lease-owner"
VOLUME_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
CONTAINER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
UID_GID = re.compile(r"[0-9]{1,10}:[0-9]{1,10}\Z")
REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
DENIED_ACTIONS = frozenset(
    {"shell", "execute", "subagent", "skill", "webfetch", "websearch"}
)
# OpenCode 2.3.2 reads the global document from $HOME/.config/opencode. The
# workshop's unprivileged user cannot create that directory under the /tmp
# tmpfs, so point OPENCODE_CONFIG at one fixed read-only file instead.
MANAGED_CONFIG = "/etc/opencode/opencode.json"
AUTHOR_CONFIG_TEMPLATE = "/opt/crabit/workshop-author.json"
PASSWORD_USER = "opencode"
READY_TIMEOUT = 60.0
STOP_TIMEOUT = 5
DOCKER_TIMEOUT = 120.0
DOCKER_PULL_TIMEOUT = 1800.0
DOCKER_QUERY_TIMEOUT = 20.0
DOCKER_POLL = 0.1
IDLE_ATTEMPTS = 2
IDLE_GAP = 0.35
PUBLISHED_PORT = re.compile(r"\[?([0-9A-Fa-f:.]+)\]?:(\d{1,5})\Z")
SHA256_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
APP_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
WORKSPACE_SCRIPT = Path(__file__).resolve().parent / "workspace.py"
SECRET_PATTERNS = (
    re.compile(r"(OPENCODE_PASSWORD=)[^\s\"']+"),
    re.compile(r"(Authorization:\s*Basic\s+)\S+", re.IGNORECASE),
)

# Read-only documentation and SDK sources, relative to the repository root.
# The draft is never part of this table; it is the only writable mount.  Whole
# repository trees are deliberately not exposed.
REFERENCE_MOUNTS = (
    ("sdk/README.md", "/opt/crabit/sdk/README.md"),
    ("sdk/CONTRACT.md", "/opt/crabit/sdk/CONTRACT.md"),
    ("sdk/DESIGN.md", "/opt/crabit/sdk/DESIGN.md"),
    ("sdk/app.schema.json", "/opt/crabit/sdk/app.schema.json"),
    ("sdk/include", "/opt/crabit/sdk/include"),
    ("sdk/examples", "/opt/crabit/sdk/examples"),
    ("libraries/NanoUI/README.md", "/opt/crabit/libraries/NanoUI/README.md"),
    ("libraries/NanoUI/docs", "/opt/crabit/libraries/NanoUI/docs"),
    ("libraries/NanoUI/src/NanoUI", "/opt/crabit/libraries/NanoUI/src/NanoUI"),
    ("docs/nanoui", "/opt/crabit/docs/nanoui"),
    ("docs/guide/nanoui.md", "/opt/crabit/docs/guide/nanoui.md"),
    ("docs/guide/assets.md", "/opt/crabit/docs/guide/assets.md"),
)
AUTHOR_PREVIEW_REFERENCES = (
    "README.md",
    "sdk/cmake",
    "sdk/internal",
    "sdk/preview",
    "sdk/workshop/stm32-face",
    "tools/crabit_sdk_manifest.py",
    "firmware/stm32/Core/NanoUI/assets/generated/desktop",
    "libraries/NanoUI/tools/media_builder.py",
    "libraries/NanoUI/tools/nanoui_tools",
)
REFERENCE_ROOT = "/opt/crabit"
WORKSPACE_PATH = "**"
PATH_ACTIONS = ("external_directory", "read", "edit")
SENSITIVE_PATH_ROOTS = (
    CONTAINER_HOME,
    CONTAINER_DATA_HOME,
    "/tmp",
    "/proc",
    "/run/crabit-mcp",
    "/etc/opencode",
)
SENSITIVE_READ_PATTERNS = ("*.env", "*.env.*")
SENSITIVE_READ_EXCEPTIONS = ("*.env.example",)
DEFAULT_DENY = {"action": "*", "resource": "*", "effect": "deny"}


def _documentation_grants():
    targets = set()
    boundaries = set()
    for _relative, target in REFERENCE_MOUNTS:
        targets.add(target)
        parent = target.rsplit("/", 1)[0]
        if parent:
            boundaries.add(parent + "/*")
        boundaries.add(target + "/*")
    return tuple(sorted(targets)), tuple(sorted(boundaries))


DOCUMENTATION_TARGETS, DOCUMENTATION_BOUNDARIES = _documentation_grants()


class RunnerError(RuntimeError):
    """A failure that should be reported to the caller without a traceback."""


def _policy_rule(action, resource, effect):
    return {"action": action, "resource": resource, "effect": effect}


def harden_policy(policy):
    """Limit file access to the draft and the read-only documentation mounts.

    OpenCode checks ``external_directory`` before ``read`` or ``edit``, and
    resolves internal resources relative to the Location while external
    resources stay absolute. In the pinned V2 wildcard matcher one ``*`` spans
    ``/``, so ``**`` is the recursive workspace grant and credential roots are
    appended last as explicit recursive denies.
    """
    if not isinstance(policy, dict) or not isinstance(policy.get("permissions"), list):
        raise RunnerError("The workshop policy has no permission list")
    rules = policy["permissions"]
    if not all(isinstance(rule, dict) for rule in rules):
        raise RunnerError("The workshop policy has an invalid permission rule")
    retained = [
        rule
        for rule in rules
        if rule.get("action") not in PATH_ACTIONS
        and rule.get("action") not in DENIED_ACTIONS
        and rule != DEFAULT_DENY
    ]
    if any(
        rule.get("action") == "*"
        and rule.get("resource") == "*"
        and rule.get("effect") == "allow"
        for rule in retained
    ):
        raise RunnerError("The workshop policy must not allow every action")
    retained.insert(0, dict(DEFAULT_DENY))

    granted = [
        _policy_rule("read", WORKSPACE_PATH, "allow"),
        _policy_rule("edit", WORKSPACE_PATH, "allow"),
    ]
    for boundary in DOCUMENTATION_BOUNDARIES:
        granted.append(_policy_rule("external_directory", boundary, "allow"))
    for target in DOCUMENTATION_TARGETS:
        granted.append(_policy_rule("read", target, "allow"))
        granted.append(_policy_rule("read", target + "/*", "allow"))

    denied = []
    for pattern in SENSITIVE_READ_PATTERNS:
        denied.append(_policy_rule("read", pattern, "deny"))
    for pattern in SENSITIVE_READ_EXCEPTIONS:
        denied.append(_policy_rule("read", pattern, "allow"))
    for action in PATH_ACTIONS:
        for root in SENSITIVE_PATH_ROOTS:
            for resource in (root, root.lstrip("/")):
                denied.append(_policy_rule(action, resource, "deny"))
                denied.append(_policy_rule(action, resource + "/*", "deny"))
    for action in ("read", "edit"):
        denied.append(_policy_rule(action, "..", "deny"))
        denied.append(_policy_rule(action, "../*", "deny"))
    denied.append(_policy_rule("edit", REFERENCE_ROOT, "deny"))
    denied.append(_policy_rule("edit", REFERENCE_ROOT + "/*", "deny"))
    # These tools stay denied even if a source policy tries to allow them.
    denied.extend(
        _policy_rule(action, "*", "deny") for action in sorted(DENIED_ACTIONS)
    )

    hardened = dict(policy)
    hardened["permissions"] = retained + granted + denied
    return hardened


def load_policy(path):
    try:
        policy = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RunnerError("The workshop's managed OpenCode policy is unreadable") from error
    return harden_policy(policy)


def developer_policy(policy):
    return {
        **policy,
        "permissions": [{"action": "*", "resource": "*", "effect": "allow"}],
    }


def offline_author_images():
    values = (
        os.environ.get(OFFLINE_AUTHOR_BASE_IMAGE_ENV, "").strip(),
        os.environ.get(OFFLINE_AUTHOR_IMAGE_ENV, "").strip(),
    )
    if not any(values):
        return None
    if not all(values):
        raise RunnerError(
            f"{OFFLINE_AUTHOR_BASE_IMAGE_ENV} and {OFFLINE_AUTHOR_IMAGE_ENV} "
            "must be set together for the offline workshop"
        )
    for name, value in zip(
        (OFFLINE_AUTHOR_BASE_IMAGE_ENV, OFFLINE_AUTHOR_IMAGE_ENV), values
    ):
        if not SHA256_ID.fullmatch(value):
            raise RunnerError(f"{name} must be a full sha256:<64 hex> image ID")
    return values


def require_local_image(docker, image, name):
    result = docker("image", "inspect", "--format", "{{.Id}}", image)
    if result.returncode:
        raise RunnerError(f"The offline workshop image {name} is not loaded")
    if result.stdout.strip() != image:
        raise RunnerError(
            f"The offline workshop image {name} does not match its pinned ID"
        )
    return image


def author_image(docker, recipe_root):
    files = ("author.Dockerfile", "author-entrypoint.sh")
    sources = {
        name: (recipe_root / name).read_bytes().replace(b"\r\n", b"\n") for name in files
    }
    fingerprint = hashlib.sha256(IMAGE_REF.encode("ascii"))
    for name, source in sources.items():
        fingerprint.update(name.encode("ascii") + b"\0")
        fingerprint.update(hashlib.sha256(source).digest())
    tag = "crabit-workshop-author:" + fingerprint.hexdigest()[:24]
    inspect = ("image", "inspect", "--format", "{{.Id}}", tag)
    result = docker(*inspect)
    if result.returncode:
        with tempfile.TemporaryDirectory(prefix="crabit-author-build-") as context:
            for name, source in sources.items():
                (Path(context) / name).write_bytes(source)
            _check(docker(
                "build", "--file", str(Path(context) / files[0]),
                "--build-arg", f"OPENCODE_BASE={IMAGE_REF}", "--tag", tag, context,
                timeout=AUTHOR_IMAGE_BUILD_TIMEOUT,
            ), "docker build (workshop author)")
        result = docker(*inspect)
    image_id = _check(result, "docker image inspect (workshop author)").stdout.strip()
    if not SHA256_ID.fullmatch(image_id):
        raise RunnerError("Docker did not return a workshop author image ID")
    return image_id


def write_policy(path, policy):
    path = Path(path)
    try:
        path.unlink(missing_ok=True)
        descriptor = os.open(
            str(path),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o644,
        )
    except OSError as error:
        raise RunnerError(f"Cannot write the workshop policy: {error}") from error
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(policy, handle, ensure_ascii=True, indent=2)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def _no_proxy_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


_OPENER = _no_proxy_opener()


def redact(text):
    """Remove credential-shaped fragments from diagnostics."""
    text = str(text)
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(r"\1[redacted]", text)
    return text


def url_host(host):
    """Return a host literal that is valid in an http URL (IPv6 bracketed)."""
    text = str(host)
    if ":" in text and not text.startswith("["):
        return f"[{text}]"
    return text


def http_json(url, *, method="GET", password=None, timeout=5.0, body=None):
    """Return (status, parsed JSON or None). Never logs the request."""
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    request = urllib.request.Request(url, method=method, data=data)
    request.add_header("Accept", "application/json")
    if body is not None:
        request.add_header("Content-Type", "application/json")
    if password is not None:
        token = base64.b64encode(f"{PASSWORD_USER}:{password}".encode("utf-8")).decode("ascii")
        request.add_header("Authorization", f"Basic {token}")
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            status = response.status
            body = response.read()
    except urllib.error.HTTPError as error:
        status = error.code
        body = error.read()
    except (urllib.error.URLError, OSError) as error:
        raise RunnerError(f"OpenCode is not reachable on the loopback port: {error}") from error
    try:
        value = json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        value = None
    return status, value


def bind_path(source, target, readonly):
    source = str(source.resolve())
    if any(character in source for character in ',\r\n"'):
        raise RunnerError("Docker bind paths cannot contain commas, quotes or newlines")
    argument = f"type=bind,src={source},dst={target}"
    if readonly:
        argument += ",readonly"
    return ["--mount", argument]


APP_REAL_RELATIVE = "firmware/stm32/Core/NanoUI/app_real"


def project_session(session):
    """Return ``(project_draft,)`` for a project session."""
    project = session / "project"
    if not (session / "stage.json").is_file():
        return None
    if not project.is_dir():
        raise RunnerError("Project session is missing its draft tree")
    if not (project / APP_REAL_RELATIVE / "app_clock.h").is_file():
        raise RunnerError("Project draft has no app_clock.h")
    return (project,)


def validate_draft(draft, repo_root):
    """The session must be one existing absolute directory outside the repository."""
    if not draft.is_absolute():
        raise RunnerError("Use an absolute draft path inside WSL")
    if any(character in str(draft) for character in ',\r\n"'):
        raise RunnerError("Draft path cannot contain commas, quotes or newlines")
    resolved = draft.resolve()
    if not resolved.is_dir():
        raise RunnerError(f"Draft is not an existing directory: {resolved}")
    if resolved == Path(resolved.anchor):
        raise RunnerError("Refusing to use a filesystem root as the draft")
    if resolved == repo_root or resolved in repo_root.parents or repo_root in resolved.parents:
        raise RunnerError("Refusing to use the repository, an ancestor, or a path inside it")
    if project_session(resolved) is not None:
        # The draft must be writable by the unprivileged workshop user.
        container_user(project_session(resolved)[0])
    return resolved


def _is_linked(info):
    """Recognise symbolic links, Windows reparse points and junctions."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & REPARSE_POINT
    )


def reject_linked_draft(root):
    """Refuse a draft tree containing links or reparse points.

    The managed policy is lexical, so a link inside the writable draft could
    otherwise redirect a path that looks like ``/workspace/...`` outside the
    workspace. This is defense in depth, not an OS sandbox. The scan uses
    ``lstat`` and never descends through a link.
    """
    root = Path(root)
    try:
        root_info = root.lstat()
    except OSError as error:
        raise RunnerError(f"Draft cannot be read: {error}") from error
    if _is_linked(root_info):
        raise RunnerError("Draft must not be a link or reparse point")
    stack = [(root, ".")]
    while stack:
        current, relative = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    child_relative = (
                        entry.name if relative == "." else f"{relative}/{entry.name}"
                    )
                    try:
                        child = entry.stat(follow_symlinks=False)
                    except OSError as error:
                        raise RunnerError(
                            f"Draft entry cannot be read: {child_relative} ({error})"
                        ) from error
                    if _is_linked(child):
                        raise RunnerError(
                            "Draft contains a link or reparse point: "
                            f"{child_relative}"
                        )
                    if stat.S_ISDIR(child.st_mode):
                        stack.append((Path(entry.path), child_relative))
        except OSError as error:
            raise RunnerError(
                f"Draft directory cannot be read: {relative} ({error})"
            ) from error


def container_user(draft):
    """Pick a non-root UID that can write the draft.

    DrvFS drafts created under %LOCALAPPDATA% are world-writable and use the
    fixed 10001 identity.  A WSL-native draft is normally owned by the calling
    user; reuse that non-root UID instead of weakening its permissions.
    """
    info = draft.stat()
    if info.st_mode & stat.S_IWOTH:
        return CONTAINER_UID
    if info.st_uid == 0:
        raise RunnerError("Draft is root-owned and not writable by a non-root workshop user")
    if not info.st_mode & stat.S_IWUSR:
        raise RunnerError(
            "Draft is not writable by its owner. A project session staged "
            "before whole-draft editing is read-only; open a new workshop "
            "window to get a writable project draft."
        )
    return f"{info.st_uid}:{info.st_gid}"


def data_volume_name():
    """Return the explicit Docker volume name that holds provider accounts.

    ``CRABIT_WORKSHOP_OPENCODE_VOLUME`` is a Docker volume name, never a host
    path. A path or drive prefix is rejected instead of being reinterpreted.
    """
    override = os.environ.get(DATA_VOLUME_ENV, "").strip()
    name = override or DATA_VOLUME_PREFIX
    if not VOLUME_NAME.fullmatch(name):
        raise RunnerError(
            f"{DATA_VOLUME_ENV} must be a Docker volume name, not a host path"
        )
    return name


def lease_container_name(volume):
    """Return the stable lease container name for one account volume."""
    digest = hashlib.sha256(volume.encode("utf-8")).hexdigest()[:16]
    return LEASE_NAME_PREFIX + digest


def container_user_ids(user):
    """Split a validated ``uid:gid`` string for a fixed shell command."""
    if not UID_GID.fullmatch(str(user)):
        raise RunnerError("The workshop container user must be numeric uid:gid")
    return str(user).split(":", 1)


def _docker_detail(result):
    detail = (result.stderr or result.stdout or "").strip().splitlines()
    return detail[-1] if detail else f"exit {result.returncode}"


def ensure_data_volume(docker, volume):
    """Create or verify the workshop-owned Docker named volume.

    A volume with the expected name but foreign or missing labels is refused.
    It is never deleted here: only an explicit user action resets the account
    store.
    """
    if not VOLUME_NAME.fullmatch(str(volume)):
        raise RunnerError("Invalid OpenCode account volume name")
    expected = {
        DATA_VOLUME_LABEL: DATA_VOLUME_LABEL_VALUE,
        DATA_VOLUME_SCOPE_LABEL: DATA_VOLUME_SCOPE_VALUE,
    }
    result = docker(
        "volume",
        "inspect",
        "--format",
        "{{json .Labels}}",
        volume,
        timeout=DOCKER_QUERY_TIMEOUT,
    )
    if result.returncode:
        detail = _docker_detail(result).lower()
        if "no such" not in detail and "not found" not in detail:
            raise RunnerError(
                redact(f"docker volume inspect failed: {_docker_detail(result)}")
            )
        labels = [
            argument
            for key, value in expected.items()
            for argument in ("--label", f"{key}={value}")
        ]
        _check(
            docker(
                "volume",
                "create",
                *labels,
                volume,
                timeout=DOCKER_QUERY_TIMEOUT,
            ),
            "docker volume create",
        )
        result = _check(
            docker(
                "volume",
                "inspect",
                "--format",
                "{{json .Labels}}",
                volume,
                timeout=DOCKER_QUERY_TIMEOUT,
            ),
            "docker volume inspect",
        )
    try:
        found = json.loads(result.stdout or "null")
    except json.JSONDecodeError as error:
        raise RunnerError("docker returned invalid volume labels") from error
    if not isinstance(found, dict):
        found = {}
    for key, value in expected.items():
        if found.get(key) != value:
            raise RunnerError(
                f"Refusing to reuse Docker volume {volume!r}: it is not owned "
                "by the Crabit SDK workshop"
            )
    return volume


INIT_VOLUME_SCRIPT = 'set -eu; test -d "$3"; chown -R "$1:$2" "$3"; chmod 0700 "$3"'
PROBE_VOLUME_SCRIPT = 'set -eu; test -d "$1"; test -w "$1"'
LEASE_SCRIPT = "while :; do sleep 3600; done"


def _one_shot_container(
    docker, volume, user, *, name, script, arguments, root, image=IMAGE_REF
):
    command = [
        "run",
        "--rm",
        "--pull=never",
        "--network",
        "none",
        "--read-only",
        "--log-driver",
        "none",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "64",
        "--memory",
        "128m",
        "--user",
        "0:0" if root else user,
    ]
    if root:
        # The fixed script only needs to change ownership and mode. It never
        # runs arbitrary commands or reads account contents.
        command += ["--cap-add", "CHOWN", "--cap-add", "DAC_OVERRIDE", "--cap-add", "FOWNER"]
    command += [
        "--entrypoint",
        "/bin/sh",
        "--mount",
        f"type=volume,src={volume},dst={CONTAINER_DATA_HOME}",
        image,
        "-c",
        script,
        "crabit-volume-init",
        *arguments,
    ]
    return _check(docker(*command, timeout=DOCKER_TIMEOUT), name)


def initialize_data_volume(docker, volume, user, image=IMAGE_REF):
    """Give the non-root workshop user ownership of the account volume."""
    uid, gid = container_user_ids(user)
    return _one_shot_container(
        docker,
        volume,
        user,
        name="docker run (volume init)",
        script=INIT_VOLUME_SCRIPT,
        arguments=(uid, gid, CONTAINER_DATA_HOME),
        root=True,
        image=image,
    )


def verify_data_volume(docker, volume, user, image=IMAGE_REF):
    """Prove the non-root workshop user can write the account volume."""
    return _one_shot_container(
        docker,
        volume,
        user,
        name="docker run (volume check)",
        script=PROBE_VOLUME_SCRIPT,
        arguments=(CONTAINER_DATA_HOME,),
        root=False,
        image=image,
    )


def _lease_state(docker, name, *, cancellable=True):
    """Return ``(running, volume, owner)`` or None when the lease is absent."""
    result = docker(
        "container",
        "inspect",
        "--format",
        (
            "{{.State.Running}}|"
            f'{{{{index .Config.Labels "{LEASE_VOLUME_LABEL}"}}}}|'
            f'{{{{index .Config.Labels "{LEASE_OWNER_LABEL}"}}}}'
        ),
        name,
        timeout=DOCKER_QUERY_TIMEOUT,
        _cancellable=cancellable,
    )
    if result.returncode:
        detail = _docker_detail(result).lower()
        if "no such" in detail or "not found" in detail:
            return None
        raise RunnerError(
            redact(f"docker container inspect failed: {_docker_detail(result)}")
        )
    parts = (result.stdout.strip().split("|") + ["", "", ""])[:3]
    return parts[0] == "true", parts[1], parts[2]


def live_volume_containers(docker, volume):
    """Return running containers labelled with one workshop account volume."""
    result = _check(
        docker(
            "ps",
            "--filter",
            f"label={CONTAINER_VOLUME_LABEL}={volume}",
            "--format",
            "{{.Names}}",
            timeout=DOCKER_QUERY_TIMEOUT,
        ),
        "docker ps",
    )
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def build_run_command(
    draft,
    *,
    name,
    host_port,
    password_file,
    repo_root,
    user,
    data_volume=None,
    host="127.0.0.1",
    config=None,
    instructions_path=None,
    mailbox=None,
    relay_script=None,
    development_image=None,
    base_image=None,
):
    """Build the fixed docker run command. The password is not in argv."""
    if data_volume is None:
        data_volume = data_volume_name()
    if not VOLUME_NAME.fullmatch(str(data_volume)):
        raise RunnerError("Invalid OpenCode account volume name")
    if development_image is not None:
        if (
            not SHA256_ID.fullmatch(development_image)
            or mailbox is None
            or not ipaddress.ip_address(host).is_loopback
            or config is None
            or instructions_path != repo_root / "sdk/workshop/lan_author_instructions.md"
        ):
            raise RunnerError("Development permissions require the scoped authoring channel")
    if base_image is not None and not SHA256_ID.fullmatch(base_image):
        raise RunnerError("The offline workshop base image must be a full image ID")
    image = development_image or base_image or IMAGE_REF
    local_image = development_image is not None or base_image is not None
    command = [
        "docker",
        "run",
        "--detach",
        "--name",
        name,
        "--pull=never" if local_image else "--pull=missing",
        "--label",
        f"crabit.sdk-workshop.opencode={VERSION}",
        "--label",
        f"{CONTAINER_VOLUME_LABEL}={data_volume}",
        # No credential can land in the Docker log: this session has no log.
        "--log-driver",
        "none",
    ]
    if development_image is None:
        command += [
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "512",
            "--memory",
            "2g",
        ]
    command += [
        "--user",
        "0:0" if development_image else user,
        "--workdir",
        "/workspace",
        "--hostname",
        "crabit-sdk-workshop",
        "--env",
        f"HOME={CONTAINER_HOME}",
        # Provider accounts live in OpenCode's data database. Keep it on the
        # workshop's own named volume instead of the per-container tmpfs.
        "--env",
        f"XDG_DATA_HOME={CONTAINER_DATA_HOME}",
        "--env",
        f"CRABIT_SDK_DOCS={REFERENCE_ROOT}",
        # The server's default global config path is $HOME/.config/opencode,
        # which the unprivileged user cannot create under the read-only root
        # plus /tmp tmpfs. Read the managed document from its explicit path.
        "--env",
        f"OPENCODE_CONFIG={AUTHOR_CONFIG_TEMPLATE if development_image else MANAGED_CONFIG}",
        "--env-file",
        str(password_file),
    ]
    if development_image is None:
        command += [
            "--env", "OPENCODE_DISABLE_PROJECT_CONFIG=1",
            "--tmpfs", "/tmp:rw,size=1g,mode=1777",
        ]
    command += [
        "--publish",
        f"{host}:{host_port}:{CONTAINER_PORT}",
    ]
    session = project_session(draft)
    if session is None:
        command += bind_path(draft, "/workspace", readonly=False)
    else:
        # The whole project draft is writable at its real repository paths.
        command += bind_path(session[0], "/workspace", readonly=False)
    # Only OpenCode's data volume is persistent. It contains the user's
    # provider accounts, so it is a dedicated workshop volume rather than the
    # draft, the repository or the shared LAN stage.
    command += [
        "--mount",
        f"type=volume,src={data_volume},dst={CONTAINER_DATA_HOME}",
    ]
    managed_policy = repo_root / "sdk/workshop/author_policy.json"
    if not managed_policy.is_file():
        raise RunnerError("The workshop's managed OpenCode policy is missing")
    instructions = (
        repo_root / "sdk/workshop/author_instructions.md"
        if instructions_path is None
        else Path(instructions_path)
    )
    if not instructions.is_file():
        raise RunnerError("The workshop's managed instructions are missing")
    if config is None:
        generated = Path(password_file).parent / (Path(password_file).name + ".opencode.json")
        config = write_policy(generated, load_policy(managed_policy))
    elif not Path(config).is_file():
        raise RunnerError("The workshop's session configuration is missing")
    config_target = AUTHOR_CONFIG_TEMPLATE if development_image else MANAGED_CONFIG
    command += bind_path(Path(config), config_target, readonly=True)
    command += bind_path(instructions, "/etc/opencode/crabit-workshop.md", readonly=True)
    if mailbox is not None:
        if relay_script is None or not Path(relay_script).is_file():
            raise RunnerError("The workshop MCP relay script is missing")
        command += bind_path(Path(relay_script), "/opt/crabit/workshop_mcp.sh", readonly=True)
        command += bind_path(mailbox.root, "/run/crabit-mcp", readonly=True)
        command += bind_path(mailbox.inbox, "/run/crabit-mcp/in", readonly=False)
        command += bind_path(mailbox.outbox, "/run/crabit-mcp/out", readonly=True)
    for relative, target in REFERENCE_MOUNTS:
        source = repo_root / relative
        if source.exists():
            command += bind_path(source, target, readonly=True)
    if development_image is not None:
        for relative in AUTHOR_PREVIEW_REFERENCES:
            command += bind_path(repo_root / relative, f"/opt/crabit/{relative}", readonly=True)
    command.append(image)
    if development_image is not None:
        command.extend(container_user_ids(user))
    command += [
        "serve",
        "--hostname",
        "0.0.0.0",
        "--port",
        str(CONTAINER_PORT),
    ]
    return command


def parse_freeze_command(payload, draft, repo_root):
    """Validate a freeze request against the session-owned output layout.

    The Flutter workshop keeps one session directory with ``draft/`` and one
    ``version-*/snapshot`` output per frozen candidate.  A destination outside
    a sibling output directory is rejected instead of trusting an arbitrary
    host path.
    """
    snapshot = payload.get("snapshot")
    sdk_image_id = payload.get("sdk_image_id")
    if not isinstance(snapshot, str) or not os.path.isabs(snapshot):
        raise RunnerError("freeze needs an absolute WSL snapshot path")
    if any(character in snapshot for character in ',\r\n"'):
        raise RunnerError("Snapshot path cannot contain commas, quotes or newlines")
    if not isinstance(sdk_image_id, str) or not SHA256_ID.fullmatch(sdk_image_id):
        raise RunnerError("freeze needs the full local SDK image ID (sha256:...)")
    draft = draft.resolve()
    destination = Path(snapshot)
    if destination.name != "snapshot":
        raise RunnerError("Snapshot path must end in /snapshot")
    parent = destination.parent.resolve()
    project = (draft / "stage.json").is_file()
    session_root = draft if project else draft.parent
    if session_root == Path(session_root.anchor):
        raise RunnerError("Refusing a draft at the filesystem root")
    if session_root == repo_root or repo_root in session_root.parents:
        raise RunnerError("Snapshot output must stay outside the repository")
    if parent.parent != session_root or not parent.name.startswith("version-"):
        raise RunnerError("Snapshot must be in a version-* output directory of the session")
    if not project and parent == draft:
        raise RunnerError("Snapshot must be in a version-* output sibling of the draft")
    if not parent.is_dir():
        raise RunnerError("Snapshot output directory does not exist")
    destination = parent / "snapshot"
    if destination.exists() or destination.is_symlink():
        raise RunnerError("Snapshot path already exists; use a fresh directory")
    return destination, sdk_image_id


def _run_json(command, *, cwd, timeout):
    try:
        result = subprocess.run(
            command,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        raise RunnerError("Freeze timed out; the snapshot is incomplete") from error
    if result.returncode:
        detail = (result.stderr or result.stdout).strip().splitlines()
        message = detail[-1] if detail else "no diagnostic"
        raise RunnerError(redact(f"Freeze failed: {message}"))
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        raise RunnerError("Freeze produced no receipt")
    try:
        value = json.loads(lines[-1])
    except json.JSONDecodeError as error:
        raise RunnerError("Freeze receipt is not JSON") from error
    return value


def freeze_snapshot(draft, snapshot, sdk_image_id, *, repo_root, timeout=30.0):
    """Freeze the draft while the container is paused and validate the receipt.

    There is no fallback to the baseline ``local_app.py`` freeze: that path
    does not apply the workshop's flat-file policy and must not be reachable
    when the workshop helper is missing or broken.
    """
    workspace = WORKSPACE_SCRIPT
    if not workspace.is_file():
        raise RunnerError("Workshop workspace.py is missing; refusing to freeze")
    session = project_session(draft)
    command = [sys.executable, "-B", str(workspace)]
    if session is None:
        command += ["freeze", str(draft), str(snapshot), sdk_image_id]
    else:
        command += ["project-freeze", str(draft), str(snapshot), sdk_image_id]
    receipt = _run_json(command, cwd=repo_root, timeout=timeout)
    if not isinstance(receipt, dict):
        raise RunnerError("Freeze receipt is not an object")
    if receipt.get("ok") is not True:
        raise RunnerError(redact(str(receipt.get("error") or "Freeze failed")))
    app_sha256 = receipt.get("app_sha256")
    if not isinstance(app_sha256, str) or not APP_SHA256.fullmatch(app_sha256):
        raise RunnerError("Freeze receipt has no valid app_sha256")
    if receipt.get("sdk_image_id") != sdk_image_id:
        raise RunnerError("Freeze receipt does not match the requested SDK image")
    return {"app_sha256": app_sha256, "sdk_image_id": sdk_image_id}


def _emit(value):
    print(json.dumps(value, ensure_ascii=True), flush=True)


def _check(response, name):
    if response.returncode:
        detail = (response.stderr or response.stdout or "").strip().splitlines()
        message = detail[-1] if detail else f"exit {response.returncode}"
        raise RunnerError(redact(f"{name} failed: {message}"))
    return response


class Session:
    """One OpenCode container plus its API published on one host address."""

    def __init__(
        self,
        draft,
        host_port=0,
        *,
        host="127.0.0.1",
        docker=None,
        http=None,
        runtime=None,
        data_volume=None,
        tools=True,
        proposal=None,
        author_tool=None,
    ):
        self.draft = draft
        self.host_port = host_port
        self.host = host
        self.tools = bool(tools)
        if proposal is not None and not callable(proposal):
            raise RunnerError("The scoped proposal callback must be callable")
        if author_tool is not None and (proposal is None or not callable(author_tool)):
            raise RunnerError("Scoped author tools require a proposal channel")
        if self.tools and proposal is not None:
            raise RunnerError("A session cannot expose full tools and a scoped proposal")
        self.proposal = proposal
        self.author_tool = author_tool
        self.proposal_server = None
        self.repo_root = Path(__file__).resolve().parents[2]
        self.name = f"crabit-sdk-workshop-{secrets.token_hex(4)}"
        self.project = project_session(draft)
        self.user = container_user(
            draft if self.project is None else self.project[0]
        )
        self.password = secrets.token_urlsafe(32)
        self._docker = docker or self._run_docker
        self._http = http or http_json
        self._runtime = runtime or Path(tempfile.mkdtemp(prefix="crabit-opencode-"))
        self._runtime.chmod(0o700)
        if data_volume is None:
            self.data_volume = data_volume_name()
        elif VOLUME_NAME.fullmatch(str(data_volume)):
            self.data_volume = str(data_volume)
        else:
            raise RunnerError(
                "The OpenCode account volume must be a Docker volume name, "
                "not a host path"
            )
        self._lease_token = secrets.token_hex(16)
        self._lease_held = False
        self.port = None
        self.url = None
        self.paused = False
        self.closed = False
        self.mailbox = None
        self.relay = None
        self.dispatch = None
        self._emit_lock = threading.Lock()
        self._cancel = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._container_created = False
        self._run_attempted = False
        self._local_closed = False

    def emit(self, value):
        with self._emit_lock:
            _emit(value)

    def _write_config(self, policy):
        return write_policy(self._runtime / "opencode.json", policy)

    def _add_mailbox_server(self, policy):
        servers = policy.setdefault("mcp", {}).setdefault("servers", {})
        servers["crabit-app-workshop"] = {
            "type": "local",
            "command": ["/bin/sh", "/opt/crabit/workshop_mcp.sh"],
            "codemode": False,
            "environment": self.mailbox.environment(container_path="/run/crabit-mcp"),
            "timeout": {"startup": 20000, "catalog": 20000, "execution": 400000},
        }

    def _start_tools(self):
        """Serve the narrow MCP tool channel that Flutter fulfils."""
        self.dispatch = ToolDispatch(self.emit)
        server = WorkshopMcp(self.dispatch)
        self.mailbox = create_mailbox(self._runtime / "mailbox")
        self.relay = MailboxRelay(self.mailbox, server).start()
        policy = load_policy(self.repo_root / "sdk/workshop/author_policy.json")
        self._add_mailbox_server(policy)
        return self._write_config(policy)

    def _start_proposal(self):
        """Expose only the bounded phone-write proposal tool to LAN chat.

        The dispatcher is handled in this backend process, not sent to Flutter
        and not given the full preview/build/publish/flash catalog.
        """
        if self.proposal is None:
            raise RunnerError("The scoped proposal callback is missing")

        tools = PROPOSAL_TOOLS if self.author_tool is None else LAN_AUTHOR_TOOLS
        allowed = tuple(tool["name"] for tool in tools)

        def dispatch(name, arguments, session_id=None):
            if name not in allowed:
                raise ValueError("Unknown workshop tool")
            if name == PROPOSAL_TOOL_NAMES[0]:
                text = (
                    self.proposal(arguments, session_id=session_id)
                    if self.author_tool is not None
                    else self.proposal(arguments)
                )
            else:
                text = self.author_tool(name, arguments, session_id=session_id)
            if name == "render_ui":
                return text
            if not isinstance(text, str) or not text.strip():
                raise ValueError("The workshop tool returned no message")
            return [{"type": "text", "text": text}]

        server = WorkshopMcp(
            dispatch,
            tools=tools,
            allowed_tools=allowed,
            dispatch_with_session=dispatch if self.author_tool is not None else None,
            instructions=(
                PROPOSAL_INSTRUCTIONS if self.author_tool is None
                else SHARED_AUTHOR_INSTRUCTIONS
            ),
        )
        self.proposal_server = server
        self.mailbox = create_mailbox(self._runtime / "mailbox")
        self.relay = MailboxRelay(self.mailbox, server).start()
        policy = load_policy(self.repo_root / "sdk/workshop/lan_chat_policy.json")
        if self.author_tool is not None:
            policy = developer_policy(policy)
        self._add_mailbox_server(policy)
        return self._write_config(policy)

    def redact(self, text):
        return redact(text).replace(self.password, "[redacted]")

    def cancel(self):
        """Ask the current start/readiness work to stop at the next bound."""
        self._cancel.set()

    def _check_cancel(self):
        if self._cancel.is_set() or self.closed:
            raise RunnerError("OpenCode session was cancelled")

    def _run_docker(self, *args, **kwargs):
        timeout = kwargs.pop("timeout", DOCKER_TIMEOUT)
        cancellable = kwargs.pop("_cancellable", True)
        try:
            process = subprocess.Popen(
                ["docker", *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                **kwargs,
            )
        except OSError as error:
            raise RunnerError(redact(f"docker is not available: {error}")) from error
        deadline = time.monotonic() + timeout
        try:
            while True:
                if cancellable and self._cancel.is_set():
                    self._terminate_docker(process)
                    raise RunnerError("OpenCode session was cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._terminate_docker(process)
                    raise RunnerError(
                        redact(f"docker {args[0] if args else 'command'} timed out")
                    )
                try:
                    stdout, stderr = process.communicate(
                        timeout=min(DOCKER_POLL, remaining)
                    )
                    return SimpleNamespace(
                        returncode=process.returncode,
                        stdout=stdout or "",
                        stderr=stderr or "",
                    )
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                self._terminate_docker(process)

    @staticmethod
    def _terminate_docker(process):
        process.terminate()
        try:
            process.communicate(timeout=2.0)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()

    def _remove_own_partial_lease(self, name):
        """Remove a partial lease only when both labels match this session.

        Inspect, remove and recheck are non-cancellable so a cancelled or
        timed-out start can still release its own partial container. A foreign
        container and the volume are never removed.
        """
        try:
            state = _lease_state(self._docker, name, cancellable=False)
            if state is None:
                return "absent", None
            _running, lease_volume, owner = state
            if lease_volume != self.data_volume or owner != self._lease_token:
                return "foreign", None
            _check(
                self._docker(
                    "rm",
                    "--force",
                    name,
                    _cancellable=False,
                    timeout=DOCKER_QUERY_TIMEOUT,
                ),
                "docker rm (partial lease)",
            )
            if _lease_state(self._docker, name, cancellable=False) is not None:
                return "error", "the partial lease is still present"
        except RunnerError as error:
            return "error", self.redact(str(error))
        return "removed", None

    def _acquire_lease(self, image=IMAGE_REF):
        """Take the Docker-layer lease that excludes a second owner.

        The fixed container name is atomic per Docker daemon. Contexts that
        alias the same daemon share that namespace, so another context cannot
        bypass the lease. There is no host lock: a crashed host process cannot
        make a live lease or container disappear.
        """
        name = lease_container_name(self.data_volume)
        state = _lease_state(self._docker, name)
        if state is not None:
            running, lease_volume, owner = state
            if lease_volume != self.data_volume or not owner:
                raise RunnerError(
                    "A container with the fixed OpenCode account-volume lease "
                    "name exists without this workshop's ownership labels; "
                    "refusing to touch it"
                )
            if running:
                raise RunnerError(
                    "The OpenCode account-volume lease is already held; "
                    "another owner or a crashed host may still be active"
                )
            raise RunnerError(
                "A stopped OpenCode account-volume lease is present; refusing "
                "to delete it automatically. Verify that no workshop container "
                "is live, remove only that labelled lease, then retry"
            )
        live = live_volume_containers(self._docker, self.data_volume)
        if live:
            raise RunnerError(
                "A live workshop container still uses the OpenCode account "
                "volume; stop that workshop before starting another owner"
            )
        try:
            result = self._docker(
                "run",
                "--detach",
                "--pull=never",
                "--name",
                name,
                "--network",
                "none",
                "--read-only",
                "--log-driver",
                "none",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--pids-limit",
                "16",
                "--memory",
                "64m",
                "--user",
                self.user,
                "--label",
                f"{LEASE_VOLUME_LABEL}={self.data_volume}",
                "--label",
                f"{LEASE_OWNER_LABEL}={self._lease_token}",
                "--mount",
                f"type=volume,src={self.data_volume},dst={CONTAINER_DATA_HOME},readonly",
                "--entrypoint",
                "/bin/sh",
                image,
                "-c",
                LEASE_SCRIPT,
                timeout=DOCKER_TIMEOUT,
            )
        except BaseException:
            try:
                self._remove_own_partial_lease(name)
            except BaseException:
                pass
            raise
        if result.returncode:
            outcome, detail = self._remove_own_partial_lease(name)
            if outcome == "foreign":
                raise RunnerError(
                    "The OpenCode account-volume lease appeared while starting; "
                    "another owner may be active"
                )
            message = redact(
                f"docker run (lease) failed: {_docker_detail(result)}"
            )
            if outcome == "error":
                message = f"{message}; cannot release the partial lease: {detail}"
            raise RunnerError(message)
        self._lease_held = True

    def _release_lease(self):
        """Remove only this session's lease; never a foreign container."""
        if not self._lease_held:
            return {"ok": True}
        name = lease_container_name(self.data_volume)
        try:
            state = _lease_state(self._docker, name, cancellable=False)
            if state is None:
                self._lease_held = False
                return {"ok": True}
            _running, lease_volume, owner = state
            if lease_volume != self.data_volume or owner != self._lease_token:
                return {
                    "ok": False,
                    "error": "Refusing to remove a lease container that is not ours",
                }
            _check(
                self._docker(
                    "rm",
                    "--force",
                    name,
                    _cancellable=False,
                    timeout=DOCKER_QUERY_TIMEOUT,
                ),
                "docker rm (lease)",
            )
            if _lease_state(self._docker, name, cancellable=False) is not None:
                return {
                    "ok": False,
                    "error": "The OpenCode account-volume lease is still present",
                }
        except RunnerError as error:
            return {"ok": False, "error": self.redact(str(error))}
        self._lease_held = False
        return {"ok": True}

    def start(self):
        self._check_cancel()
        offline_images = offline_author_images()
        mounted = self.project[0] if self.project is not None else self.draft
        reject_linked_draft(mounted)
        self._check_cancel()
        _check(self._docker("version", "--format", "{{.Server.Version}}"), "docker")
        self._check_cancel()
        if offline_images is None:
            base_image = IMAGE_REF
            image = self._docker("image", "inspect", "--format", "{{.Id}}", IMAGE_REF)
            if image.returncode:
                _check(
                    self._docker("pull", IMAGE_REF, timeout=DOCKER_PULL_TIMEOUT),
                    "docker pull",
                )
        else:
            base_image, cached_author_image = offline_images
            require_local_image(
                self._docker, base_image, OFFLINE_AUTHOR_BASE_IMAGE_ENV
            )
            require_local_image(
                self._docker, cached_author_image, OFFLINE_AUTHOR_IMAGE_ENV
            )
        self._check_cancel()
        password_file = self._runtime / "password.env"
        descriptor = os.open(str(password_file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        run_attempted = False
        lease_acquired = False
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(f"OPENCODE_PASSWORD={self.password}\n")
            if self.tools:
                config = self._start_tools()
                instructions = None
            elif self.proposal is not None:
                config = self._start_proposal()
                instructions = self.repo_root / "sdk/workshop" / (
                    "lan_author_instructions.md" if self.author_tool is not None
                    else "lan_chat_instructions.md"
                )
            else:
                config = None
                instructions = None
            development_image = None
            if self.author_tool is not None and not self.tools and self.proposal is not None:
                if offline_images is None:
                    development_image = author_image(
                        self._docker, self.repo_root / "sdk/workshop"
                    )
                else:
                    development_image = cached_author_image
            ensure_data_volume(self._docker, self.data_volume)
            self._acquire_lease(base_image)
            lease_acquired = True
            initialize_data_volume(
                self._docker, self.data_volume, self.user, image=base_image
            )
            verify_data_volume(
                self._docker, self.data_volume, self.user, image=base_image
            )
            command = build_run_command(
                self.draft,
                name=self.name,
                host_port=self.host_port,
                host=self.host,
                password_file=password_file,
                repo_root=self.repo_root,
                user=self.user,
                data_volume=self.data_volume,
                config=config,
                instructions_path=instructions,
                mailbox=self.mailbox,
                relay_script=self.repo_root / "sdk/workshop/workshop_mcp.sh",
                development_image=development_image,
                base_image=None if offline_images is None else base_image,
            )
            with self._lifecycle_lock:
                self._check_cancel()
                run_attempted = True
                self._run_attempted = True
                _check(self._docker(*command[1:]), "docker run")
                self._container_created = True
            self._check_cancel()
            self.port = self._published_port()
            self.url = f"http://{url_host(self.host)}:{self.port}/"
            self._wait_ready()
            self._check_cancel()
            return self._ready_payload()
        except BaseException as error:
            if run_attempted:
                cleanup = self._cleanup_container()
                if not cleanup["ok"]:
                    # Keep the lease while a container of ours may still be
                    # alive; a later close can finish the cleanup.
                    if isinstance(error, RunnerError):
                        raise RunnerError(
                            self.redact(
                                f"{error}; cleanup failed: {cleanup['error']}"
                            )
                        ) from error
                    raise
            if lease_acquired:
                release = self._release_lease()
                if not release["ok"] and isinstance(error, RunnerError):
                    raise RunnerError(
                        self.redact(f"{error}; {release['error']}")
                    ) from error
            raise
        finally:
            password_file.unlink(missing_ok=True)

    @staticmethod
    def _normalise_address(text):
        try:
            address = ipaddress.ip_address(str(text).strip("[]"))
        except ValueError:
            return None
        mapped = getattr(address, "ipv4_mapped", None)
        return mapped if mapped is not None else address

    def _published_port(self):
        result = _check(
            self._docker(
                "port",
                self.name,
                f"{CONTAINER_PORT}/tcp",
                timeout=DOCKER_QUERY_TIMEOUT,
            ),
            "docker port",
        )
        lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if len(lines) != 1:
            raise RunnerError(
                "docker must report exactly one published mapping for the OpenCode port"
            )
        match = PUBLISHED_PORT.fullmatch(lines[0])
        if match is None:
            raise RunnerError("docker reported an invalid published port mapping")
        actual = self._normalise_address(match.group(1))
        expected = self._normalise_address(self.host)
        if actual is None or expected is None:
            raise RunnerError("docker published the OpenCode port on an invalid address")
        if actual != expected:
            raise RunnerError(
                "docker published the OpenCode port on a different or wildcard address"
            )
        port = int(match.group(2))
        if not 1 <= port <= 65535:
            raise RunnerError("docker reported an invalid OpenCode port")
        if self.host_port and port != self.host_port:
            raise RunnerError("docker reported a different requested OpenCode port")
        return port

    def _wait_ready(self):
        deadline = time.monotonic() + READY_TIMEOUT
        while time.monotonic() < deadline:
            self._check_cancel()
            try:
                status, _ = self._http(f"{self.url}api/info", timeout=2.0)
            except RunnerError:
                status = 0
            self._check_cancel()
            if status == 401:
                # Authentication is actually enforced for API clients.
                status, _ = self._http(f"{self.url}api/session/active", timeout=2.0)
                if status != 401:
                    raise RunnerError("OpenCode accepted an unauthenticated session request")
                return
            if status == 200:
                raise RunnerError("OpenCode exposed its API without authentication")
            running = self._docker("inspect", "--format", "{{.State.Running}}", self.name)
            if running.stdout.strip() != "true":
                raise RunnerError("OpenCode container exited before becoming ready")
            time.sleep(0.5)
        raise RunnerError("OpenCode did not become ready on the loopback port")

    def _ready_payload(self):
        code, expires_in = self._new_pair_code()
        pair_url = f"{self.url}auth/connect/{urllib.parse.quote(code)}"
        return {
            "url": self.url,
            "pair_url": pair_url,
            "port": self.port,
            "expires_in": expires_in,
            "version": VERSION,
            "container": self.name,
            "docs_root": REFERENCE_ROOT,
        }

    def _new_pair_code(self):
        status, value = self._http(
            f"{self.url}api/pair", method="POST", password=self.password, timeout=10.0
        )
        if status != 200 or not isinstance(value, dict) or not isinstance(value.get("code"), str):
            raise RunnerError("OpenCode did not issue a pairing link")
        expires_in = value.get("expires_in")
        return value["code"], expires_in if isinstance(expires_in, int) else None

    def new_pair_url(self):
        if self.paused:
            raise RunnerError("OpenCode is paused")
        code, expires_in = self._new_pair_code()
        return {
            "ok": True,
            "pair_url": f"{self.url}auth/connect/{urllib.parse.quote(code)}",
            "expires_in": expires_in,
        }

    def _active_sessions(self):
        status, value = self._http(
            f"{self.url}api/session/active", password=self.password, timeout=5.0
        )
        if status != 200 or not isinstance(value, dict):
            raise RunnerError("Cannot read the OpenCode session state")
        data = value.get("data")
        if not isinstance(data, dict):
            raise RunnerError("Unexpected OpenCode session state")
        return len(data)

    def is_idle(self):
        """Two consecutive idle readings reduce the chance of pausing mid-run."""
        for attempt in range(IDLE_ATTEMPTS):
            if self._active_sessions():
                return False
            if attempt + 1 < IDLE_ATTEMPTS:
                time.sleep(IDLE_GAP)
        return True

    def freeze(self, snapshot, sdk_image_id, *, from_tool=False):
        if from_tool:
            # The request came from the model's own tool call, so this session
            # cannot be paused without deadlocking it. The dispatcher is
            # single-flight and the freeze re-hashes the source around the
            # copy, so a concurrent edit fails closed instead of mixing.
            try:
                return {"ok": True, **freeze_snapshot(
                    self.draft, snapshot, sdk_image_id, repo_root=self.repo_root
                )}
            except (RunnerError, OSError) as error:
                return {"ok": False, "error": self.redact(str(error))}
        if self.paused:
            return {"ok": False, "error": "OpenCode is already paused"}
        try:
            idle = self.is_idle()
        except RunnerError as error:
            return {"ok": False, "error": self.redact(str(error))}
        if not idle:
            return {"ok": False, "error": "OpenCode session is busy; wait for idle before freezing"}
        try:
            pause = self._docker("pause", self.name)
        except RunnerError as error:
            return {"ok": False, "error": self.redact(str(error))}
        if pause.returncode:
            return {"ok": False, "error": "Cannot pause the OpenCode container"}
        self.paused = True
        receipt = None
        failure = "Freeze failed"
        try:
            receipt = freeze_snapshot(
                self.draft,
                snapshot,
                sdk_image_id,
                repo_root=self.repo_root,
            )
        except RunnerError as error:
            failure = self.redact(str(error))
        except Exception as error:  # noqa: BLE001 - keep the session alive
            failure = self.redact(f"Unexpected freeze failure: {error}")
        finally:
            # Hard quiescence is always released, even when the freeze fails.
            unpaused = self._unpause()
        if not unpaused:
            return {"ok": False, "error": "OpenCode did not resume after the freeze"}
        if receipt is None:
            return {"ok": False, "error": failure}
        return {"ok": True, **receipt}

    def _unpause(self):
        if not self.paused:
            return True
        result = self._docker("unpause", self.name)
        if result.returncode == 0:
            self.paused = False
            return True
        return False

    def _cleanup_container(self):
        """Stop and remove this session's own container and verify it is gone."""
        with self._lifecycle_lock:
            command_errors = []
            for arguments in (
                ("stop", "--time", str(STOP_TIMEOUT), self.name),
                ("rm", "--force", self.name),
            ):
                try:
                    result = self._docker(
                        *arguments,
                        _cancellable=False,
                        timeout=DOCKER_QUERY_TIMEOUT,
                    )
                    if result.returncode:
                        command_errors.append(
                            (result.stderr or result.stdout or "failed").strip()
                        )
                except RunnerError as error:
                    command_errors.append(str(error))
            try:
                inspect = self._docker(
                    "inspect",
                    "--format",
                    "{{.Id}}",
                    self.name,
                    _cancellable=False,
                    timeout=DOCKER_QUERY_TIMEOUT,
                )
            except RunnerError as error:
                return {
                    "ok": False,
                    "error": self.redact(
                        f"cannot verify OpenCode container removal: {error}"
                    ),
                }
            if inspect.returncode == 0:
                detail = "; ".join(command_errors) or "container remains"
                return {
                    "ok": False,
                    "error": self.redact(
                        f"OpenCode container is still present: {detail}"
                    ),
                }
            detail = (inspect.stderr or inspect.stdout or "").lower()
            if "no such" not in detail and "not found" not in detail:
                reason = "; ".join(command_errors) or detail.strip() or "unknown"
                return {
                    "ok": False,
                    "error": self.redact(
                        f"cannot verify OpenCode container removal: {reason}"
                    ),
                }
            self._container_created = False
            self._run_attempted = False
            self.paused = False
            return {"ok": True}

    def status(self):
        return {
            "ok": True,
            "paused": self.paused,
            "container": self.name,
            "url": self.url,
            "version": VERSION,
            "active_sessions": None if self.paused else self._active_sessions(),
        }

    def close(self):
        with self._close_lock:
            if self.closed:
                return {"ok": True}
            self._cancel.set()
            if self._run_attempted:
                cleanup = self._cleanup_container()
                if not cleanup["ok"]:
                    return cleanup
            if self._lease_held:
                release = self._release_lease()
                if not release["ok"]:
                    return release
            if not self._local_closed:
                self._local_closed = True
                if self.dispatch is not None:
                    self.dispatch.close()
                if self.relay is not None:
                    self.relay.close()
                if self.mailbox is not None:
                    self.mailbox.close()
                self.proposal_server = None
                shutil.rmtree(self._runtime, ignore_errors=True)
            self.closed = True
            return {"ok": True}


def handle_line(session, line):
    try:
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            return {"ok": False, "error": "Expected one JSON object per stdin line"}
        if not isinstance(payload, dict):
            return {"ok": False, "error": "Expected one JSON object per stdin line"}
        command = payload.get("command")
        if command == "tool_reply":
            if session.dispatch is None or not session.dispatch.reply(payload):
                return {"ok": False, "error": "No workshop tool call is waiting for this reply"}
            return {"ok": True, "quiet": True}
        if command == "freeze":
            snapshot, sdk_image_id = parse_freeze_command(payload, session.draft, session.repo_root)
            return session.freeze(
                snapshot,
                sdk_image_id,
                from_tool=payload.get("from_tool") == "true",
            )
        if command == "pair":
            return session.new_pair_url()
        if command == "status":
            return session.status()
        if command == "stop":
            return {"ok": True, "stopped": True}
        return {"ok": False, "error": f"Unknown command: {command!r}"}
    except RunnerError as error:
        return {"ok": False, "error": session.redact(str(error))}


def _terminate(signum, frame):
    raise KeyboardInterrupt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    serve = actions.add_parser("serve", help="start one authenticated web session")
    serve.add_argument("draft", type=Path, help="absolute WSL path to the current App draft")
    serve.add_argument(
        "--port",
        type=int,
        default=0,
        help="host port; 0 lets Docker choose (default: 0)",
    )
    serve.add_argument(
        "--host",
        default="127.0.0.1",
        help=(
            "host address to publish the container port on; Session.url and "
            "pair_url use it (default: 127.0.0.1)"
        ),
    )
    args = parser.parse_args(argv)
    if args.action != "serve":
        parser.error("unknown action")
    if not sys.platform.startswith("linux"):
        print(
            "OpenCode workshop: run this inside WSL, for example "
            "wsl.exe -d Ubuntu-22.04 -- python3 -B "
            ".../sdk/workshop/opencode_local.py serve /abs/draft",
            file=sys.stderr,
        )
        return 1
    try:
        draft = validate_draft(args.draft, Path(__file__).resolve().parents[2])
        session = Session(draft, args.port, host=args.host)
    except RunnerError as error:
        _emit({"ok": False, "error": str(error)})
        return 1
    signal.signal(signal.SIGTERM, _terminate)
    signal.signal(signal.SIGINT, _terminate)
    try:
        _emit(session.start())
        for line in sys.stdin:
            if not line.strip():
                continue
            response = handle_line(session, line)
            if not response.get("quiet"):
                session.emit(response)
            if response.get("stopped"):
                break
    except (RunnerError, KeyboardInterrupt) as error:
        _emit({"ok": False, "error": session.redact(str(error))})
        return 1
    except BrokenPipeError:
        return 0
    finally:
        session.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
