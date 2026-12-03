import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import provision_sdk as provision  # noqa: E402

LOADER = b"fixed-realtek-ram-loader"
IMAGE = "sha256:" + "a" * 64
AUX_BASE = "sha256:" + "b" * 64
AUX_AUTHOR = "sha256:" + "c" * 64
OTHER = "sha256:" + "d" * 64
CONFIG = "e" * 64
CONTAINER = "f" * 64
PROGRESS = provision.PROGRESS_PREFIX


def _result(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(
        [], returncode, stdout.encode("utf-8"), stderr.encode("utf-8")
    )


class FakeDocker:
    def __init__(
        self,
        *,
        existing=None,
        tags=None,
        images=None,
        build_id=IMAGE,
        build_returncode=0,
        build_stderr="",
        build_lines=(),
        loader=LOADER,
        container=CONTAINER,
        loads=None,
    ):
        self.images = {}
        if existing is not None:
            self._register(existing[0], existing[0], existing[1])
        for reference, (image_id, label) in (tags or {}).items():
            self._register(reference, image_id, label)
        for image_id, label in (images or {}).items():
            self._register(image_id, image_id, label)
        self.build_id = build_id
        self.build_returncode = build_returncode
        self.build_stderr = build_stderr
        self.build_lines = list(build_lines)
        self.loader = loader
        self.container = container
        self.loads = dict(loads or {})
        self.calls = []

    def _register(self, reference, image_id, label):
        self.images[reference] = (image_id, label)

    def run(self, arguments, *, timeout=None, on_stderr=None):
        arguments = tuple(arguments)
        self.calls.append(arguments)
        if arguments[:2] == ("image", "inspect"):
            state = self.images.get(arguments[-1])
            if state is None:
                return _result(1, stderr="No such image")
            image, label = state
            return _result(0, f"{image}\n{label}\n")
        if arguments[0] == "build":
            for line in self.build_lines:
                if on_stderr is not None:
                    on_stderr(line)
            if self.build_returncode:
                return _result(self.build_returncode, stderr=self.build_stderr)
            label = arguments[arguments.index("--label") + 1].split("=", 1)[1]
            tag = arguments[arguments.index("--tag") + 1]
            self._register(tag, self.build_id, label)
            self._register(self.build_id, self.build_id, label)
            return _result(stderr="\n".join(self.build_lines))
        if arguments[0] == "load":
            archive = arguments[arguments.index("--input") + 1]
            image_id, label, lines = self.loads[archive]
            for line in lines:
                if on_stderr is not None:
                    on_stderr(line)
            self._register(image_id, image_id, label)
            return _result(0, stderr="\n".join(lines))
        if arguments[0] == "create":
            return _result(0, self.container + "\n")
        if arguments[0] == "cp":
            Path(arguments[2]).write_bytes(self.loader)
            return _result()
        if arguments[0] == "rm":
            return _result()
        raise AssertionError(f"unexpected docker call: {arguments}")

    def calls_starting(self, *prefix):
        return [call for call in self.calls if call[: len(prefix)] == prefix]


def _context(tmp_path):
    root = tmp_path / "sdk-build-context"
    (root / "sdk" / "container").mkdir(parents=True)
    (root / "sdk" / "container" / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (root / "sdk" / "container" / "entrypoint.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (root / "README.md").write_text("readme\n", encoding="utf-8")
    return root


def _cached_sdk(root, *, image=IMAGE, label=None):
    fingerprint = label if label is not None else provision.context_fingerprint(root)
    tag = provision.image_tag(provision.context_fingerprint(root))
    return FakeDocker(existing=(image, fingerprint), tags={tag: (image, fingerprint)})


def _add(archive, name, data):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    archive.addfile(info, io.BytesIO(data))


def _archive(
    tmp_path,
    name="workshop-sdk.tar.gz",
    *,
    repo_tags=None,
    config=CONFIG,
    index_digest=None,
    annotations=None,
    repositories=None,
    include_index=True,
):
    path = tmp_path / name
    manifest = [{"Config": f"blobs/sha256/{config}", "RepoTags": repo_tags, "Layers": []}]
    with tarfile.open(path, "w:gz") as archive:
        _add(archive, "manifest.json", json.dumps(manifest).encode("utf-8"))
        if include_index:
            descriptor = {
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "digest": index_digest or "sha256:" + config,
                "size": 1,
            }
            if annotations is not None:
                descriptor["annotations"] = annotations
            index = {"schemaVersion": 2, "manifests": [descriptor]}
            _add(archive, "index.json", json.dumps(index).encode("utf-8"))
        if repositories is not None:
            _add(archive, "repositories", json.dumps(repositories).encode("utf-8"))
        _add(archive, f"blobs/sha256/{config}", b"{}")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _progress_messages(stderr):
    messages = []
    for line in stderr.splitlines():
        if not line.startswith(PROGRESS):
            continue
        data = json.loads(line[len(PROGRESS) :])
        assert isinstance(data, dict)
        assert set(data) == {"message"}
        assert isinstance(data["message"], str)
        assert data["message"]
        assert len(data["message"]) <= 300
        messages.append(data["message"])
    return messages


@pytest.fixture
def loader_pin(monkeypatch):
    monkeypatch.setattr(provision, "LOADER_SHA256", hashlib.sha256(LOADER).hexdigest())
    monkeypatch.setattr(provision, "LOADER_BYTES", len(LOADER))


def test_pinned_loader_is_the_measured_vendor_binary():
    assert (
        provision.LOADER_SHA256
        == "9307121385cb390dfd2da64da2c6c515f17b5a9556b3d04021487c9b9f220b55"
    )
    assert provision.LOADER_BYTES == 4688
    assert provision.LOADER_CONTAINER_PATH == (
        "/opt/arduino/packages/realtek/tools/ameba_d_tools/1.1.3/"
        "tools/linux/image_tool/imgtool_flashloader_amebad.bin"
    )


def test_fingerprint_is_content_addressed_and_names_one_private_tag(tmp_path):
    root = _context(tmp_path)
    first = provision.context_fingerprint(root)
    assert first == provision.context_fingerprint(root)
    tag = provision.image_tag(first)
    assert tag == f"crabit-sdk-a7:{first[:24]}"
    assert provision.image_tag(first) == tag

    (root / "README.md").write_text("changed\n", encoding="utf-8")
    second = provision.context_fingerprint(root)
    assert second != first
    assert provision.image_tag(second) != tag


def test_first_run_builds_only_the_context_tag_and_extracts_the_loader(tmp_path, loader_pin):
    root = _context(tmp_path)
    fake = FakeDocker(build_lines=["#5 [2/3] RUN echo"])
    lines = []

    result = provision.provision(root, tmp_path / "sdk-tools", docker=fake, log=lines.append)

    fingerprint = provision.context_fingerprint(root)
    tag = provision.image_tag(fingerprint)
    loader = Path(result["flashloader"])
    assert result["image"] == IMAGE
    assert loader == (tmp_path / "sdk-tools" / provision.LOADER_NAME).resolve()
    assert loader.read_bytes() == LOADER

    builds = fake.calls_starting("build")
    assert len(builds) == 1
    build = builds[0]
    assert build[:2] == ("build", "--file")
    assert build[2] == str(root / provision.DOCKERFILE)
    assert build[3:5] == ("--label", f"{provision.IMAGE_LABEL}={fingerprint}")
    assert build[5:7] == ("--tag", tag)
    assert build[-1] == str(root)
    assert build.count("--tag") == 1

    creates = fake.calls_starting("create")
    assert creates == [("create", IMAGE)]
    copies = fake.calls_starting("cp")
    assert len(copies) == 1
    assert copies[0][1] == f"{CONTAINER}:{provision.LOADER_CONTAINER_PATH}"
    scratch = Path(copies[0][2])
    assert scratch.parent == tmp_path / "sdk-tools"
    assert scratch.name.startswith(f".{provision.LOADER_NAME}.")
    assert scratch.suffix == ".part"
    assert not scratch.exists()
    assert fake.calls_starting("rm", "--force") == [("rm", "--force", CONTAINER)]
    assert not fake.calls_starting("image", "rm")
    assert not fake.calls_starting("image", "prune")
    assert lines
    assert "Docker：#5 [2/3] RUN echo" in lines


def test_legal_image_and_loader_are_reused_without_building_or_extracting(tmp_path, loader_pin):
    root = _context(tmp_path)
    fake = _cached_sdk(root)
    data = tmp_path / "sdk-tools"
    data.mkdir()
    target = data / provision.LOADER_NAME
    target.write_bytes(LOADER)

    result = provision.provision(root, data, docker=fake, log=lambda line: None)

    assert result == {"image": IMAGE, "flashloader": str(target.resolve())}
    assert not fake.calls_starting("build")
    assert not fake.calls_starting("create")
    assert not fake.calls_starting("cp")
    assert not fake.calls_starting("rm")


def test_existing_tag_from_another_context_is_not_overwritten(tmp_path):
    root = _context(tmp_path)
    tag = provision.image_tag(provision.context_fingerprint(root))
    fake = FakeDocker(
        existing=(IMAGE, "f" * 64),
        tags={tag: (IMAGE, "f" * 64)},
    )

    with pytest.raises(provision.ProvisionError, match="拒绝覆盖"):
        provision.provision(root, tmp_path / "sdk-tools", docker=fake)

    assert not fake.calls_starting("build")
    assert not fake.calls_starting("rm")
    assert not fake.calls_starting("image", "rm")


def test_invalid_image_id_is_rejected(tmp_path):
    root = _context(tmp_path)
    tag = provision.image_tag(provision.context_fingerprint(root))
    fake = FakeDocker(
        existing=("crabit-sdk-a7:local", provision.context_fingerprint(root)),
        tags={tag: ("crabit-sdk-a7:local", provision.context_fingerprint(root))},
    )

    with pytest.raises(provision.ProvisionError, match="镜像 ID"):
        provision.provision(root, tmp_path / "sdk-tools", docker=fake)

    assert not fake.calls_starting("build")


def test_wrong_loader_keeps_the_target_absent_and_removes_the_container(tmp_path, loader_pin):
    root = _context(tmp_path)
    fake = _cached_sdk(root)
    fake.loader = b"x" * len(LOADER)

    with pytest.raises(provision.ProvisionError, match="SHA-256"):
        provision.provision(root, tmp_path / "sdk-tools", docker=fake)

    assert not (tmp_path / "sdk-tools" / provision.LOADER_NAME).exists()
    assert fake.calls_starting("rm", "--force") == [("rm", "--force", CONTAINER)]


def test_truncated_loader_is_rejected(tmp_path, loader_pin):
    root = _context(tmp_path)
    fake = _cached_sdk(root)
    fake.loader = LOADER[:-1]

    with pytest.raises(provision.ProvisionError, match="大小"):
        provision.provision(root, tmp_path / "sdk-tools", docker=fake)


def test_build_failure_stops_before_extraction(tmp_path):
    root = _context(tmp_path)
    fake = FakeDocker(build_returncode=1, build_stderr="boom")

    with pytest.raises(provision.ProvisionError, match="boom"):
        provision.provision(root, tmp_path / "sdk-tools", docker=fake)

    assert not fake.calls_starting("create")
    assert not fake.calls_starting("cp")
    assert not fake.calls_starting("rm")
    assert not (tmp_path / "sdk-tools").exists()


def test_context_without_the_fixed_dockerfile_is_rejected(tmp_path):
    root = _context(tmp_path)
    (root / provision.DOCKERFILE).unlink()
    fake = FakeDocker()

    with pytest.raises(provision.ProvisionError, match="Dockerfile"):
        provision.provision(root, tmp_path / "sdk-tools", docker=fake)

    assert fake.calls == []


def test_cli_prints_one_json_line_and_diagnostics_to_stderr(tmp_path, capsys, loader_pin):
    root = _context(tmp_path)
    fake = FakeDocker()

    assert provision.main([str(root), str(tmp_path / "sdk-tools")], docker=fake) == 0

    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert len(lines) == 1
    data = json.loads(lines[0])
    assert set(data) == {"image", "flashloader"}
    assert data["image"] == IMAGE
    assert Path(data["flashloader"]).read_bytes() == LOADER
    messages = _progress_messages(captured.err)
    assert any("构建 SDK 镜像" in message for message in messages)


def test_cli_reports_failure_on_stderr_without_json(tmp_path, capsys):
    root = _context(tmp_path)
    fake = FakeDocker(build_returncode=1, build_stderr="build exploded")

    assert provision.main([str(root), str(tmp_path / "sdk-tools")], docker=fake) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "准备 SDK 失败" in captured.err
    assert "build exploded" in captured.err


def test_cli_scrubs_credentials_from_raw_failure_output(tmp_path, capsys):
    root = _context(tmp_path)
    fake = FakeDocker(
        build_returncode=1,
        build_stderr=(
            "build exploded https://user:secret@example.invalid token=abc "
            "Authorization: Bearer supersecret"
        ),
    )

    assert provision.main([str(root), str(tmp_path / "sdk-tools")], docker=fake) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "build exploded" in captured.err
    assert "secret" not in captured.err
    assert "token=abc" not in captured.err
    assert "supersecret" not in captured.err


def test_offline_sdk_cached_image_skips_archive_hash_and_build(tmp_path, loader_pin):
    root = _context(tmp_path)
    fingerprint = provision.context_fingerprint(root)
    fake = FakeDocker(existing=(IMAGE, fingerprint))
    archive = tmp_path / "missing-workshop-sdk.tar.gz"

    result = provision.provision(
        root,
        tmp_path / "sdk-tools",
        offline_image=archive,
        offline_image_sha256="0" * 64,
        offline_image_id=IMAGE,
        docker=fake,
        log=lambda line: None,
    )

    assert result["image"] == IMAGE
    assert not fake.calls_starting("load")
    assert not fake.calls_starting("build")
    assert not fake.calls_starting("pull")


def test_offline_sdk_accepts_id_only_archive_with_index_digest(
    tmp_path, loader_pin
):
    root = _context(tmp_path)
    fingerprint = provision.context_fingerprint(root)
    archive, digest = _archive(
        tmp_path,
        repo_tags=None,
        config=CONFIG,
        index_digest=IMAGE,
    )
    fake = FakeDocker(
        loads={
            str(archive): (
                IMAGE,
                fingerprint,
                ["Loading layer", f"Loaded image ID: {IMAGE}"],
            )
        }
    )
    lines = []

    result = provision.provision(
        root,
        tmp_path / "sdk-tools",
        offline_image=archive,
        offline_image_sha256=digest,
        offline_image_id=IMAGE,
        docker=fake,
        log=lines.append,
    )

    assert result["image"] == IMAGE
    assert fake.calls_starting("load", "--input", str(archive))
    assert not fake.calls_starting("build")
    assert not fake.calls_starting("pull")
    assert any("校验离线 SDK 镜像归档" in line for line in lines)
    assert "Docker：Loading layer" in lines


def test_offline_sdk_accepts_classic_manifest_without_index(tmp_path, loader_pin):
    root = _context(tmp_path)
    fingerprint = provision.context_fingerprint(root)
    archive, digest = _archive(
        tmp_path,
        repo_tags=None,
        include_index=False,
    )
    fake = FakeDocker(
        loads={
            str(archive): (
                IMAGE,
                fingerprint,
                [f"Loaded image ID: {IMAGE}"],
            )
        }
    )

    result = provision.provision(
        root,
        tmp_path / "sdk-tools",
        offline_image=archive,
        offline_image_sha256=digest,
        offline_image_id=IMAGE,
        docker=fake,
        log=lambda line: None,
    )

    assert result["image"] == IMAGE
    assert fake.calls_starting("load", "--input", str(archive))


def test_offline_sdk_does_not_fall_back_to_archive_config_id(tmp_path):
    root = _context(tmp_path)
    fingerprint = provision.context_fingerprint(root)
    config_id = "sha256:" + CONFIG
    archive, digest = _archive(tmp_path, config=CONFIG, index_digest=IMAGE)
    fake = FakeDocker(
        loads={
            str(archive): (
                config_id,
                fingerprint,
                [f"Loaded image ID: {config_id}"],
            )
        }
    )

    with pytest.raises(provision.ProvisionError, match=config_id):
        provision.provision(
            root,
            tmp_path / "sdk-tools",
            offline_image=archive,
            offline_image_sha256=digest,
            offline_image_id=IMAGE,
            docker=fake,
        )

    assert not fake.calls_starting("build")
    assert not fake.calls_starting("pull")


def test_offline_sdk_rejects_archive_hash_mismatch_without_building(tmp_path):
    root = _context(tmp_path)
    archive, _ = _archive(tmp_path)
    fake = FakeDocker()

    with pytest.raises(provision.ProvisionError, match="SHA-256"):
        provision.provision(
            root,
            tmp_path / "sdk-tools",
            offline_image=archive,
            offline_image_sha256="0" * 64,
            offline_image_id=IMAGE,
            docker=fake,
        )

    assert not fake.calls_starting("load")
    assert not fake.calls_starting("build")
    assert not fake.calls_starting("pull")


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"repo_tags": ["crabit-sdk-a7:local"]}, "标签"),
        (
            {"annotations": {"org.opencontainers.image.ref.name": "crabit-sdk-a7:local"}},
            "引用标签",
        ),
        ({"repositories": {"crabit-sdk-a7": {"local": "sha256:" + CONFIG}}}, "标签"),
    ],
)
def test_offline_sdk_rejects_tagged_or_repository_archives(tmp_path, kwargs, message):
    root = _context(tmp_path)
    archive, digest = _archive(tmp_path, **kwargs)
    fake = FakeDocker()

    with pytest.raises(provision.ProvisionError, match=message):
        provision.provision(
            root,
            tmp_path / "sdk-tools",
            offline_image=archive,
            offline_image_sha256=digest,
            offline_image_id=IMAGE,
            docker=fake,
        )

    assert not fake.calls_starting("load")
    assert not fake.calls_starting("build")


