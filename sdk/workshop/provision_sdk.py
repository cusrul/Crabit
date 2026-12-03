from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import threading
import uuid

DOCKERFILE = Path("sdk") / "container" / "Dockerfile"
IMAGE_REPOSITORY = "crabit-sdk-a7"
IMAGE_LABEL = "crabit.sdk.context"
LOADER_NAME = "imgtool_flashloader_amebad.bin"
LOADER_CONTAINER_PATH = (
    "/opt/arduino/packages/realtek/tools/ameba_d_tools/1.1.3/"
    "tools/linux/image_tool/imgtool_flashloader_amebad.bin"
)
LOADER_SHA256 = "9307121385cb390dfd2da64da2c6c515f17b5a9556b3d04021487c9b9f220b55"
LOADER_BYTES = 4688
TAG_DIGITS = 24
BUILD_TIMEOUT = 27 * 60
LOAD_TIMEOUT = 27 * 60
EXTRACT_TIMEOUT = 120
INSPECT_TIMEOUT = 60
STDERR_TAIL_BYTES = 64 * 1024
MANIFEST_LIMIT_BYTES = 1024 * 1024
PROGRESS_PREFIX = "CRABIT_SDK_PROGRESS "
PROGRESS_LIMIT = 280
ERROR_LIMIT = 4000
SHA256_HEX = re.compile(r"[0-9a-f]{64}")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
CONTAINER_ID = re.compile(r"[0-9a-f]{12,64}")
LOADED_IMAGE_ID = re.compile(r"Loaded image ID:\s*(sha256:[0-9a-f]{64})")
ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
URL_CREDENTIALS = re.compile(r"(?i)\b(https?://)[^/\s@]+@")
TOKEN_ASSIGNMENT = re.compile(
    r"(?i)\b(token|password|passwd|secret|authorization)\s*[:=]\s*\S+"
)
BEARER = re.compile(r"(?i)\bbearer\s+\S+")
DOCKER_STEP = re.compile(r"^(?:#\d+\s|Step\s+\d+/\d+\s|--->\s)")
REFERENCE_ANNOTATIONS = frozenset(
    {"org.opencontainers.image.ref.name", "io.containerd.image.name"}
)
INSPECT_FORMAT = '{{.Id}}\n{{if .Config.Labels}}{{index .Config.Labels "%s"}}{{end}}' % IMAGE_LABEL


class ProvisionError(RuntimeError):
    pass


def _clip(text, limit):
    text = str(text)
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def _tail_clip(text, limit):
    text = str(text)
    if len(text) <= limit:
        return text
    return "..." + text[-(limit - 3) :]


def _scrub(text):
    text = ANSI_ESCAPE.sub("", str(text))
    text = URL_CREDENTIALS.sub(r"\1***@", text)
    text = BEARER.sub("Bearer ***", text)
    return TOKEN_ASSIGNMENT.sub(r"\1=***", text)


