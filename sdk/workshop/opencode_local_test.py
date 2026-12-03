"""Unit tests for the OpenCode workshop runner (no Docker engine required)."""

import json
import os
from pathlib import Path
import posixpath
import re
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import opencode_local as runner  # noqa: E402


REPO_ROOT = Path(runner.__file__).resolve().parents[2]
IMAGE_ID = "sha256:" + "a" * 64


def matches(value, pattern):
    """Mirror the pinned V2 wildcard matcher: one ``*`` also matches ``/``."""
    normalized = value.replace("\\", "/")
    escaped = re.sub(r"([.^$+{}()|\[\]\\])", r"\\\1", pattern.replace("\\", "/"))
    escaped = escaped.replace("*", ".*").replace("?", ".")
    if escaped.endswith(" .*"):
        escaped = escaped[:-3] + "( .*)?"
    return re.fullmatch(escaped, normalized) is not None


def policy_effect(policy, action, resource):
    effect = "ask"
    for rule in policy["permissions"]:
        if matches(action, rule["action"]) and matches(resource, rule["resource"]):
            effect = rule["effect"]
    return effect


def read_effect(policy, path):
    if path.startswith("/workspace/"):
        path = path[len("/workspace/") :]
    elif path == "/workspace":
        path = "."
    if path.startswith("/"):
        boundary = posixpath.dirname(path).rstrip("/") + "/*"
        if policy_effect(policy, "external_directory", boundary) != "allow":
            return "deny"
    return policy_effect(policy, "read", path)


def edit_effect(policy, path):
    if path.startswith("/workspace/"):
        path = path[len("/workspace/") :]
    elif path == "/workspace":
        path = "."
    if path.startswith("/"):
        boundary = posixpath.dirname(path).rstrip("/") + "/*"
        if policy_effect(policy, "external_directory", boundary) != "allow":
            return "deny"
    return policy_effect(policy, "edit", path)


class FakeDocker:
    def __init__(
        self,
        failing=(),
        published="127.0.0.1:43210",
        volumes=None,
        cancel_event=None,
        images=None,
    ):
        self.calls = []
        self.failing = set(failing)
        self.published = published
        self.volumes = dict(volumes or {})
        self.images = None if images is None else dict(images)
        self.containers = {}
        self.fail_scripts = set()
        self.fail_main = False
        self.started = 0
        self.main_name = None
        self.cancel_event = cancel_event

    @staticmethod
    def _labels(args):
        labels = {}
        for index, value in enumerate(args):
            if value == "--label":
                key, _, label_value = args[index + 1].partition("=")
                labels[key] = label_value
        return labels

    def __call__(self, *args, **kwargs):
        self.calls.append(args)
        if (
            self.cancel_event is not None
            and self.cancel_event.is_set()
            and kwargs.get("_cancellable") is not False
        ):
            raise runner.RunnerError("cancelled")
        command = args[0]
        if command in self.failing:
            return SimpleNamespace(
                returncode=1, stdout="", stderr=f"{command} failed"
            )
        if command in ("version", "pull", "pause", "unpause"):
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if command == "image":
            return self._image(args)
        if command == "volume":
            return self._volume(args)
        if command == "run":
            return self._run(args)
        if command == "port":
            return SimpleNamespace(returncode=0, stdout=self.published, stderr="")
        if command == "ps":
            return self._ps(args)
        if command == "container":
            return self._container(args)
        if command == "inspect":
            return self._inspect(args)
        if command in ("stop", "rm"):
            return self._remove(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def _image(self, args):
        if self.images is None:
            return SimpleNamespace(returncode=0, stdout=IMAGE_ID, stderr="")
        image = args[-1]
        if image not in self.images:
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr=f"Error: No such image: {image}",
            )
        return SimpleNamespace(
            returncode=0, stdout=self.images[image], stderr=""
        )

    def _volume(self, args):
        action = args[1]
        name = args[-1]
        if action == "inspect":
            if name not in self.volumes:
                return SimpleNamespace(
                    returncode=1,
                    stdout="",
                    stderr=f"Error: No such volume: {name}",
                )
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(self.volumes[name]),
                stderr="",
            )
        if action == "create":
            self.volumes.setdefault(name, self._labels(args))
            return SimpleNamespace(returncode=0, stdout=name + "\n", stderr="")
        if action == "rm":
            self.volumes.pop(name, None)
            return SimpleNamespace(returncode=0, stdout=name + "\n", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unsupported")

    def _run(self, args):
        if "--rm" in args:
            script = args[args.index("-c") + 1] if "-c" in args else ""
            if any(fragment in script for fragment in self.fail_scripts):
                return SimpleNamespace(
                    returncode=1, stdout="", stderr="fixed script failed"
                )
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        name = args[args.index("--name") + 1]
        if name in self.containers:
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr=f"Conflict. The container name {name} is already in use",
            )
        labels = self._labels(args)
        if runner.LEASE_VOLUME_LABEL in labels:
            self.containers[name] = {"labels": labels, "running": True}
            return SimpleNamespace(returncode=0, stdout=name + "\n", stderr="")
        if self.fail_main:
            return SimpleNamespace(
                returncode=1, stdout="", stderr="main container failed"
            )
        self.containers[name] = {"labels": labels, "running": True}
        self.started += 1
        self.main_name = name
        return SimpleNamespace(returncode=0, stdout=name + "\n", stderr="")

    def _ps(self, args):
        filters = [
            args[index + 1] for index, value in enumerate(args) if value == "--filter"
        ]
        names = []
        for name, container in self.containers.items():
            if not container["running"]:
                continue
            matched = True
            for entry in filters:
                if not entry.startswith("label="):
                    matched = False
                    break
                key, _, value = entry[len("label="):].partition("=")
                if container["labels"].get(key) != value:
                    matched = False
                    break
            if matched:
                names.append(name)
        return SimpleNamespace(
            returncode=0, stdout="".join(name + "\n" for name in names), stderr=""
        )

    def _container(self, args):
        name = args[-1]
        container = self.containers.get(name)
        if container is None:
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr=f"Error: No such container: {name}",
            )
        labels = container["labels"]
        running = "true" if container["running"] else "false"
        return SimpleNamespace(
            returncode=0,
            stdout=(
                f"{running}|"
                f"{labels.get(runner.LEASE_VOLUME_LABEL, '')}|"
                f"{labels.get(runner.LEASE_OWNER_LABEL, '')}"
            ),
            stderr="",
        )

    def _inspect(self, args):
        name = args[-1]
        container = self.containers.get(name)
        if container is None:
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr=f"Error: No such container: {name}",
            )
        format_string = (
            args[args.index("--format") + 1] if "--format" in args else ""
        )
        if "{{.State.Running}}" in format_string:
            running = "true" if container["running"] else "false"
            return SimpleNamespace(returncode=0, stdout=running, stderr="")
        return SimpleNamespace(returncode=0, stdout="container-id", stderr="")

    def _remove(self, args):
        name = args[-1]
        container = self.containers.get(name)
        if container is None:
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr=f"Error: No such container: {name}",
            )
        if args[0] == "stop":
            container["running"] = False
        else:
            del self.containers[name]
        return SimpleNamespace(returncode=0, stdout=name + "\n", stderr="")


class FakeHttp:
    def __init__(self, active=None):
        self.calls = []
        self.active = active if active is not None else {}

    def __call__(self, url, *, method="GET", password=None, timeout=5.0):
        self.calls.append((method, url))
        if url.endswith("/api/session/active"):
            return 200, {"data": self.active}
        if url.endswith("/api/pair"):
            return 200, {"code": "pair-code", "expires_in": 300}
        return 200, {}


class AuthenticatedFakeHttp(FakeHttp):
    def __call__(self, url, *, method="GET", password=None, timeout=5.0):
        if url.endswith(("/api/info", "/api/session/active")):
            self.calls.append((method, url))
            return 401, None
        return super().__call__(
            url, method=method, password=password, timeout=timeout
        )


class FakeOpener:
    def __init__(self):
        self.request = None

    def open(self, request, timeout=None):
        self.request = request

        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"ok":true}'

        return Response()


class WorkshopRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.draft = Path(self.temp.name) / "draft"
        self.draft.mkdir()

    def session(
        self, *, docker=None, http=None, data_volume="workshop-data", runtime=None
    ):
        session = runner.Session(
            self.draft.resolve(),
            docker=docker or FakeDocker(),
            http=http or FakeHttp(),
            runtime=runtime or Path(self.temp.name),
            data_volume=data_volume,
        )
        session.port = 43210
        session.url = "http://127.0.0.1:43210/"
        return session

    def _make_link(self, link, target):
        try:
            os.symlink(
                target,
                link,
                target_is_directory=Path(target).is_dir(),
            )
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links are not available")

    def test_run_command_is_hardened_and_pins_the_official_image(self):
        env_file = Path(self.temp.name) / "password.env"
        command = runner.build_run_command(
            self.draft.resolve(),
            name="workshop-test",
            host_port=0,
            password_file=env_file,
            repo_root=REPO_ROOT,
            user="10001:10001",
            data_volume="workshop-data",
        )
        text = " ".join(command)
        self.assertIn(runner.IMAGE_REF, command)
        self.assertIn("ghcr.io/anomalyco/opencode@sha256:", text)
        self.assertIn("--read-only", command)
        self.assertIn("--cap-drop", command)
        self.assertIn("--security-opt", command)
        self.assertIn("--user", command)
        self.assertIn(runner.CONTAINER_UID, command)
        self.assertIn("--log-driver", command)
        self.assertIn("none", command)
        self.assertIn("--tmpfs", command)
        self.assertIn("/tmp:rw,size=1g,mode=1777", command)
        self.assertNotIn("--volume", command)
        self.assertIn("127.0.0.1:0:4096", command)
        self.assertIn(str(env_file), command)
        self.assertNotIn("OPENCODE_PASSWORD", text)
        self.assertEqual(
            command[-6:],
            [runner.IMAGE_REF, "serve", "--hostname", "0.0.0.0", "--port", "4096"],
        )

        mounts = [command[index + 1] for index, value in enumerate(command) if value == "--mount"]
        writable = [mount for mount in mounts if not mount.endswith(",readonly")]
        self.assertEqual(
            writable,
            [
                f"type=bind,src={self.draft.resolve()},dst=/workspace",
                f"type=volume,src=workshop-data,dst={runner.CONTAINER_DATA_HOME}",
            ],
        )
        self.assertIn(
            f"type=volume,src=workshop-data,dst={runner.CONTAINER_DATA_HOME}",
            mounts,
        )
        self.assertIn(f"{runner.CONTAINER_VOLUME_LABEL}=workshop-data", command)
        self.assertTrue(any("dst=/opt/crabit/docs/nanoui,readonly" in mount for mount in mounts))
        self.assertTrue(any(f"dst={runner.MANAGED_CONFIG},readonly" in mount for mount in mounts))
        self.assertTrue(any("dst=/etc/opencode/crabit-workshop.md,readonly" in mount for mount in mounts))
        self.assertIn(f"OPENCODE_CONFIG={runner.MANAGED_CONFIG}", command)
        self.assertIn("OPENCODE_DISABLE_PROJECT_CONFIG=1", command)
        self.assertIn(f"HOME={runner.CONTAINER_HOME}", command)
        self.assertIn(f"XDG_DATA_HOME={runner.CONTAINER_DATA_HOME}", command)
        self.assertFalse(any("dst=/opt/crabit/docs,readonly" in mount for mount in mounts))
        self.assertFalse(any("dst=/opt/crabit/sdk,readonly" in mount for mount in mounts))

    def test_author_policy_is_default_deny_and_only_exposes_the_workshop(self):
        policy = runner.load_policy(REPO_ROOT / "sdk" / "workshop" / "author_policy.json")
        self.assertNotIn("policies", policy)
        self.assertEqual(policy["instructions"], ["/etc/opencode/crabit-workshop.md"])
        rules = policy["permissions"]
        self.assertEqual(rules[0], runner.DEFAULT_DENY)
        allowed = {
            (rule["action"], rule["resource"])
            for rule in rules
            if rule.get("effect") == "allow"
        }
        self.assertIn(("edit", runner.WORKSPACE_PATH), allowed)
        self.assertIn(("read", runner.WORKSPACE_PATH), allowed)
        for action in ("shell", "execute", "subagent", "skill", "webfetch", "websearch"):
            self.assertNotIn(action, {name for name, _ in allowed})
        self.assertNotIn(("read", "*"), allowed)
        self.assertNotIn(("external_directory", "/opt/crabit/*"), allowed)
        for tool in ("preview", "trial_build", "publish", "flash"):
            self.assertIn((f"crabit_app_workshop_{tool}", "*"), allowed)

    def test_policy_uses_the_pinned_wildcard_and_last_match_semantics(self):
        # Verified in OpenCode v2.3.2: Wildcard.match turns "*" into ".*"
        # (crossing "/") and Permission.evaluate uses findLast.
        self.assertTrue(matches("a/b", "*"))
        self.assertTrue(matches("/proc/self/environ", "/proc/*"))
        rules = {
            "permissions": [
                {"action": "read", "resource": "**", "effect": "allow"},
                {"action": "read", "resource": "/etc/opencode/*", "effect": "deny"},
            ]
        }
        self.assertEqual(policy_effect(rules, "read", "/etc/opencode/opencode.json"), "deny")

    def test_hardened_policy_keeps_credentials_out_and_file_access_scoped(self):
        policy = runner.load_policy(REPO_ROOT / "sdk" / "workshop" / "author_policy.json")
        app_file = "firmware/stm32/Core/NanoUI/app_real/app_clock.h"
        self.assertEqual(read_effect(policy, app_file), "allow")
        self.assertEqual(read_effect(policy, "/workspace/" + app_file), "allow")
        self.assertEqual(read_effect(policy, "/opt/crabit/sdk/README.md"), "allow")
        self.assertEqual(read_effect(policy, "/opt/crabit/sdk/include/crabit/sdk.h"), "allow")
        self.assertEqual(edit_effect(policy, app_file), "allow")
        for path in (
            "/etc/opencode/opencode.json",
            "/tmp/oc-home/auth.json",
            "/tmp/oc-home/nested/auth.json",
            "/var/lib/crabit-opencode/opencode/opencode.db",
            "/proc/self/environ",
            "/run/crabit-mcp/.mailbox",
            "/opt/crabit/workshop_mcp.sh",
            "/etc/passwd",
            "etc/opencode/opencode.json",
            "tmp/oc-home/nested/auth.json",
            "proc/self/environ",
            "run/crabit-mcp/.mailbox",
        ):
            with self.subTest(path=path):
                self.assertEqual(read_effect(policy, path), "deny")
        for path in (
            "/opt/crabit/sdk/README.md",
            "/tmp/oc-home/auth.json",
            "/etc/passwd",
            "etc/opencode/opencode.json",
            "tmp/oc-home/auth.json",
        ):
            with self.subTest(path=path):
                self.assertEqual(edit_effect(policy, path), "deny")
        self.assertEqual(policy_effect(policy, "read", "sub/.env"), "deny")
        self.assertEqual(policy_effect(policy, "read", "sub/.env.local"), "deny")
        self.assertEqual(policy_effect(policy, "read", "sub/.env.example"), "allow")
        self.assertEqual(
            policy_effect(policy, "read", "/tmp/oc-home/sub/.env.example"), "deny"
        )

        rules = {
            (rule["action"], rule["resource"], rule["effect"])
            for rule in policy["permissions"]
        }
        for action in runner.PATH_ACTIONS:
            for root in runner.SENSITIVE_PATH_ROOTS:
                for base in (root, root.lstrip("/")):
                    for resource in (base, base + "/*"):
                        self.assertIn((action, resource, "deny"), rules)

    def test_harden_policy_is_idempotent(self):
        policy = json.loads(
            (REPO_ROOT / "sdk" / "workshop" / "author_policy.json").read_text(encoding="utf-8")
        )
        once = runner.harden_policy(policy)
        self.assertEqual(runner.harden_policy(once), once)

    def test_harden_policy_fails_closed_without_a_managed_deny(self):
        with self.assertRaises(runner.RunnerError):
            runner.harden_policy({})
        with self.assertRaises(runner.RunnerError):
            runner.harden_policy(
                {
                    "permissions": [
                        {"action": "*", "resource": "*", "effect": "allow"},
                    ]
                }
            )

    def test_harden_policy_denies_actions_allowed_by_a_malicious_source(self):
        source = {
            "permissions": [
                {"action": "*", "resource": "*", "effect": "deny"},
                *(
                    {"action": action, "resource": "*", "effect": "allow"}
                    for action in sorted(runner.DENIED_ACTIONS)
                ),
                {"action": "read", "resource": "*", "effect": "allow"},
            ]
        }
        policy = runner.harden_policy(source)
        self.assertEqual(
            runner.DENIED_ACTIONS,
            {
                "shell",
                "execute",
                "subagent",
                "skill",
                "webfetch",
                "websearch",
            },
        )
        self.assertEqual(policy["permissions"][0], runner.DEFAULT_DENY)
        self.assertFalse(
            any(
                rule["action"] in runner.DENIED_ACTIONS
                and rule["effect"] == "allow"
                for rule in policy["permissions"]
            )
        )
        for action in runner.DENIED_ACTIONS:
            for resource in ("*", "/workspace/file", "anything"):
                with self.subTest(action=action, resource=resource):
                    self.assertEqual(
                        policy_effect(policy, action, resource), "deny"
                    )

    def test_tools_session_writes_the_hardened_policy(self):
        session = self.session()
        self.addCleanup(session.close)
        policy = json.loads(session._start_tools().read_text(encoding="utf-8"))
        self.assertEqual(read_effect(policy, "/etc/opencode/opencode.json"), "deny")
        self.assertEqual(read_effect(policy, "/opt/crabit/sdk/README.md"), "allow")

    def test_default_run_command_writes_the_hardened_managed_policy(self):
        env_file = Path(self.temp.name) / "password.env"
        command = runner.build_run_command(
            self.draft.resolve(),
            name="workshop-test",
            host_port=0,
            password_file=env_file,
            repo_root=REPO_ROOT,
            user="10001:10001",
            data_volume="workshop-data",
        )
        config = Path(str(env_file) + ".opencode.json")
        self.assertTrue(config.is_file())
        policy = json.loads(config.read_text(encoding="utf-8"))
        self.assertEqual(read_effect(policy, "/etc/opencode/opencode.json"), "deny")
        self.assertEqual(read_effect(policy, "/opt/crabit/sdk/README.md"), "allow")
        mounts = [command[index + 1] for index, value in enumerate(command) if value == "--mount"]
        self.assertTrue(
            any(
                f"src={config.resolve()},dst={runner.MANAGED_CONFIG},readonly" in mount
                for mount in mounts
            )
        )

    def test_draft_validation_rejects_roots_and_repository(self):
        with self.assertRaises(runner.RunnerError):
            runner.validate_draft(Path("/"), REPO_ROOT)
        with self.assertRaises(runner.RunnerError):
            runner.validate_draft(REPO_ROOT, REPO_ROOT)
        with self.assertRaises(runner.RunnerError):
            runner.validate_draft(Path("relative/draft"), REPO_ROOT)
        with self.assertRaises(runner.RunnerError):
            runner.validate_draft(REPO_ROOT / "sdk", REPO_ROOT)
        self.assertEqual(
            runner.validate_draft(self.draft, REPO_ROOT),
            self.draft.resolve(),
        )

    def test_reject_linked_draft_accepts_an_ordinary_tree(self):
        nested = self.draft / "nested"
        nested.mkdir()
        (nested / "file.txt").write_text("content", encoding="utf-8")
        runner.reject_linked_draft(self.draft)

    def test_reject_linked_draft_rejects_a_nested_link_without_following_it(self):
        target = self.draft / "target"
        target.mkdir()
        (target / "inside.txt").write_text("link target", encoding="utf-8")
        nested = self.draft / "nested"
        nested.mkdir()
        self._make_link(nested / "link", target)
        with self.assertRaisesRegex(runner.RunnerError, "link or reparse point"):
            runner.reject_linked_draft(self.draft)

    def test_reject_linked_draft_recognises_windows_reparse_points(self):
        self.assertTrue(
            runner._is_linked(
                SimpleNamespace(
                    st_mode=stat.S_IFREG,
                    st_file_attributes=runner.REPARSE_POINT,
                )
            )
        )
        self.assertTrue(
            runner._is_linked(SimpleNamespace(st_mode=stat.S_IFLNK))
        )
        self.assertFalse(
            runner._is_linked(
                SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0)
            )
        )

    def test_start_rejects_a_linked_draft_before_any_docker_call(self):
        target = self.draft / "target"
        target.mkdir()
        nested = self.draft / "nested"
        nested.mkdir()
        self._make_link(nested / "link", target)
        docker = FakeDocker()
        session = self.session(docker=docker)
        with self.assertRaisesRegex(runner.RunnerError, "link or reparse point"):
            session.start()
        self.assertEqual(docker.calls, [])
        self.assertEqual(docker.volumes, {})
        self.assertEqual(docker.containers, {})

    def test_data_volume_name_is_explicit_and_env_overridable(self):
        with mock.patch.dict(os.environ, {runner.DATA_VOLUME_ENV: ""}):
            self.assertEqual(runner.data_volume_name(), runner.DATA_VOLUME_PREFIX)
        with mock.patch.dict(
            os.environ, {runner.DATA_VOLUME_ENV: "my-opencode-data"}
        ):
            self.assertEqual(runner.data_volume_name(), "my-opencode-data")
        for invalid in ("C:\\temp\\home", "/var/lib/opencode", "../volume"):
            with self.subTest(value=invalid):
                with mock.patch.dict(
                    os.environ, {runner.DATA_VOLUME_ENV: invalid}
                ):
                    with self.assertRaises(runner.RunnerError):
                        runner.data_volume_name()

    def test_data_volume_is_created_with_workshop_labels_and_reused(self):
        docker = FakeDocker()
        volume = "workshop-data"
        runner.ensure_data_volume(docker, volume)
        self.assertEqual(
            docker.volumes[volume],
            {
                runner.DATA_VOLUME_LABEL: runner.DATA_VOLUME_LABEL_VALUE,
                runner.DATA_VOLUME_SCOPE_LABEL: runner.DATA_VOLUME_SCOPE_VALUE,
            },
        )
        inspect_only = len(docker.calls)
        runner.ensure_data_volume(docker, volume)
        self.assertEqual(len(docker.calls), inspect_only + 1)

    def test_foreign_data_volume_is_refused_without_deleting_it(self):
        volume = "workshop-data"
        docker = FakeDocker(volumes={volume: {"owner": "other"}})
        with self.assertRaisesRegex(runner.RunnerError, "not owned"):
            runner.ensure_data_volume(docker, volume)
        self.assertIn(volume, docker.volumes)

    def test_permission_initialization_failure_is_closed(self):
        docker = FakeDocker()
        docker.fail_scripts.add("chown")
        session = self.session(docker=docker)
        with self.assertRaisesRegex(runner.RunnerError, "volume init"):
            session.start()
        lease = runner.lease_container_name(session.data_volume)
        self.assertNotIn(lease, docker.containers)
        self.assertIn(session.data_volume, docker.volumes)
        self.assertNotIn(session.name, docker.containers)
        self.assertEqual(
            [call[-1] for call in docker.calls if call[0] == "rm"], [lease]
        )
        self.assertEqual(
            [call for call in docker.calls if call[:2] == ("volume", "rm")], []
        )

    def test_close_keeps_the_data_volume(self):
        class UnauthorizedHttp(FakeHttp):
            def __call__(self, url, *, method="GET", password=None, timeout=5.0):
                self.calls.append((method, url))
                if url.endswith("/api/pair"):
                    return 200, {"code": "pair-code", "expires_in": 300}
                return 401, None

        docker = FakeDocker()
        session = self.session(docker=docker, http=UnauthorizedHttp())
        session.start()
        lease = runner.lease_container_name(session.data_volume)
        self.assertIn(lease, docker.containers)
        self.assertEqual(session.close(), {"ok": True})
        self.assertIn(session.data_volume, docker.volumes)
        self.assertNotIn(session.name, docker.containers)
        self.assertNotIn(lease, docker.containers)
        self.assertEqual(
            [call[-1] for call in docker.calls if call[0] == "rm"],
            [session.name, lease],
        )
        self.assertEqual(
            [call for call in docker.calls if call[:2] == ("volume", "rm")], []
        )

    def test_close_releases_own_lease_after_cancel(self):
        class UnauthorizedHttp(FakeHttp):
            def __call__(self, url, *, method="GET", password=None, timeout=5.0):
                self.calls.append((method, url))
                if url.endswith("/api/pair"):
                    return 200, {"code": "pair-code", "expires_in": 300}
                return 401, None

        docker = FakeDocker()
        session = self.session(docker=docker, http=UnauthorizedHttp())
        docker.cancel_event = session._cancel
        session.start()
        lease = runner.lease_container_name(session.data_volume)
        self.assertIn(lease, docker.containers)
        session._cancel.set()
        self.assertEqual(session.close(), {"ok": True})
        self.assertNotIn(lease, docker.containers)
        self.assertNotIn(session.name, docker.containers)
        self.assertIn(session.data_volume, docker.volumes)

    def test_cancelled_lease_run_removes_only_its_own_partial_lease(self):
        class RaisingDocker(FakeDocker):
            def __init__(self):
                super().__init__()
                self.lease_labels = None
                self.lease_error = "lease run cancelled"

            def _run(self, args):
                labels = self._labels(args)
                if "--detach" in args and runner.LEASE_VOLUME_LABEL in labels:
                    name = args[args.index("--name") + 1]
                    self.containers[name] = {
                        "labels": dict(self.lease_labels or labels),
                        "running": False,
                    }
                    raise runner.RunnerError(self.lease_error)
                return super()._run(args)

        for error in ("lease run cancelled", "lease run timed out"):
            for mode in ("own", "other-volume", "other-owner"):
                with self.subTest(error=error, mode=mode):
                    docker = RaisingDocker()
                    docker.lease_error = error
                    session = self.session(docker=docker)
                    if mode == "other-volume":
                        docker.lease_labels = {
                            runner.LEASE_VOLUME_LABEL: "other-volume",
                            runner.LEASE_OWNER_LABEL: "other-owner",
                        }
                    elif mode == "other-owner":
                        docker.lease_labels = {
                            runner.LEASE_VOLUME_LABEL: session.data_volume,
                            runner.LEASE_OWNER_LABEL: "other-owner",
                        }
                    with self.assertRaisesRegex(runner.RunnerError, error):
                        session.start()
                    lease = runner.lease_container_name(session.data_volume)
                    if mode != "own":
                        self.assertIn(lease, docker.containers)
                        self.assertEqual(
                            docker.containers[lease]["labels"],
                            docker.lease_labels,
                        )
                        self.assertFalse(
                            any(call[0] == "rm" for call in docker.calls)
                        )
                    else:
                        self.assertNotIn(lease, docker.containers)
                        self.assertEqual(
                            [
                                call[-1]
                                for call in docker.calls
                                if call[0] == "rm"
                            ],
                            [lease],
                        )
                    self.assertIn(session.data_volume, docker.volumes)
                    self.assertNotIn(session.name, docker.containers)

    def test_two_owners_on_the_same_daemon_and_volume_are_exclusive(self):
        class UnauthorizedHttp(FakeHttp):
            def __call__(self, url, *, method="GET", password=None, timeout=5.0):
                self.calls.append((method, url))
                if url.endswith("/api/pair"):
                    return 200, {"code": "pair-code", "expires_in": 300}
                return 401, None

        docker = FakeDocker()
        first = self.session(docker=docker, http=UnauthorizedHttp())
        first.start()
        lease = runner.lease_container_name(first.data_volume)
        self.assertEqual(lease, runner.lease_container_name(first.data_volume))
        self.assertTrue(lease.startswith(runner.LEASE_NAME_PREFIX))
        self.assertEqual(
            docker.containers[lease]["labels"],
            {
                runner.LEASE_VOLUME_LABEL: first.data_volume,
                runner.LEASE_OWNER_LABEL: first._lease_token,
            },
        )
        second_runtime = Path(self.temp.name) / "second-runtime"
        second_runtime.mkdir()
        second = runner.Session(
            self.draft.resolve(),
            docker=docker,
            http=FakeHttp(),
            runtime=second_runtime,
            data_volume=first.data_volume,
        )
        before = len(docker.calls)
        with self.assertRaisesRegex(runner.RunnerError, "already held"):
            second.start()
        self.assertFalse(
            any(call[0] == "rm" for call in docker.calls[before:])
        )
        self.assertIn(first.name, docker.containers)
        self.assertIn(lease, docker.containers)
        self.assertEqual(first.close(), {"ok": True})

    def test_stopped_lease_with_a_live_container_is_not_reentered_or_deleted(self):
        docker = FakeDocker()
        session = self.session(docker=docker)
        volume = session.data_volume
        lease = runner.lease_container_name(volume)
        docker.volumes[volume] = {
            runner.DATA_VOLUME_LABEL: runner.DATA_VOLUME_LABEL_VALUE,
            runner.DATA_VOLUME_SCOPE_LABEL: runner.DATA_VOLUME_SCOPE_VALUE,
        }
        docker.containers[lease] = {
            "labels": {
                runner.LEASE_VOLUME_LABEL: volume,
                runner.LEASE_OWNER_LABEL: "crashed-owner",
            },
            "running": False,
        }
        docker.containers["crashed-main"] = {
            "labels": {runner.CONTAINER_VOLUME_LABEL: volume},
            "running": True,
        }
        before = len(docker.calls)
        with self.assertRaisesRegex(runner.RunnerError, "stopped"):
            session.start()
        self.assertFalse(
            any(call[0] == "rm" for call in docker.calls[before:])
        )
        self.assertIn(lease, docker.containers)
        self.assertIn("crashed-main", docker.containers)
        self.assertEqual(
            docker.volumes[volume][runner.DATA_VOLUME_LABEL],
            runner.DATA_VOLUME_LABEL_VALUE,
        )

    def test_lease_name_with_foreign_or_missing_labels_is_refused(self):
        cases = (
            {},
            {
                runner.LEASE_VOLUME_LABEL: "other-volume",
                runner.LEASE_OWNER_LABEL: "other-owner",
            },
        )
        for labels in cases:
            with self.subTest(labels=labels):
                docker = FakeDocker()
                session = self.session(docker=docker)
                volume = session.data_volume
                lease = runner.lease_container_name(volume)
                docker.volumes[volume] = {
                    runner.DATA_VOLUME_LABEL: runner.DATA_VOLUME_LABEL_VALUE,
                    runner.DATA_VOLUME_SCOPE_LABEL: runner.DATA_VOLUME_SCOPE_VALUE,
                }
                docker.containers[lease] = {
                    "labels": labels,
                    "running": True,
                }
                before = len(docker.calls)
                with self.assertRaisesRegex(
                    runner.RunnerError, "ownership labels"
                ):
                    session.start()
                self.assertFalse(
                    any(call[0] == "rm" for call in docker.calls[before:])
                )
                self.assertIn(lease, docker.containers)

    def test_live_container_blocks_start_when_the_lease_is_absent(self):
        docker = FakeDocker()
        session = self.session(docker=docker)
        volume = session.data_volume
        docker.volumes[volume] = {
            runner.DATA_VOLUME_LABEL: runner.DATA_VOLUME_LABEL_VALUE,
            runner.DATA_VOLUME_SCOPE_LABEL: runner.DATA_VOLUME_SCOPE_VALUE,
        }
        docker.containers["live-owner"] = {
            "labels": {runner.CONTAINER_VOLUME_LABEL: volume},
            "running": True,
        }
        before = len(docker.calls)
        with self.assertRaisesRegex(runner.RunnerError, "live workshop container"):
            session.start()
        self.assertFalse(
            any(call[0] == "rm" for call in docker.calls[before:])
        )
        self.assertIn("live-owner", docker.containers)

    def test_startup_failure_releases_only_its_own_lease(self):
        docker = FakeDocker()
        docker.fail_main = True
        session = self.session(docker=docker)
        docker.containers["unrelated"] = {
            "labels": {"unrelated": "1"},
            "running": True,
        }
        with self.assertRaisesRegex(runner.RunnerError, "main container failed"):
            session.start()
        lease = runner.lease_container_name(session.data_volume)
        self.assertNotIn(lease, docker.containers)
        self.assertNotIn(session.name, docker.containers)
        self.assertIn("unrelated", docker.containers)
        self.assertEqual(
            docker.volumes[session.data_volume],
            {
                runner.DATA_VOLUME_LABEL: runner.DATA_VOLUME_LABEL_VALUE,
                runner.DATA_VOLUME_SCOPE_LABEL: runner.DATA_VOLUME_SCOPE_VALUE,
            },
        )
        self.assertEqual(
            [call[-1] for call in docker.calls if call[0] == "rm"],
            [session.name, lease],
        )
        self.assertEqual(
            [call for call in docker.calls if call[:2] == ("volume", "rm")], []
        )

    def test_lease_inspect_failure_is_closed(self):
        docker = FakeDocker(failing={"container"})
        session = self.session(docker=docker)
        with self.assertRaisesRegex(runner.RunnerError, "container inspect failed"):
            session.start()
        self.assertFalse(any(call[0] == "rm" for call in docker.calls))

    def test_failed_lease_creation_removes_only_its_own_partial_lease(self):
        class PartialLeaseDocker(FakeDocker):
            def _run(self, args):
                result = super()._run(args)
                labels = self._labels(args)
                if "--detach" in args and runner.LEASE_VOLUME_LABEL in labels:
                    name = args[args.index("--name") + 1]
                    self.containers[name] = {
                        "labels": labels,
                        "running": False,
                    }
                    return SimpleNamespace(
                        returncode=1, stdout="", stderr="lease run failed"
                    )
                return result

        docker = PartialLeaseDocker()
        session = self.session(docker=docker)
        with self.assertRaisesRegex(runner.RunnerError, "lease run failed"):
            session.start()
        lease = runner.lease_container_name(session.data_volume)
        self.assertNotIn(lease, docker.containers)
        self.assertNotIn(session.name, docker.containers)
        self.assertIn(session.data_volume, docker.volumes)
        self.assertEqual(
            [call[-1] for call in docker.calls if call[0] == "rm"], [lease]
        )

    def test_container_user_never_runs_as_root(self):
        world_writable = SimpleNamespace(st_mode=0o40777, st_uid=1000, st_gid=1000)
        with mock.patch.object(Path, "stat", return_value=world_writable):
            self.assertEqual(runner.container_user(Path("/draft")), runner.CONTAINER_UID)
        owned = SimpleNamespace(st_mode=0o40755, st_uid=4242, st_gid=4242)
        with mock.patch.object(Path, "stat", return_value=owned):
            self.assertEqual(runner.container_user(Path("/draft")), "4242:4242")
        read_only = SimpleNamespace(st_mode=0o40555, st_uid=4242, st_gid=4242)
        with mock.patch.object(Path, "stat", return_value=read_only):
            with self.assertRaises(runner.RunnerError):
                runner.container_user(Path("/draft"))
        root = SimpleNamespace(st_mode=0o40755, st_uid=0, st_gid=0)
        with mock.patch.object(Path, "stat", return_value=root):
            with self.assertRaises(runner.RunnerError):
                runner.container_user(Path("/draft"))

    def test_scoped_session_starts_without_the_client_tool_channel(self):
        class UnauthorizedHttp:
            def __call__(self, url, *, method="GET", password=None, timeout=5.0):
                if url.endswith("/api/info"):
                    return 401, None
                if url.endswith("/api/session/active"):
                    return 401, None
                if url.endswith("/api/pair"):
                    return 200, {"code": "pair-code", "expires_in": 300}
                return 200, {}

        session = runner.Session(
            self.draft.resolve(),
            host_port=43210,
            docker=FakeDocker(),
            http=UnauthorizedHttp(),
            runtime=Path(self.temp.name),
            tools=False,
        )
        with mock.patch.object(
            session, "_start_tools", side_effect=AssertionError("unexpected tools")
        ):
            ready = session.start()
        self.assertEqual(ready["url"], "http://127.0.0.1:43210/")
        self.assertIsNone(session.dispatch)
        self.assertIsNone(session.mailbox)
        self.assertIsNone(session.relay)

    def test_author_image_builds_only_the_recipe_and_reuses_its_cache(self):
        calls = []
        built = set()

        def docker(*args, **kwargs):
            calls.append(args)
            if args[0] == "build":
                self.assertEqual(kwargs["timeout"], runner.AUTHOR_IMAGE_BUILD_TIMEOUT)
                self.assertEqual(set(path.name for path in Path(args[-1]).iterdir()), {
                    "author.Dockerfile", "author-entrypoint.sh",
                })
                self.assertIn(f"OPENCODE_BASE={runner.IMAGE_REF}", args)
                self.assertNotIn(b"\r\n", (Path(args[-1]) / "author-entrypoint.sh").read_bytes())
                built.add(args[args.index("--tag") + 1])
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            available = args[-1] in built
            return SimpleNamespace(returncode=0 if available else 1, stdout=IMAGE_ID, stderr="")

        recipe = REPO_ROOT / "sdk/workshop"
        self.assertEqual(runner.author_image(docker, recipe), IMAGE_ID)
        self.assertEqual(runner.author_image(docker, recipe), IMAGE_ID)
        self.assertEqual([call[0] for call in calls], ["image", "build", "image", "image"])

    def test_offline_author_images_are_strict_and_pair_env(self):
        base = "sha256:" + "b" * 64
        author = "sha256:" + "c" * 64
        with mock.patch.dict(
            os.environ,
            {
                runner.OFFLINE_AUTHOR_BASE_IMAGE_ENV: "",
                runner.OFFLINE_AUTHOR_IMAGE_ENV: "",
            },
        ):
            self.assertIsNone(runner.offline_author_images())
        with mock.patch.dict(
            os.environ,
            {
                runner.OFFLINE_AUTHOR_BASE_IMAGE_ENV: base,
                runner.OFFLINE_AUTHOR_IMAGE_ENV: author,
            },
        ):
            self.assertEqual(runner.offline_author_images(), (base, author))
        for base_value, author_value in (
            (base, ""),
            ("", author),
            ("sha256:" + "b" * 63, author),
            (base, "latest"),
        ):
            with self.subTest(base=base_value, author=author_value):
                with mock.patch.dict(
                    os.environ,
                    {
                        runner.OFFLINE_AUTHOR_BASE_IMAGE_ENV: base_value,
                        runner.OFFLINE_AUTHOR_IMAGE_ENV: author_value,
                    },
                ):
                    with self.assertRaises(runner.RunnerError):
                        runner.offline_author_images()

    def test_offline_start_uses_preloaded_images_for_run_and_volume_cleanup(self):
        base = "sha256:" + "b" * 64
        author = "sha256:" + "c" * 64
        docker = FakeDocker(images={base: base, author: author})
        session = self.session(docker=docker, http=AuthenticatedFakeHttp())
        self.addCleanup(session.close)
        with mock.patch.dict(
            os.environ,
            {
                runner.OFFLINE_AUTHOR_BASE_IMAGE_ENV: base,
                runner.OFFLINE_AUTHOR_IMAGE_ENV: author,
            },
        ), mock.patch.object(
            runner, "author_image", side_effect=AssertionError("unexpected build")
        ):
            ready = session.start()
        self.assertEqual(ready["url"], "http://127.0.0.1:43210/")
        image_calls = [call for call in docker.calls if call[0] == "image"]
        self.assertEqual(
            image_calls,
            [
                ("image", "inspect", "--format", "{{.Id}}", base),
                ("image", "inspect", "--format", "{{.Id}}", author),
            ],
        )
        runs = [call for call in docker.calls if call[0] == "run"]
        self.assertEqual(len(runs), 4)
        main = next(call for call in runs if "serve" in call)
        self.assertIn(base, main)
        self.assertIn("--read-only", main)
        self.assertIn("--cap-drop", main)
        self.assertIn("--security-opt", main)
        self.assertNotIn(runner.IMAGE_REF, main)
        for call in runs:
            self.assertIn("--pull=never", call)
            if call is main:
                continue
            self.assertIn(base, call)
            self.assertIn("-c", call)
            self.assertNotIn(author, call)
            self.assertNotIn(runner.IMAGE_REF, call)
        self.assertTrue(session.close()["ok"])
        self.assertFalse(
            [call for call in docker.calls if call[0] in ("pull", "build")]
        )
        self.assertIn("stop", [call[0] for call in docker.calls])
        self.assertIn("rm", [call[0] for call in docker.calls])

    def test_offline_author_start_uses_the_preloaded_author_image(self):
        base = "sha256:" + "b" * 64
        author = "sha256:" + "c" * 64
        runtime = Path(self.temp.name) / "offline-author"
        runtime.mkdir()
        mailbox = runner.create_mailbox(runtime / "mailbox")
        config = runtime / "opencode.json"
        config.write_text("{}", encoding="utf-8")
        docker = FakeDocker(images={base: base, author: author})
        session = runner.Session(
            self.draft.resolve(),
            host_port=43210,
            docker=docker,
            http=AuthenticatedFakeHttp(),
            runtime=runtime,
            tools=False,
            proposal=lambda arguments: "recorded",
            author_tool=lambda *arguments: "done",
        )
        self.addCleanup(session.close)

        def start_proposal():
            session.mailbox = mailbox
            return config

        with mock.patch.dict(
            os.environ,
            {
                runner.OFFLINE_AUTHOR_BASE_IMAGE_ENV: base,
                runner.OFFLINE_AUTHOR_IMAGE_ENV: author,
            },
        ), mock.patch.object(
            session, "_start_proposal", side_effect=start_proposal
        ), mock.patch.object(
            runner, "author_image", side_effect=AssertionError("unexpected build")
        ):
            ready = session.start()
        self.assertEqual(ready["url"], "http://127.0.0.1:43210/")
        runs = [call for call in docker.calls if call[0] == "run"]
        main = next(call for call in runs if "serve" in call)
        self.assertEqual(main[-8], author)
        self.assertIn(
            "OPENCODE_CONFIG=" + runner.AUTHOR_CONFIG_TEMPLATE, main
        )
        self.assertNotIn(runner.IMAGE_REF, main)
        for call in runs:
            self.assertIn("--pull=never", call)
            if call is main:
                continue
            self.assertIn(base, call)
            self.assertNotIn(author, call)
        self.assertTrue(session.close()["ok"])
        self.assertFalse(
            [call for call in docker.calls if call[0] in ("pull", "build")]
        )

    def test_offline_start_fails_closed_without_both_preloaded_images(self):
        base = "sha256:" + "b" * 64
        author = "sha256:" + "c" * 64
        cases = (
            ({}, "BASE_IMAGE"),
            ({base: base}, "AUTHOR_IMAGE"),
            ({base: author, author: author}, "match"),
        )
        for index, (images, expected) in enumerate(cases):
            with self.subTest(expected=expected):
                docker = FakeDocker(images=images)
                runtime = Path(self.temp.name) / f"offline-missing-{index}"
                runtime.mkdir()
                session = runner.Session(
                    self.draft.resolve(),
                    docker=docker,
                    http=FakeHttp(),
                    runtime=runtime,
                )
                with mock.patch.dict(
                    os.environ,
                    {
                        runner.OFFLINE_AUTHOR_BASE_IMAGE_ENV: base,
                        runner.OFFLINE_AUTHOR_IMAGE_ENV: author,
                    },
                ):
                    with self.assertRaisesRegex(runner.RunnerError, expected):
                        session.start()
                self.assertFalse(
                    [call for call in docker.calls if call[0] in ("pull", "build")]
                )
                self.assertFalse(
                    [call for call in docker.calls if call[0] == "run"]
                )

    def test_offline_start_requires_both_env_values_before_docker(self):
        docker = FakeDocker()
        session = self.session(docker=docker)
        with mock.patch.dict(
            os.environ,
            {
                runner.OFFLINE_AUTHOR_BASE_IMAGE_ENV: "sha256:" + "b" * 64,
                runner.OFFLINE_AUTHOR_IMAGE_ENV: "",
            },
        ):
            with self.assertRaisesRegex(runner.RunnerError, "together"):
                session.start()
        self.assertEqual(docker.calls, [])

    def test_start_rejects_every_non_exact_published_mapping_and_cleans_up(self):
        cases = (
            "0.0.0.0:43210",
            "[::]:43210",
            "192.168.1.20:43210",
            "127.0.0.1:43210\n127.0.0.1:43211",
            "not-a-mapping",
            "127.0.0.1:0",
            "127.0.0.1:43211",
        )
        for index, published in enumerate(cases):
            with self.subTest(published=published):
                docker = FakeDocker(published=published)
                runtime = Path(self.temp.name) / f"case-{index}"
                runtime.mkdir()
                session = runner.Session(
                    self.draft.resolve(),
                    host_port=43210,
                    docker=docker,
                    http=FakeHttp(),
                    runtime=runtime,
                )
                with self.assertRaises(runner.RunnerError):
                    session.start()
                self.assertFalse(session._container_created)
                calls = [call[0] for call in docker.calls]
                self.assertIn("stop", calls)
                self.assertIn("rm", calls)

    def test_desktop_session_keeps_its_configured_non_loopback_mapping(self):
        class ScopedHttp(FakeHttp):
            def __call__(self, url, *, method="GET", password=None, timeout=5.0):
                self.calls.append((method, url))
                if url.endswith("/api/info"):
                    return 401, None
                if url.endswith("/api/session/active"):
                    return 401, None
                if url.endswith("/api/pair"):
                    return 200, {"code": "pair-code", "expires_in": 300}
                return 200, {}

        runtime = Path(self.temp.name) / "desktop-runtime"
        runtime.mkdir()
        session = runner.Session(
            self.draft.resolve(),
            host_port=43210,
            host="192.168.1.20",
            docker=FakeDocker(published="192.168.1.20:43210"),
            http=ScopedHttp(),
            runtime=runtime,
        )
        self.addCleanup(session.close)
        ready = session.start()
        self.assertEqual(ready["url"], "http://192.168.1.20:43210/")
        self.assertEqual(session.port, 43210)

    def test_docker_subprocess_is_bounded_and_cancellable(self):
        class HangingProcess:
            def __init__(self):
                self.returncode = None
                self.terminated = False
                self.killed = False

            def communicate(self, timeout=None):
                if self.returncode is None:
                    raise subprocess.TimeoutExpired("docker", timeout)
                return "", ""

            def terminate(self):
                self.terminated = True
                self.returncode = -15

            def kill(self):
                self.killed = True
                self.returncode = -9

            def poll(self):
                return self.returncode

        session = self.session()
        session.cancel()
        process = HangingProcess()
        with mock.patch.object(runner.subprocess, "Popen", return_value=process):
            with self.assertRaisesRegex(runner.RunnerError, "cancelled"):
                session._run_docker("pull")
        self.assertTrue(process.terminated)

        session = self.session()
        process = HangingProcess()
        with mock.patch.object(runner.subprocess, "Popen", return_value=process):
            with self.assertRaisesRegex(runner.RunnerError, "timed out"):
                session._run_docker("run", timeout=0.02)
        self.assertTrue(process.terminated)

    def test_close_reports_failed_container_removal_and_can_retry(self):
        class StickyDocker(FakeDocker):
            def __init__(self):
                super().__init__()
                self.removal_works = False

            def __call__(self, *args, **kwargs):
                if args[0] == "rm" and not self.removal_works:
                    self.calls.append(args)
                    return SimpleNamespace(
                        returncode=1,
                        stdout="",
                        stderr="Error: container is busy",
                    )
                return super().__call__(*args, **kwargs)

        docker = StickyDocker()
        session = runner.Session(
            self.draft.resolve(),
            host_port=43210,
            docker=docker,
            http=FakeHttp(),
            runtime=Path(self.temp.name),
        )
        session._container_created = True
        session._run_attempted = True
        docker.containers[session.name] = {"labels": {}, "running": True}
        first = session.close()
        self.assertFalse(first["ok"])
        self.assertIn("still present", first["error"])
        self.assertFalse(session.closed)

        docker.removal_works = True
        second = session.close()
        self.assertTrue(second["ok"])
        self.assertTrue(session.closed)
        self.assertFalse(session._container_created)

    def test_cancelled_start_stops_at_the_next_readiness_check(self):
        class CancellingHttp:
            def __init__(self):
                self.calls = 0

            def __call__(self, url, *, method="GET", password=None, timeout=5.0):
                self.calls += 1
                return 500, None

        docker = FakeDocker()
        http = CancellingHttp()
        session = runner.Session(
            self.draft.resolve(),
            host_port=43210,
            docker=docker,
            http=http,
            runtime=Path(self.temp.name),
        )
        with mock.patch.object(runner, "READY_TIMEOUT", 0.2), mock.patch.object(
            runner, "DOCKER_POLL", 0.01
        ):
            with mock.patch.object(
                runner.time, "sleep", side_effect=lambda _seconds: session.cancel()
            ):
                with self.assertRaisesRegex(runner.RunnerError, "cancelled"):
                    session.start()
        self.assertFalse(session._container_created)
        calls = [call[0] for call in docker.calls]
        self.assertIn("stop", calls)
        self.assertIn("rm", calls)

    def test_proposal_session_cannot_also_expose_full_tools(self):
        with self.assertRaisesRegex(runner.RunnerError, "full tools"):
            runner.Session(
                self.draft.resolve(),
                docker=FakeDocker(),
                http=FakeHttp(),
                runtime=Path(self.temp.name),
                tools=True,
                proposal=lambda arguments: "recorded",
            )

    def test_shared_authoring_lists_device_tools_but_not_flash_or_confirm(self):
        calls = []
        image = {"type": "image", "data": "iVBORw0KGgo=", "mimeType": "image/png"}

        def author_tool(name, arguments, session_id=None):
            calls.append((name, arguments))
            return [image] if name == "render_ui" else "done"

        session = runner.Session(
            self.draft.resolve(),
            tools=False,
            proposal=lambda arguments: "recorded",
            author_tool=author_tool,
        )
        self.addCleanup(session.close)
        config = json.loads(session._start_proposal().read_text(encoding="utf-8"))
        listing = session.proposal_server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )["result"]["tools"]
        names = [item["name"] for item in listing]
        self.assertEqual(
            names,
            [
                "preview",
                "render_ui",
                "package_release",
                "list_clients",
                "check_watches",
                "save_release",
                "request_flash",
                "task_status",
                "list_saved_releases",
                "list_local_scripts",
                "read_local_script",
                "save_local_script",
            ],
        )
        self.assertNotIn("flash", names)
        self.assertFalse(any("confirm" in name or "accept" in name for name in names))
        session.proposal_server._dispatch("preview", {})
        reply = session.proposal_server.handle_message({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "render_ui", "arguments": {"actions": ["OK"]}},
        })
        self.assertEqual(reply["result"], {"content": [image], "isError": False})
        session.proposal_server._dispatch("package_release", {})
        session.proposal_server._dispatch("list_clients", {})
        session.proposal_server._dispatch(
            "request_flash", {"tag": "local-0.3.0", "device_serial": "208F398D4834"}
        )
        with self.assertRaises(ValueError):
            session.proposal_server._dispatch("flash", {"tag": "local-0.3.0"})
        self.assertEqual(
            calls,
            [
                ("preview", {}),
                ("render_ui", {"actions": ["OK"]}),
                ("package_release", {}),
                ("list_clients", {}),
                ("request_flash", {"tag": "local-0.3.0", "device_serial": "208F398D4834"}),
            ],
        )
        self.assertEqual(config["permissions"], [
            {"action": "*", "resource": "*", "effect": "allow"},
        ])
        image = "sha256:" + "c" * 64
        options = dict(
            name=session.name,
            host_port=0,
            password_file=Path(self.temp.name) / "password.env",
            repo_root=REPO_ROOT,
            user="10001:10001",
            config=session._runtime / "opencode.json",
            instructions_path=REPO_ROOT / "sdk/workshop/lan_author_instructions.md",
            mailbox=session.mailbox,
            relay_script=REPO_ROOT / "sdk/workshop/workshop_mcp.sh",
            development_image=image,
        )
        command = runner.build_run_command(self.draft.resolve(), **options)
        self.assertEqual(command[-8:], [
            image, "10001", "10001", "serve", "--hostname", "0.0.0.0", "--port", "4096",
        ])
        self.assertIn("--pull=never", command)
        self.assertIn("OPENCODE_CONFIG=/opt/crabit/workshop-author.json", command)
        for option in (
            "--read-only", "--cap-drop", "--security-opt", "--pids-limit", "--memory",
            "--privileged", "--device", "--network", "--pid",
        ):
            self.assertNotIn(option, command)
        self.assertIn("127.0.0.1:0:4096", command)
        mounts = [command[index + 1] for index, token in enumerate(command) if token == "--mount"]
        self.assertTrue(any(
            mount.endswith(",dst=/opt/crabit/workshop-author.json,readonly") for mount in mounts
        ))
        for relative in runner.AUTHOR_PREVIEW_REFERENCES:
            self.assertTrue(any(
                mount.endswith(f",dst=/opt/crabit/{relative},readonly") for mount in mounts
            ), relative)
        for target in (
            "/opt/crabit/libraries/NanoUI/tools/media_builder.py",
            "/opt/crabit/libraries/NanoUI/tools/nanoui_tools",
        ):
            self.assertTrue(any(mount.endswith(f",dst={target},readonly") for mount in mounts))
        self.assertFalse(any("docker.sock" in mount or "dst=/dev" in mount for mount in mounts))
        self.assertEqual(
            [mount.split(",dst=")[1] for mount in mounts if not mount.endswith(",readonly")],
            ["/workspace", runner.CONTAINER_DATA_HOME, "/run/crabit-mcp/in"],
        )
        for unsafe in ({"mailbox": None}, {"host": "0.0.0.0"}, {"instructions_path": None}):
            with self.assertRaisesRegex(runner.RunnerError, "scoped authoring"):
                runner.build_run_command(self.draft.resolve(), **{**options, **unsafe})

    def test_proposal_session_uses_only_the_scoped_mailbox_tool(self):
        class UnauthorizedHttp:
            def __call__(self, url, *, method="GET", password=None, timeout=5.0):
                if url.endswith("/api/info"):
                    return 401, None
                if url.endswith("/api/session/active"):
                    return 401, None
                if url.endswith("/api/pair"):
                    return 200, {"code": "pair-code", "expires_in": 300}
                return 200, {}

        runtime = Path(self.temp.name) / "proposal-runtime"
        runtime.mkdir()
        docker = FakeDocker()
        calls = []

        def proposal(arguments):
            calls.append(arguments)
            return "recorded proposal"

        session = runner.Session(
            self.draft.resolve(),
            host_port=43210,
            docker=docker,
            http=UnauthorizedHttp(),
            runtime=runtime,
            tools=False,
            proposal=proposal,
        )
        self.addCleanup(session.close)
        with mock.patch.object(
            session, "_start_tools", side_effect=AssertionError("unexpected tools")
        ):
            ready = session.start()

        self.assertEqual(ready["url"], "http://127.0.0.1:43210/")
        self.assertIsNone(session.dispatch)
        self.assertIsNotNone(session.proposal_server)
        tools = session.proposal_server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )["result"]["tools"]
        self.assertEqual(
            [tool["name"] for tool in tools],
            ["propose_phone_write"],
        )
        content = session.proposal_server._dispatch(
            "propose_phone_write", {"tag": "local-0.3.0-local.1a2b3c4d"}
        )
        self.assertEqual(
            content,
            [{"type": "text", "text": "recorded proposal"}],
        )
        self.assertEqual(
            calls,
            [{"tag": "local-0.3.0-local.1a2b3c4d"}],
        )
        with self.assertRaises(ValueError):
            session.proposal_server._dispatch("flash", {"tag": "local-0.3.0"})

        config = json.loads((runtime / "opencode.json").read_text(encoding="utf-8"))
        self.assertIn("crabit-app-workshop", config["mcp"]["servers"])
        actions = {entry["action"] for entry in config["permissions"]}
        self.assertIn("crabit-app-workshop_propose_phone_write", actions)
        self.assertNotIn("crabit_app_workshop_flash", actions)
        self.assertNotIn("crabit-app-workshop_publish", actions)
        self.assertNotIn("crabit-app-workshop_preview", actions)

        run = next(
            call
            for call in docker.calls
            if call[0] == "run" and "serve" in call
        )
        command = " ".join(run)
        self.assertIn("lan_chat_instructions.md", command)
        self.assertIn("opencode.json", command)
        self.assertNotIn("author_instructions.md", command)
        self.assertNotIn("author_policy.json", command)

    def test_freeze_command_validation(self):
        version = self.draft.parent / "version-1"
        version.mkdir()
        snapshot, image_id = runner.parse_freeze_command(
            {"snapshot": str(version / "snapshot"), "sdk_image_id": IMAGE_ID},
            self.draft.resolve(),
            REPO_ROOT,
        )
        self.assertEqual(snapshot.name, "snapshot")
        self.assertEqual(image_id, IMAGE_ID)
        with self.assertRaises(runner.RunnerError):
            runner.parse_freeze_command(
                {"snapshot": "snap", "sdk_image_id": IMAGE_ID},
                self.draft,
                REPO_ROOT,
            )
        with self.assertRaises(runner.RunnerError):
            runner.parse_freeze_command(
                {"snapshot": str(version / "snapshot"), "sdk_image_id": "local:tag"},
                self.draft,
                REPO_ROOT,
            )
        with self.assertRaises(runner.RunnerError):
            runner.parse_freeze_command(
                {"snapshot": str(version / "candidate"), "sdk_image_id": IMAGE_ID},
                self.draft,
                REPO_ROOT,
            )
        nested = self.draft.parent / "a" / "b"
        nested.mkdir(parents=True)
        with self.assertRaises(runner.RunnerError):
            runner.parse_freeze_command(
                {"snapshot": str(nested / "snapshot"), "sdk_image_id": IMAGE_ID},
                self.draft,
                REPO_ROOT,
            )
        with self.assertRaises(runner.RunnerError):
            runner.parse_freeze_command(
                {"snapshot": str(self.draft / "snapshot"), "sdk_image_id": IMAGE_ID},
                self.draft,
                REPO_ROOT,
            )
        existing = version / "snapshot"
        existing.mkdir()
        with self.assertRaises(runner.RunnerError):
            runner.parse_freeze_command(
                {"snapshot": str(existing), "sdk_image_id": IMAGE_ID},
                self.draft,
                REPO_ROOT,
            )

    def test_freeze_fails_closed_without_the_workshop_helper(self):
        missing = Path(self.temp.name) / "missing-workspace.py"
        with mock.patch.object(runner, "WORKSPACE_SCRIPT", missing):
            with self.assertRaises(runner.RunnerError) as caught:
                runner.freeze_snapshot(
                    self.draft,
                    Path(self.temp.name) / "version-1" / "snapshot",
                    IMAGE_ID,
                    repo_root=REPO_ROOT,
                )
        self.assertIn("workspace.py", str(caught.exception))

    def test_http_json_posts_bounded_json_with_basic_auth(self):
        opener = FakeOpener()
        session_id = "ses" + "a" * 24
        with mock.patch.object(runner, "_OPENER", opener):
            status, value = runner.http_json(
                "http://127.0.0.1:1/api/session",
                method="POST",
                password="secret-value",
                body={"id": session_id, "model": {"id": "m", "providerID": "p"}},
            )
        self.assertEqual((status, value), (200, {"ok": True}))
        self.assertEqual(
            json.loads(opener.request.data),
            {"id": session_id, "model": {"id": "m", "providerID": "p"}},
        )
        self.assertEqual(opener.request.get_header("Content-type"), "application/json")
        self.assertTrue(opener.request.get_header("Authorization").startswith("Basic "))
        self.assertNotIn("secret-value", opener.request.full_url)

    def test_redaction_hides_credential_shapes(self):
        text = runner.redact("boom OPENCODE_PASSWORD=abc123 Authorization: Basic Zm9v")
        self.assertNotIn("abc123", text)
        self.assertNotIn("Zm9v", text)
        session = self.session()
        self.assertNotIn(session.password, session.redact("failed with " + session.password))

    def test_freeze_always_unpauses_after_failure(self):
        docker = FakeDocker()
        session = self.session(docker=docker)
        failure = runner.RunnerError("snapshot failed")
        with mock.patch.object(runner, "freeze_snapshot", side_effect=failure):
            result = session.freeze(Path(self.temp.name) / "snap", IMAGE_ID)
        self.assertFalse(result["ok"])
        self.assertIn("snapshot failed", result["error"])
        calls = [call[0] for call in docker.calls]
        self.assertIn("pause", calls)
        self.assertIn("unpause", calls)
        self.assertLess(calls.index("pause"), calls.index("unpause"))
        self.assertFalse(session.paused)

    def test_freeze_always_unpauses_after_success(self):
        docker = FakeDocker()
        session = self.session(docker=docker)
        receipt = {"app_sha256": "b" * 64, "sdk_image_id": IMAGE_ID}
        with mock.patch.object(runner, "freeze_snapshot", return_value=receipt):
            result = session.freeze(Path(self.temp.name) / "snap", IMAGE_ID)
        self.assertEqual(result, {"ok": True, **receipt})
        self.assertFalse(session.paused)

    def test_freeze_refuses_a_busy_session_without_pausing(self):
        docker = FakeDocker()
        session = self.session(docker=docker, http=FakeHttp({"ses1": {"type": "running"}}))
        result = session.freeze(Path(self.temp.name) / "snap", IMAGE_ID)
        self.assertFalse(result["ok"])
        self.assertIn("busy", result["error"])
        self.assertNotIn("pause", [call[0] for call in docker.calls])

    def test_freeze_refuses_when_the_container_cannot_pause(self):
        docker = FakeDocker(failing={"pause"})
        session = self.session(docker=docker)
        result = session.freeze(Path(self.temp.name) / "snap", IMAGE_ID)
        self.assertFalse(result["ok"])
        self.assertIn("pause", result["error"])
        self.assertFalse(session.paused)

    def test_freeze_receipt_must_match_the_requested_sdk_image(self):
        receipt = {
            "ok": True,
            "app_sha256": "c" * 64,
            "sdk_image_id": "sha256:" + "d" * 64,
        }
        with mock.patch.object(runner, "_run_json", return_value=receipt):
            with self.assertRaises(runner.RunnerError):
                runner.freeze_snapshot(self.draft, Path("snap"), IMAGE_ID, repo_root=REPO_ROOT)

    def test_freeze_receipt_rejects_a_bad_digest(self):
        receipt = {"ok": True, "app_sha256": "not-a-digest", "sdk_image_id": IMAGE_ID}
        with mock.patch.object(runner, "_run_json", return_value=receipt):
            with self.assertRaises(runner.RunnerError):
                runner.freeze_snapshot(self.draft, Path("snap"), IMAGE_ID, repo_root=REPO_ROOT)

    def test_stdin_protocol(self):
        session = self.session()
        self.assertFalse(json.loads(json.dumps(runner.handle_line(session, "not json")))["ok"])
        self.assertFalse(runner.handle_line(session, json.dumps({"command": "wat"}))["ok"])
        self.assertEqual(
            runner.handle_line(session, json.dumps({"command": "stop"})),
            {"ok": True, "stopped": True},
        )
        pair = runner.handle_line(session, json.dumps({"command": "pair"}))
        self.assertTrue(pair["ok"])
        self.assertTrue(pair["pair_url"].startswith(session.url + "auth/connect/"))
        status = runner.handle_line(session, json.dumps({"command": "status"}))
        self.assertTrue(status["ok"])
        self.assertFalse(status["paused"])