def test_offline_sdk_rejects_archive_without_a_single_image_manifest(tmp_path):
    root = _context(tmp_path)
    archive, digest = _archive(tmp_path)
    with tarfile.open(archive, "w:gz") as replacement:
        _add(replacement, "manifest.json", b"[]")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    fake = FakeDocker()

    with pytest.raises(provision.ProvisionError, match="一个镜像"):
        provision.provision(
            root,
            tmp_path / "sdk-tools",
            offline_image=archive,
            offline_image_sha256=digest,
            offline_image_id=IMAGE,
            docker=fake,
        )

    assert not fake.calls_starting("load")


def test_offline_sdk_rejects_a_different_loaded_image_id(tmp_path):
    root = _context(tmp_path)
    archive, digest = _archive(tmp_path)
    fake = FakeDocker(
        loads={
            str(archive): (
                OTHER,
                provision.context_fingerprint(root),
                [f"Loaded image ID: {OTHER}"],
            )
        }
    )

    with pytest.raises(provision.ProvisionError, match=OTHER) as error:
        provision.provision(
            root,
            tmp_path / "sdk-tools",
            offline_image=archive,
            offline_image_sha256=digest,
            offline_image_id=IMAGE,
            docker=fake,
        )

    assert "找不到离线 SDK 镜像" in str(error.value)
    assert not fake.calls_starting("build")
    assert not fake.calls_starting("pull")