def _progress(message):
    text = _clip(_scrub(message), PROGRESS_LIMIT).strip()
    if not text:
        return
    line = json.dumps({"message": text}, ensure_ascii=True, separators=(",", ":"))
    print(PROGRESS_PREFIX + line, file=sys.stderr, flush=True)


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Docker:
    def __init__(self, executable="docker"):
        self.executable = executable

    def run(self, arguments, *, timeout=None, on_stderr=None):
        if on_stderr is not None:
            return self._run_streaming(arguments, timeout, on_stderr)
        try:
            return subprocess.run(
                [self.executable, *arguments],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ProvisionError(f"Docker 操作超时：{' '.join(arguments)}") from exc
        except OSError as exc:
            raise ProvisionError(f"无法运行 Docker：{exc}") from exc

    def _run_streaming(self, arguments, timeout, on_stderr):
        try:
            process = subprocess.Popen(
                [self.executable, *arguments],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise ProvisionError(f"无法运行 Docker：{exc}") from exc
        stdout = bytearray()
        stderr = bytearray()

        def read_stdout():
            for chunk in iter(lambda: process.stdout.read(65536), b""):
                stdout.extend(chunk)

        def read_stderr():
            for raw in iter(process.stderr.readline, b""):
                stderr.extend(raw)
                if len(stderr) > STDERR_TAIL_BYTES:
                    del stderr[: len(stderr) - STDERR_TAIL_BYTES]
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line:
                    on_stderr(line)

        readers = [
            threading.Thread(target=read_stdout, daemon=True),
            threading.Thread(target=read_stderr, daemon=True),
        ]
        for reader in readers:
            reader.start()
        timed_out = False
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            process.kill()
            process.wait()
        finally:
            for reader in readers:
                reader.join(timeout=5)
            for stream in (process.stdout, process.stderr):
                try:
                    stream.close()
                except OSError:
                    pass
        if timed_out:
            raise ProvisionError(f"Docker 操作超时：{' '.join(arguments)}")
        return subprocess.CompletedProcess(
            [self.executable, *arguments],
            process.returncode,
            bytes(stdout),
            bytes(stderr),
        )


def _checked(docker, arguments, action, *, timeout, on_stderr=None):
    result = docker.run(arguments, timeout=timeout, on_stderr=on_stderr)
    if result.returncode:
        detail = _tail_clip(
            _scrub(result.stderr.decode("utf-8", "replace").strip()), ERROR_LIMIT
        )
        raise ProvisionError(f"{action}失败" + (f"：{detail}" if detail else ""))
    return result


def _docker_step(line, log):
    text = _scrub(line).strip()
    if DOCKER_STEP.match(text):
        log(f"Docker：{_clip(text, 220)}")


def _docker_load_line(line, log):
    text = _clip(_scrub(line).strip(), 220)
    if text:
        log(f"Docker：{text}")


def _digest_file(relative, path):
    return relative.encode("utf-8") + b"\0" + _sha256(path).encode("ascii") + b"\n"


def context_fingerprint(context):
    root = Path(context)
    if not root.is_dir():
        raise ProvisionError(f"SDK 构建上下文不是目录：{root}")
    entries = []
    for base, directories, files in os.walk(root, followlinks=False):
        for name in directories:
            if (Path(base) / name).is_symlink():
                raise ProvisionError(f"SDK 构建上下文包含重定向目录：{name}")
        for name in files:
            path = Path(base) / name
            if path.is_symlink():
                raise ProvisionError(f"SDK 构建上下文包含重定向文件：{path.relative_to(root)}")
            if not path.is_file():
                raise ProvisionError(f"SDK 构建上下文包含非普通文件：{path.relative_to(root)}")
            relative = path.relative_to(root).as_posix()
            entries.append((relative, path))
    entries.sort()
    digest = hashlib.sha256()
    for relative, path in entries:
        digest.update(_digest_file(relative, path))
    return digest.hexdigest()


def image_tag(fingerprint):
    if not SHA256_HEX.fullmatch(str(fingerprint)):
        raise ProvisionError("SDK 上下文指纹不合法")
    return f"{IMAGE_REPOSITORY}:{fingerprint[:TAG_DIGITS]}"


def _image_id(text):
    value = str(text).strip()
    if not IMAGE_ID.fullmatch(value):
        raise ProvisionError(f"Docker 没有返回合法的镜像 ID：{value}")
    return value


def _inspect(docker, tag):
    result = docker.run(
        ["image", "inspect", "--format", INSPECT_FORMAT, tag],
        timeout=INSPECT_TIMEOUT,
    )
    if result.returncode:
        return None
    lines = result.stdout.decode("utf-8", "replace").splitlines()
    if not lines:
        raise ProvisionError(f"Docker 没有返回镜像信息：{tag}")
    label = lines[1].strip() if len(lines) > 1 else ""
    return _image_id(lines[0]), label


def _prepare_image(docker, context, dockerfile, fingerprint, tag, log):
    state = _inspect(docker, tag)
    if state is not None:
        image, label = state
        if label != fingerprint:
            raise ProvisionError(f"已有镜像标签 {tag} 不属于当前 SDK 构建上下文，拒绝覆盖")
        log(f"复用已准备的 SDK 镜像 {tag}")
        return image

    log(f"构建 SDK 镜像 {tag}，首次运行可能需要数分钟")
    _checked(
        docker,
        [
            "build",
            "--file",
            str(dockerfile),
            "--label",
            f"{IMAGE_LABEL}={fingerprint}",
            "--tag",
            tag,
            str(context),
        ],
        "Docker 构建 SDK 镜像",
        timeout=BUILD_TIMEOUT,
        on_stderr=lambda line: _docker_step(line, log),
    )
    state = _inspect(docker, tag)
    if state is None:
        raise ProvisionError(f"构建完成后找不到 SDK 镜像：{tag}")
    image, label = state
    if label != fingerprint:
        raise ProvisionError(f"构建出的 SDK 镜像没有记录当前上下文指纹：{tag}")
    log(f"已构建 SDK 镜像 {tag}（{image}）")
    return image


def _offline_options(archive, digest, image_id):
    if archive is None and digest is None and image_id is None:
        return None
    if archive is None or digest is None or image_id is None:
        raise ProvisionError("离线 SDK 镜像必须同时提供归档、SHA-256 和镜像 ID")
    archive = Path(archive)
    if not archive.is_absolute():
        raise ProvisionError(f"离线 SDK 镜像归档必须是绝对路径：{archive}")
    digest = str(digest).strip()
    if not SHA256_HEX.fullmatch(digest):
        raise ProvisionError("离线 SDK 镜像归档 SHA-256 不合法")
    image_id = str(image_id).strip()
    if not IMAGE_ID.fullmatch(image_id):
        raise ProvisionError("离线 SDK 镜像 ID 不合法")
    return archive, digest, image_id


def _offline_aux_options(values):
    if not values:
        return []
    options = []
    for value in values:
        if not isinstance(value, (list, tuple)) or len(value) != 3:
            raise ProvisionError("离线辅助镜像必须同时提供归档、SHA-256 和镜像 ID")
        archive, digest, image_id = value
        if archive is None or digest is None or image_id is None:
            raise ProvisionError("离线辅助镜像必须同时提供归档、SHA-256 和镜像 ID")
        archive = Path(archive)
        if not archive.is_absolute():
            raise ProvisionError(f"离线辅助镜像归档必须是绝对路径：{archive}")
        digest = str(digest).strip()
        if not SHA256_HEX.fullmatch(digest):
            raise ProvisionError("离线辅助镜像归档 SHA-256 不合法")
        image_id = str(image_id).strip()
        if not IMAGE_ID.fullmatch(image_id):
            raise ProvisionError("离线辅助镜像 ID 不合法")
        options.append((archive, digest, image_id))
    return options


def _archive_member(archive, name, role):
    try:
        member = archive.getmember(name)
    except KeyError:
        return None
    if not member.isfile() or member.size > MANIFEST_LIMIT_BYTES:
        raise ProvisionError(f"{role}归档的 {name} 不是普通文件")
    stream = archive.extractfile(member)
    if stream is None:
        raise ProvisionError(f"{role}归档无法读取 {name}")
    with stream:
        return stream.read(MANIFEST_LIMIT_BYTES + 1)


def _reject_reference_annotations(document, role):
    if not isinstance(document, dict):
        return

    def check(annotations):
        if not isinstance(annotations, dict):
            return
        for name in REFERENCE_ANNOTATIONS:
            value = annotations.get(name)
            if isinstance(value, str) and value.strip():
                raise ProvisionError(f"{role}归档带有镜像引用标签，拒绝载入")

    check(document.get("annotations"))
    manifests = document.get("manifests")
    if isinstance(manifests, list):
        for descriptor in manifests:
            if isinstance(descriptor, dict):
                check(descriptor.get("annotations"))


def _archive_contract(path, role):
    try:
        with tarfile.open(path, "r:*") as archive:
            manifest_raw = _archive_member(archive, "manifest.json", role)
            if manifest_raw is None:
                raise ProvisionError(f"{role}归档缺少 manifest.json")
            manifest = json.loads(manifest_raw.decode("utf-8"))
            if (
                not isinstance(manifest, list)
                or len(manifest) != 1
                or not isinstance(manifest[0], dict)
            ):
                raise ProvisionError(f"{role}归档必须只包含一个镜像")
            if manifest[0].get("RepoTags") not in (None, []):
                raise ProvisionError(f"{role}归档带有镜像标签，拒绝载入")
            index_raw = _archive_member(archive, "index.json", role)
            if index_raw is not None:
                _reject_reference_annotations(
                    json.loads(index_raw.decode("utf-8")), role
                )
            repositories_raw = _archive_member(archive, "repositories", role)
            if repositories_raw is not None and json.loads(
                repositories_raw.decode("utf-8")
            ):
                raise ProvisionError(f"{role}归档带有镜像标签，拒绝载入")
    except ProvisionError:
        raise
    except (EOFError, OSError, tarfile.TarError, ValueError, TypeError) as exc:
        raise ProvisionError(f"{role}归档无法校验：{exc}") from exc


def _loaded_image_id(stderr):
    match = LOADED_IMAGE_ID.search(_scrub(stderr.decode("utf-8", "replace")))
    return match.group(1) if match else None


def _prepare_offline_image(
    docker, archive, digest, image_id, *, required_label, role, log
):
    state = _inspect(docker, image_id)
    if state is not None:
        image, label = state
        if image != image_id:
            raise ProvisionError(f"已缓存的{role} ID 不符：{image} != {image_id}")
        if required_label is not None and label != required_label:
            raise ProvisionError(f"已缓存的{role}缺少当前 SDK 构建上下文标签")
        log(f"复用已缓存的{role} {image_id}")
        return image

    if not archive.is_absolute():
        raise ProvisionError(f"{role}归档必须是绝对路径：{archive}")
    if archive.is_symlink() or not archive.is_file():
        raise ProvisionError(f"{role}归档不存在：{archive}")
    log(f"校验{role}归档 {archive.name}")
    actual = _sha256(archive)
    if actual != digest:
        raise ProvisionError(f"{role}归档 SHA-256 不符：{actual}")
    _archive_contract(archive, role)
    log(f"载入{role}归档，可能需要数分钟")
    result = _checked(
        docker,
        ["load", "--input", str(archive)],
        f"Docker 载入{role}",
        timeout=LOAD_TIMEOUT,
        on_stderr=lambda line: _docker_load_line(line, log),
    )
    loaded_id = _loaded_image_id(result.stderr)
    state = _inspect(docker, image_id)
    if state is None:
        detail = f"（Docker 报告的镜像 ID：{loaded_id}）" if loaded_id else ""
        raise ProvisionError(f"载入后找不到{role} {image_id}{detail}")
    image, label = state
    if image != image_id:
        raise ProvisionError(f"载入的{role} ID 不符：{image} != {image_id}")
    if required_label is not None and label != required_label:
        raise ProvisionError(f"载入的{role}缺少当前 SDK 构建上下文标签")
    log(f"已载入{role} {image_id}")
    return image


def _verify_loader(path):
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        raise ProvisionError(f"Realtek RAM loader 不存在：{path}")
    size = path.stat().st_size
    if size != LOADER_BYTES:
        raise ProvisionError(f"Realtek RAM loader 大小不符：{size} != {LOADER_BYTES}")
    digest = _sha256(path)
    if digest != LOADER_SHA256:
        raise ProvisionError(f"Realtek RAM loader SHA-256 不符：{digest}")


def _extract_loader(docker, image, data_dir, log):
    target = Path(data_dir) / LOADER_NAME
    if target.is_symlink():
        raise ProvisionError(f"Realtek RAM loader 路径被重定向：{target}")
    if target.is_file():
        try:
            _verify_loader(target)
        except ProvisionError:
            pass
        else:
            log(f"复用已校验的 Realtek RAM loader {target}")
            return target

    created = _checked(docker, ["create", image], "创建 SDK 临时容器", timeout=EXTRACT_TIMEOUT)
    container = created.stdout.decode("ascii", "replace").strip()
    if not CONTAINER_ID.fullmatch(container):
        raise ProvisionError(f"Docker 没有返回合法的容器 ID：{container}")
    scratch = Path(data_dir) / f".{LOADER_NAME}.{uuid.uuid4().hex}.part"
    try:
        _checked(
            docker,
            ["cp", f"{container}:{LOADER_CONTAINER_PATH}", str(scratch)],
            "提取 Realtek RAM loader",
            timeout=EXTRACT_TIMEOUT,
        )
        _verify_loader(scratch)
        os.replace(scratch, target)
    finally:
        try:
            scratch.unlink(missing_ok=True)
        except OSError:
            pass
        removal = docker.run(["rm", "--force", container], timeout=EXTRACT_TIMEOUT)
        if removal.returncode:
            log(f"警告：无法删除临时容器 {container}")
    _verify_loader(target)
    log(f"已提取并校验 Realtek RAM loader {target}")
    return target


def provision(
    context,
    data_dir,
    *,
    offline_image=None,
    offline_image_sha256=None,
    offline_image_id=None,
    offline_aux_images=None,
    docker=None,
    log=None,
):
    docker = docker or Docker()
    log = log or _progress
    offline = _offline_options(offline_image, offline_image_sha256, offline_image_id)
    offline_aux = _offline_aux_options(offline_aux_images)
    context = Path(context)
    if not context.is_dir():
        raise ProvisionError(f"SDK 构建上下文不是目录：{context}")
    dockerfile = context / DOCKERFILE
    if not dockerfile.is_file() or dockerfile.is_symlink():
        raise ProvisionError(f"SDK 构建上下文缺少固定 Dockerfile：{dockerfile}")
    log("校验 SDK 构建上下文")
    fingerprint = context_fingerprint(context)
    if offline is None:
        tag = image_tag(fingerprint)
        image = _prepare_image(docker, context, dockerfile, fingerprint, tag, log)
    else:
        archive, digest, image_id = offline
        image = _prepare_offline_image(
            docker,
            archive,
            digest,
            image_id,
            required_label=fingerprint,
            role="离线 SDK 镜像",
            log=log,
        )
    for archive, digest, image_id in offline_aux:
        _prepare_offline_image(
            docker,
            archive,
            digest,
            image_id,
            required_label=None,
            role="离线辅助镜像",
            log=log,
        )

    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    if not data_dir.is_dir():
        raise ProvisionError(f"SDK 数据目录不是目录：{data_dir}")
    target = _extract_loader(docker, image, data_dir, log)
    return {"image": image, "flashloader": str(target.resolve())}


def main(argv=None, *, docker=None, log=None):
    parser = argparse.ArgumentParser(
        description="准备工坊固定版本的 Docker SDK 镜像和 Realtek RAM loader"
    )
    parser.add_argument("context", type=Path, help="安装包内的 sdk-build-context 目录")
    parser.add_argument("state", type=Path, help="本机 SDK 数据目录，用于存放校验后的 RAM loader")
    parser.add_argument("--offline-image", type=Path, help="离线 SDK 镜像归档绝对路径")
    parser.add_argument("--offline-image-sha256", help="离线 SDK 镜像归档 SHA-256")
    parser.add_argument("--offline-image-id", help="离线 SDK 镜像 ID")
    parser.add_argument(
        "--offline-aux-image",
        action="append",
        nargs=3,
        metavar=("ARCHIVE", "SHA256", "IMAGE_ID"),
        help="离线辅助镜像归档绝对路径、SHA-256 和镜像 ID，可重复",
    )
    args = parser.parse_args(argv)
    try:
        result = provision(
            args.context,
            args.state,
            offline_image=args.offline_image,
            offline_image_sha256=args.offline_image_sha256,
            offline_image_id=args.offline_image_id,
            offline_aux_images=args.offline_aux_image,
            docker=docker,
            log=log or _progress,
        )
    except (OSError, ProvisionError) as exc:
        print(
            f"准备 SDK 失败：{_clip(_scrub(exc), ERROR_LIMIT)}",
            file=sys.stderr,
            flush=True,
        )
        return 1
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