class ProjectSessionTests(unittest.TestCase):
    """A project session is one writable project draft."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "session-abc"
        self.draft = self.root / "project"
        self.app = self.draft / runner.APP_REAL_RELATIVE
        self.app.mkdir(parents=True)
        (self.root / "stage.json").write_text("{}", encoding="utf-8")
        (self.app / "app_clock.h").write_text("// draft", encoding="utf-8")

    def test_project_session_is_detected_and_needs_the_draft_tree(self):
        self.assertEqual(runner.project_session(self.root), (self.draft,))
        self.assertIsNone(runner.project_session(self.root / "project"))
        (self.app / "app_clock.h").unlink()
        with self.assertRaises(runner.RunnerError):
            runner.project_session(self.root)

    def test_project_mounts_the_whole_draft_writable(self):
        command = runner.build_run_command(
            self.root.resolve(),
            name="workshop-test",
            host_port=0,
            password_file=Path(self.temp.name) / "password.env",
            repo_root=REPO_ROOT,
            user="1000:1000",
            data_volume="workshop-data",
        )
        mounts = [command[index + 1] for index, value in enumerate(command) if value == "--mount"]
        self.assertIn(f"type=bind,src={self.draft.resolve()},dst=/workspace", mounts)
        self.assertFalse(any(mount.endswith(",readonly") and "dst=/workspace" in mount for mount in mounts))

    def test_project_session_uses_the_draft_for_its_container_user(self):
        session = runner.Session(self.root)
        self.assertIsNotNone(session.project)
        self.assertEqual(session.project, (self.draft,))
        self.assertEqual(session.repo_root, REPO_ROOT)
        self.assertTrue(session.user)

    def test_project_validation_uses_the_draft_permissions(self):
        with mock.patch.object(runner, "container_user", return_value="1000:1000") as user:
            self.assertEqual(runner.validate_draft(self.root, REPO_ROOT), self.root.resolve())
        user.assert_called_once_with(self.draft)

    def test_project_freeze_uses_the_nested_layout_and_routing(self):
        version = self.root / "version-1"
        version.mkdir()
        receipt = {"ok": True, "app_sha256": "e" * 64, "sdk_image_id": IMAGE_ID}
        captured = {}

        def run(command, *, cwd, timeout):
            captured["command"] = command
            return receipt

        with mock.patch.object(runner, "_run_json", side_effect=run):
            result = runner.freeze_snapshot(
                self.root, version / "snapshot", IMAGE_ID, repo_root=REPO_ROOT
            )
        self.assertEqual(result["app_sha256"], "e" * 64)
        self.assertIn("project-freeze", captured["command"])
        self.assertEqual(captured["command"][-1], IMAGE_ID)

    def test_freeze_helper_never_inherits_the_caller_stdin(self):
        version = self.root / "version-1"
        version.mkdir()
        seen = {}
        receipt = {"ok": True, "app_sha256": "e" * 64, "sdk_image_id": IMAGE_ID}
        completed = SimpleNamespace(
            returncode=0, stdout=json.dumps(receipt) + "\n", stderr=""
        )

        def run(command, **kwargs):
            seen.update(kwargs)
            return completed

        with mock.patch.object(runner.subprocess, "run", side_effect=run):
            runner.freeze_snapshot(
                self.root, version / "snapshot", IMAGE_ID, repo_root=REPO_ROOT
            )
        # The App's LAN control pipe is read by the backend in another thread;
        # an inherited stdin handle made the Windows helper block.
        self.assertIs(seen["stdin"], runner.subprocess.DEVNULL)

    def test_project_freeze_path_stays_in_a_session_version_directory(self):
        version = self.root / "version-1"
        version.mkdir()
        snapshot, image = runner.parse_freeze_command(
            {"snapshot": str(version / "snapshot"), "sdk_image_id": IMAGE_ID},
            self.root,
            REPO_ROOT,
        )
        self.assertEqual(snapshot, version / "snapshot")
        self.assertEqual(image, IMAGE_ID)
        inside = self.draft / "version-1"
        inside.mkdir()
        with self.assertRaises(runner.RunnerError):
            runner.parse_freeze_command(
                {"snapshot": str(inside / "snapshot"), "sdk_image_id": IMAGE_ID},
                self.root,
                REPO_ROOT,
            )
        other = Path(self.temp.name) / "other" / "version-1"
        other.mkdir(parents=True)
        with self.assertRaises(runner.RunnerError):
            runner.parse_freeze_command(
                {"snapshot": str(other / "snapshot"), "sdk_image_id": IMAGE_ID},
                self.root,
                REPO_ROOT,
            )


if __name__ == "__main__":
    unittest.main()