def test_offline_sdk_cached_image_with_wrong_context_label_is_rejected(tmp_path):
    root = _context(tmp_path)
    fake = FakeDocker(existing=(IMAGE, "f" * 64))

    with pytest.raises(provision.ProvisionError, match="上下文标签"):
        provision.provision(
            root,
            tmp_path / "sdk-tools",
            offline_image=tmp_path / "missing.tar",
            offline_image_sha256="0" * 64,
            offline_image_id=IMAGE,
            docker=fake,
        )

    assert not fake.calls_starting("load")
    assert not fake.calls_starting("build")


def test_offline_sdk_requires_pinned_absolute_values(tmp_path):
    root = _context(tmp_path)
    absolute = tmp_path / "workshop-sdk.tar.gz"
    cases = [
        (Path("workshop-sdk.tar.gz"), "0" * 64, IMAGE, "绝对路径"),
        (absolute, "", IMAGE, "SHA-256"),
        (absolute, "0" * 64, "sha256:abc", "镜像 ID"),
    ]
    for archive, digest, image_id, message in cases:
        fake = FakeDocker()
        with pytest.raises(provision.ProvisionError, match=message):
            provision.provision(
                root,
                tmp_path / "sdk-tools",
                offline_image=archive,
                offline_image_sha256=digest,
                offline_image_id=image_id,
                docker=fake,
            )
        assert fake.calls == []


def test_offline_sdk_requires_all_three_values_together(tmp_path):
    root = _context(tmp_path)
    fake = FakeDocker()

    with pytest.raises(provision.ProvisionError, match="同时"):
        provision.provision(
            root,
            tmp_path / "sdk-tools",
            offline_image=tmp_path / "workshop-sdk.tar.gz",
            docker=fake,
        )

    assert fake.calls == []


def test_offline_aux_cached_image_skips_archive_and_does_not_require_a_label(
    tmp_path, loader_pin
):
    root = _context(tmp_path)
    fingerprint = provision.context_fingerprint(root)
    fake = FakeDocker(existing=(IMAGE, fingerprint), images={AUX_BASE: ""})

    result = provision.provision(
        root,
        tmp_path / "sdk-tools",
        offline_image=tmp_path / "missing-sdk.tar",
        offline_image_sha256="0" * 64,
        offline_image_id=IMAGE,
        offline_aux_images=[(tmp_path / "missing-aux.tar", "0" * 64, AUX_BASE)],
        docker=fake,
        log=lambda line: None,
    )

    assert result["image"] == IMAGE
    assert not fake.calls_starting("load")
    assert not fake.calls_starting("build")


def test_offline_aux_uncached_image_loads_without_a_context_label(tmp_path, loader_pin):
    root = _context(tmp_path)
    fingerprint = provision.context_fingerprint(root)
    archive, digest = _archive(tmp_path, name="author-base.tar.gz")
    fake = FakeDocker(
        existing=(IMAGE, fingerprint),
        loads={
            str(archive): (
                AUX_BASE,
                "",
                ["Loading layer", f"Loaded image ID: {AUX_BASE}"],
            )
        },
    )
    lines = []

    result = provision.provision(
        root,
        tmp_path / "sdk-tools",
        offline_image=tmp_path / "missing-sdk.tar",
        offline_image_sha256="0" * 64,
        offline_image_id=IMAGE,
        offline_aux_images=[(archive, digest, AUX_BASE)],
        docker=fake,
        log=lines.append,
    )

    assert result == {
        "image": IMAGE,
        "flashloader": str((tmp_path / "sdk-tools" / provision.LOADER_NAME).resolve()),
    }
    assert fake.calls_starting("load", "--input", str(archive))
    assert any("离线辅助镜像" in line for line in lines)
    assert "Docker：Loading layer" in lines


def test_offline_sdk_and_two_aux_images_load_before_loader_extraction(tmp_path, loader_pin):
    root = _context(tmp_path)
    fingerprint = provision.context_fingerprint(root)
    sdk_archive, sdk_digest = _archive(tmp_path, name="workshop-sdk.tar.gz")
    base_archive, base_digest = _archive(tmp_path, name="author-base.tar.gz")
    author_archive, author_digest = _archive(tmp_path, name="author.tar.gz")
    fake = FakeDocker(
        loads={
            str(sdk_archive): (
                IMAGE,
                fingerprint,
                [f"Loaded image ID: {IMAGE}"],
            ),
            str(base_archive): (
                AUX_BASE,
                "",
                [f"Loaded image ID: {AUX_BASE}"],
            ),
            str(author_archive): (
                AUX_AUTHOR,
                "",
                [f"Loaded image ID: {AUX_AUTHOR}"],
            ),
        }
    )

    result = provision.provision(
        root,
        tmp_path / "sdk-tools",
        offline_image=sdk_archive,
        offline_image_sha256=sdk_digest,
        offline_image_id=IMAGE,
        offline_aux_images=[
            (base_archive, base_digest, AUX_BASE),
            (author_archive, author_digest, AUX_AUTHOR),
        ],
        docker=fake,
        log=lambda line: None,
    )

    assert result["image"] == IMAGE
    assert fake.calls_starting("load", "--input", str(sdk_archive))
    assert fake.calls_starting("load", "--input", str(base_archive))
    assert fake.calls_starting("load", "--input", str(author_archive))
    assert fake.calls_starting("create", IMAGE)


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"repo_tags": ["crabit-author:local"]}, "标签"),
        (
            {"annotations": {"io.containerd.image.name": "crabit-author:local"}},
            "引用标签",
        ),
    ],
)
def test_offline_aux_rejects_tagged_archives(tmp_path, kwargs, message):
    root = _context(tmp_path)
    fingerprint = provision.context_fingerprint(root)
    archive, digest = _archive(tmp_path, name="aux.tar.gz", **kwargs)
    fake = FakeDocker(existing=(IMAGE, fingerprint))

    with pytest.raises(provision.ProvisionError, match=message):
        provision.provision(
            root,
            tmp_path / "sdk-tools",
            offline_image=tmp_path / "missing-sdk.tar",
            offline_image_sha256="0" * 64,
            offline_image_id=IMAGE,
            offline_aux_images=[(archive, digest, AUX_BASE)],
            docker=fake,
        )

    assert not fake.calls_starting("load")


def test_offline_aux_rejects_hash_mismatch_and_relative_path(tmp_path):
    root = _context(tmp_path)
    fingerprint = provision.context_fingerprint(root)
    archive, _ = _archive(tmp_path, name="aux.tar.gz")
    fake = FakeDocker(existing=(IMAGE, fingerprint))

    with pytest.raises(provision.ProvisionError, match="SHA-256"):
        provision.provision(
            root,
            tmp_path / "sdk-tools",
            offline_image=tmp_path / "missing-sdk.tar",
            offline_image_sha256="0" * 64,
            offline_image_id=IMAGE,
            offline_aux_images=[(archive, "0" * 64, AUX_BASE)],
            docker=fake,
        )
    with pytest.raises(provision.ProvisionError, match="绝对路径"):
        provision.provision(
            root,
            tmp_path / "sdk-tools",
            offline_image=tmp_path / "missing-sdk.tar",
            offline_image_sha256="0" * 64,
            offline_image_id=IMAGE,
            offline_aux_images=[(Path("aux.tar.gz"), "0" * 64, AUX_BASE)],
            docker=fake,
        )


def test_cli_streams_prefixed_progress_and_keeps_result_shape(
    tmp_path, capsys, loader_pin
):
    root = _context(tmp_path)
    fingerprint = provision.context_fingerprint(root)
    sdk_archive, sdk_digest = _archive(tmp_path, name="workshop-sdk.tar.gz")
    base_archive, base_digest = _archive(tmp_path, name="author-base.tar.gz")
    author_archive, author_digest = _archive(tmp_path, name="author.tar.gz")
    fake = FakeDocker(
        loads={
            str(sdk_archive): (
                IMAGE,
                fingerprint,
                ["Loading layer", f"Loaded image ID: {IMAGE}"],
            ),
            str(base_archive): (
                AUX_BASE,
                "",
                [f"Loaded image ID: {AUX_BASE}"],
            ),
            str(author_archive): (
                AUX_AUTHOR,
                "",
                [f"Loaded image ID: {AUX_AUTHOR}"],
            ),
        }
    )

    assert (
        provision.main(
            [
                str(root),
                str(tmp_path / "sdk-tools"),
                "--offline-image",
                str(sdk_archive),
                "--offline-image-sha256",
                sdk_digest,
                "--offline-image-id",
                IMAGE,
                "--offline-aux-image",
                str(base_archive),
                base_digest,
                AUX_BASE,
                "--offline-aux-image",
                str(author_archive),
                author_digest,
                AUX_AUTHOR,
            ],
            docker=fake,
        )
        == 0
    )

    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert len(lines) == 1
    data = json.loads(lines[0])
    assert set(data) == {"image", "flashloader"}
    assert data["image"] == IMAGE
    messages = _progress_messages(captured.err)
    assert any("离线 SDK 镜像" in message for message in messages)
    assert any("离线辅助镜像" in message for message in messages)
    assert any(message == "Docker：Loading layer" for message in messages)
    assert not fake.calls_starting("build")
    assert not fake.calls_starting("pull")


def test_cli_scrubs_credentials_from_load_progress(tmp_path, capsys, loader_pin):
    root = _context(tmp_path)
    fingerprint = provision.context_fingerprint(root)
    archive, digest = _archive(tmp_path)
    fake = FakeDocker(
        loads={
            str(archive): (
                IMAGE,
                fingerprint,
                [
                    "Loading layer",
                    "https://user:secret@example.invalid token=abc",
                    f"Loaded image ID: {IMAGE}",
                ],
            )
        }
    )

    assert (
        provision.main(
            [
                str(root),
                str(tmp_path / "sdk-tools"),
                "--offline-image",
                str(archive),
                "--offline-image-sha256",
                digest,
                "--offline-image-id",
                IMAGE,
            ],
            docker=fake,
        )
        == 0
    )

    captured = capsys.readouterr()
    assert "secret" not in captured.err
    assert "token=abc" not in captured.err
