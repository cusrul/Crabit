"""Headless preview and export for NanoUI's existing bitmap media format."""

import argparse
from dataclasses import dataclass, replace
import bisect
import json
import math
from pathlib import Path
import re
import sys
import tempfile

from PIL import Image, ImageOps

try:
    import cv2
except ImportError:
    cv2 = None

from .config import load_config
from .media import export_media, pack_bitmap


VIDEO_SUFFIXES = {".mp4", ".avi", ".mov"}
MAX_INPUT_BYTES = 64 * 1024 * 1024
MAX_SOURCE_DIMENSION = 16384
MAX_SOURCE_PIXELS = 4096 * 4096
MAX_SOURCE_FRAMES = 10000
MAX_TARGET_DIMENSION = 2048
MAX_TARGET_PIXELS = 2048 * 2048
MAX_OUTPUT_FRAMES = 512
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_FRAMES = 300
DEFAULT_PREVIEW_FRAMES = 6
MAX_PREVIEW_FRAMES = 24
MAX_PREVIEW_PIXELS = 16 * 1024 * 1024
ASSET_NAME = re.compile(r"[A-Za-z_]\w*", re.ASCII)


@dataclass
class MediaOptions:
    input_path: Path
    width: int
    height: int
    fps: int = 15
    name: str | None = None
    fit: str = "cover"
    crop: tuple[int, int, int, int] | None = None
    threshold: int | None = None
    dither: bool = True
    invert: bool = False
    background: int = 0
    start_frame: int | None = None
    end_frame: int | None = None
    start_time: float | None = None
    end_time: float | None = None
    max_frames: int = DEFAULT_MAX_FRAMES
    preview_dir: Path | None = None
    preview_frames: int = DEFAULT_PREVIEW_FRAMES
    preview_frame: int | None = None
    export: bool = False


@dataclass
class Source:
    path: Path
    kind: str
    width: int
    height: int
    frame_count: int
    fps: float | None
    durations: list[float] | None = None
    image: Image.Image | None = None
    cap: object | None = None

    def close(self):
        if self.image is not None:
            self.image.close()
            self.image = None
        if self.cap is not None:
            self.cap.release()
            self.cap = None


@dataclass
class Selection:
    start_frame: int
    end_frame: int
    indices: list[int]
    step: int
    source_fps: float | None
    sampling_fps: float | None


@dataclass
class PreparedMedia:
    name: str
    source: Source
    selection: Selection
    packed_frames: list[bytes]
    frame_bytes: int


def _round(value):
    return None if value is None else round(value, 3)


def _effective_dither(options):
    return options.dither and options.threshold is None


def _effective_threshold(options):
    return 128 if options.threshold is None else options.threshold


def _validate_options(options):
    if type(options.width) is not int or type(options.height) is not int:
        raise ValueError("Target width and height must be integers")
    if not 1 <= options.width <= MAX_TARGET_DIMENSION:
        raise ValueError(f"Target width must be from 1 to {MAX_TARGET_DIMENSION}")
    if not 1 <= options.height <= MAX_TARGET_DIMENSION:
        raise ValueError(f"Target height must be from 1 to {MAX_TARGET_DIMENSION}")
    if options.width * options.height > MAX_TARGET_PIXELS:
        raise ValueError(f"Target dimensions exceed {MAX_TARGET_PIXELS} pixels")
    if type(options.fps) is not int or not 1 <= options.fps <= 1000:
        raise ValueError("Target FPS must be an integer from 1 to 1000")
    if options.fit not in ("cover", "contain", "stretch"):
        raise ValueError("Fit mode must be cover, contain or stretch")
    if options.crop is not None:
        if len(options.crop) != 4 or not all(type(value) is int for value in options.crop):
            raise ValueError("Crop must be four integers: left,top,width,height")
        left, top, width, height = options.crop
        if left < 0 or top < 0 or width <= 0 or height <= 0:
            raise ValueError("Crop left/top must be non-negative and width/height positive")
    if options.threshold is not None and (
        type(options.threshold) is not int or not 0 <= options.threshold <= 255
    ):
        raise ValueError("Threshold must be an integer from 0 to 255")
    if type(options.background) is not int or not 0 <= options.background <= 255:
        raise ValueError("Background must be an integer from 0 to 255")
    if type(options.max_frames) is not int or not 1 <= options.max_frames <= MAX_OUTPUT_FRAMES:
        raise ValueError(f"max-frames must be from 1 to {MAX_OUTPUT_FRAMES}")
    if (
        type(options.preview_frames) is not int
        or not 1 <= options.preview_frames <= MAX_PREVIEW_FRAMES
    ):
        raise ValueError(f"preview-frames must be from 1 to {MAX_PREVIEW_FRAMES}")
    if options.preview_frame is not None and (
        type(options.preview_frame) is not int or options.preview_frame < 0
    ):
        raise ValueError("preview-frame must be a non-negative integer")
    for name, value in (("start-frame", options.start_frame), ("end-frame", options.end_frame)):
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(f"{name} must be a non-negative integer")
    if (
        options.start_frame is not None
        and options.end_frame is not None
        and options.end_frame < options.start_frame
    ):
        raise ValueError("end-frame must not be before start-frame")
    if options.start_time is not None and options.start_time < 0:
        raise ValueError("start-time must be zero or greater")
    if options.end_time is not None and options.end_time < 0:
        raise ValueError("end-time must be zero or greater")
    if (
        options.start_time is not None
        and options.end_time is not None
        and options.end_time < options.start_time
    ):
        raise ValueError("end-time must not be before start-time")
    if options.name is not None and (
        not isinstance(options.name, str) or not ASSET_NAME.fullmatch(options.name)
    ):
        raise ValueError("Asset name must be a C identifier, e.g. my_image")


def _check_source_pixels(width, height, path):
    if not 1 <= width <= MAX_SOURCE_DIMENSION or not 1 <= height <= MAX_SOURCE_DIMENSION:
        raise ValueError(f"Input {path} dimensions are outside the 1..{MAX_SOURCE_DIMENSION} limit")
    if width * height > MAX_SOURCE_PIXELS:
        raise ValueError(f"Input {path} exceeds {MAX_SOURCE_PIXELS} pixels")


def open_source(path):
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError(f"Input file does not exist: {path}")
    if path.stat().st_size > MAX_INPUT_BYTES:
        raise ValueError(f"Input file exceeds the {MAX_INPUT_BYTES}-byte limit")
    suffix = path.suffix.lower()
    if suffix in VIDEO_SUFFIXES:
        return _open_video(path)
    if suffix in {".gif", ".png", ".jpg", ".jpeg", ".bmp", ".webp"}:
        return _open_pillow(path)
    raise ValueError(f"Unsupported media extension: {suffix or '(none)'}")


def _open_video(path):
    if cv2 is None:
        raise ValueError("Video input needs opencv-python; images and GIFs need only Pillow")
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        cap.release()
        raise ValueError(f"Cannot open video: {path}")
    width = int(round(cap.get(cv2.CAP_PROP_FRAME_WIDTH)))
    height = int(round(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    frame_count = int(round(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
    if not math.isfinite(fps) or fps <= 0:
        fps = 30.0
    try:
        _check_source_pixels(width, height, path)
        if frame_count <= 0:
            raise ValueError(f"Cannot determine video frame count: {path}")
        if frame_count > MAX_SOURCE_FRAMES:
            raise ValueError(f"Video exceeds the {MAX_SOURCE_FRAMES}-frame input limit")
    except Exception:
        cap.release()
        raise
    return Source(path, "video", width, height, frame_count, fps, cap=cap)


def _open_pillow(path):
    try:
        image = Image.open(path)
    except (OSError, ValueError) as error:
        raise ValueError(f"Cannot open image: {path}: {error}") from error
    try:
        width, height = image.size
        _check_source_pixels(width, height, path)
        if path.suffix.lower() == ".gif":
            frame_count = int(getattr(image, "n_frames", 1))
            if frame_count <= 0:
                raise ValueError(f"GIF has no frames: {path}")
            if frame_count > MAX_SOURCE_FRAMES:
                raise ValueError(f"GIF exceeds the {MAX_SOURCE_FRAMES}-frame input limit")
            durations = _gif_durations(image, frame_count)
            average = sum(durations) / len(durations)
            fps = 1.0 / average if average > 0 else 10.0
            image.seek(0)
            return Source(path, "gif", width, height, frame_count, fps, durations, image=image)
        return Source(path, "image", width, height, 1, None, image=image)
    except Exception:
        image.close()
        raise


def _gif_durations(image, frame_count):
    durations = []
    fallback = 0.1
    for index in range(frame_count):
        image.seek(index)
        raw = image.info.get("duration", 0)
        try:
            seconds = float(raw) / 1000.0
        except (TypeError, ValueError):
            seconds = fallback
        durations.append(max(seconds, 0.01))
    return durations


def _gif_time_range(source, start_time, end_time):
    timestamps = []
    ends = []
    elapsed = 0.0
    for duration in source.durations:
        timestamps.append(elapsed)
        elapsed += duration
        ends.append(elapsed)
    epsilon = 1e-9
    if start_time is None:
        start = 0
    else:
        start = min(source.frame_count - 1, bisect.bisect_right(ends, start_time + epsilon))
    if end_time is None:
        end = source.frame_count - 1
    else:
        end = max(0, bisect.bisect_right(timestamps, end_time + epsilon) - 1)
    return start, end


def select_frames(source, options):
    using_frames = options.start_frame is not None or options.end_frame is not None
    using_time = options.start_time is not None or options.end_time is not None
    if using_frames and using_time:
        raise ValueError("Use frame numbers or times for a range, not both")
    if source.kind == "image":
        if using_frames or using_time:
            raise ValueError("Still images have one frame; omit frame/time selection")
        return Selection(0, 0, [0], 1, None, None)

    step = max(1, round(source.fps / options.fps))
    if using_time:
        if source.kind == "gif":
            start, end = _gif_time_range(source, options.start_time, options.end_time)
        else:
            start = (
                0
                if options.start_time is None
                else min(
                    source.frame_count - 1,
                    math.floor(options.start_time * source.fps + 1e-9),
                )
            )
            end = (
                source.frame_count - 1
                if options.end_time is None
                else min(
                    source.frame_count - 1,
                    math.floor(options.end_time * source.fps + 1e-9),
                )
            )
    else:
        start = 0 if options.start_frame is None else options.start_frame
        end = source.frame_count - 1 if options.end_frame is None else options.end_frame

    if start >= source.frame_count:
        raise ValueError(f"start frame {start} is beyond the last frame {source.frame_count - 1}")
    if end >= source.frame_count:
        raise ValueError(f"end frame {end} is beyond the last frame {source.frame_count - 1}")
    if end < start:
        raise ValueError("Selected frame range is empty")
    indices = list(range(start, end + 1, step))
    if len(indices) > options.max_frames:
        raise ValueError(
            f"Selected {len(indices)} frames, above max-frames {options.max_frames}; "
            "lower --fps or --max-frames, or trim the range"
        )
    return Selection(start, end, indices, step, source.fps, source.fps / step)


def iter_frames(source, indices):
    if source.kind == "image":
        yield 0, source.image.convert("RGB")
        return
    if source.kind == "gif":
        for index in indices:
            source.image.seek(index)
            yield index, source.image.convert("RGB")
        return
    for index in indices:
        source.cap.set(cv2.CAP_PROP_POS_FRAMES, index)
        ok, frame = source.cap.read()
        if not ok:
            break
        yield index, Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))


def render_frame(image, options):
    image = image.convert("RGB")
    if options.crop is not None:
        left, top, width, height = options.crop
        if left + width > image.width or top + height > image.height:
            raise ValueError(
                f"Crop {options.crop} exceeds source frame {image.width}x{image.height}"
            )
        image = image.crop((left, top, left + width, top + height))
    if options.fit == "stretch":
        rendered = image.resize((options.width, options.height), Image.Resampling.LANCZOS)
    elif options.fit == "contain":
        scale = min(options.width / image.width, options.height / image.height)
        size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
        rendered = Image.new(
            "RGB",
            (options.width, options.height),
            (options.background, options.background, options.background),
        )
        rendered.paste(
            image.resize(size, Image.Resampling.LANCZOS),
            ((options.width - size[0]) // 2, (options.height - size[1]) // 2),
        )
    else:
        source_ratio = image.width / image.height
        target_ratio = options.width / options.height
        if source_ratio > target_ratio:
            width = max(1, round(image.height * target_ratio))
            left = (image.width - width) // 2
            image = image.crop((left, 0, left + width, image.height))
        elif source_ratio < target_ratio:
            height = max(1, round(image.width / target_ratio))
            top = (image.height - height) // 2
            image = image.crop((0, top, image.width, top + height))
        rendered = image.resize((options.width, options.height), Image.Resampling.LANCZOS)

    gray = rendered.convert("L")
    if options.invert:
        gray = ImageOps.invert(gray)
    if _effective_dither(options):
        return gray.convert("1", dither=Image.FLOYDSTEINBERG)
    threshold = _effective_threshold(options)
    return gray.point(lambda value: 255 if value >= threshold else 0).convert("1")


def _asset_name(value, path):
    if value is not None:
        if not ASSET_NAME.fullmatch(value):
            raise ValueError("Asset name must be a C identifier, e.g. my_image")
        return value
    name = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_]", "_", path.stem)).strip("_")
    if not name:
        name = "media"
    if not name[0].isalpha() and name[0] != "_":
        name = "asset_" + name
    return name


def prepare_media(options):
    _validate_options(options)
    source = open_source(options.input_path)
    try:
        selection = select_frames(source, options)
        frame_bytes = options.width * ((options.height + 7) // 8)
        planned = 12 + frame_bytes * len(selection.indices)
        if planned > MAX_OUTPUT_BYTES:
            raise ValueError(
                f"Output would be {planned} bytes, above the {MAX_OUTPUT_BYTES}-byte limit"
            )
        packed = []
        used = []
        for index, image in iter_frames(source, selection.indices):
            packed.append(pack_bitmap(render_frame(image, options)))
            used.append(index)
        if not packed:
            raise ValueError("Media decoding produced no frames")
        if used != selection.indices:
            selection = replace(selection, start_frame=used[0], end_frame=used[-1], indices=used)
        total = 12 + frame_bytes * len(packed)
        if total > MAX_OUTPUT_BYTES:
            raise ValueError(
                f"Output would be {total} bytes, above the {MAX_OUTPUT_BYTES}-byte limit"
            )
        return PreparedMedia(
            _asset_name(options.name, source.path),
            source,
            selection,
            packed,
            frame_bytes,
        )
    finally:
        source.close()


def unpack_bitmap(packed, width, height):
    expected = width * ((height + 7) // 8)
    if len(packed) != expected:
        raise ValueError("Packed frame length does not match the preview dimensions")
    image = Image.new("L", (width, height), 0)
    pixels = image.load()
    for page in range((height + 7) // 8):
        for x in range(width):
            byte = packed[page * width + x]
            for bit in range(8):
                y = page * 8 + bit
                if y < height and byte & (1 << bit):
                    pixels[x, y] = 255
    return image


def _evenly_spaced(total, count):
    if count >= total:
        return list(range(total))
    if count == 1:
        return [0]
    return sorted({round(index * (total - 1) / (count - 1)) for index in range(count)})


def _contact_sheet(images):
    count = len(images)
    columns = min(4, max(1, math.ceil(math.sqrt(count))))
    rows = math.ceil(count / columns)
    gap = 2
    cell_width, cell_height = images[0].size
    native_width = columns * cell_width + (columns - 1) * gap
    native_height = rows * cell_height + (rows - 1) * gap
    scale = min(1.0, math.sqrt(MAX_PREVIEW_PIXELS / (native_width * native_height)))
    cell_width = max(1, int(cell_width * scale))
    cell_height = max(1, int(cell_height * scale))
    sheet = Image.new(
        "L",
        (
            columns * cell_width + (columns - 1) * gap,
            rows * cell_height + (rows - 1) * gap,
        ),
        127,
    )
    for index, image in enumerate(images):
        if scale < 1:
            image = image.resize((cell_width, cell_height), Image.Resampling.NEAREST)
        column, row = index % columns, index // columns
        sheet.paste(image, (column * (cell_width + gap), row * (cell_height + gap)))
    return sheet, {
        "columns": columns,
        "gap": gap,
        "scale": round(scale, 3),
        "cell_width": cell_width,
        "cell_height": cell_height,
    }


def write_preview(prepared, options):
    directory = (
        Path(options.preview_dir).resolve()
        if options.preview_dir is not None
        else Path(tempfile.mkdtemp(prefix="nanoui-media-"))
    )
    directory.mkdir(parents=True, exist_ok=True)
    total = len(prepared.packed_frames)
    if options.preview_frame is not None and options.preview_frame >= total:
        raise ValueError(f"preview-frame {options.preview_frame} is outside 0..{total - 1}")
    if total == 1:
        path = directory / f"{prepared.name}_preview.png"
        unpack_bitmap(prepared.packed_frames[0], options.width, options.height).save(path)
        return {
            "kind": "image",
            "path": str(path),
            "frames": 1,
            "indices": [prepared.selection.indices[0]],
            "scale": 1.0,
        }

    count = min(options.preview_frames, total)
    positions = _evenly_spaced(total, count)
    sheet, layout = _contact_sheet(
        [
            unpack_bitmap(prepared.packed_frames[index], options.width, options.height)
            for index in positions
        ]
    )
    path = directory / f"{prepared.name}_contact_sheet.png"
    sheet.save(path)
    preview = {
        "kind": "contact_sheet",
        "path": str(path),
        "frames": len(positions),
        "indices": [prepared.selection.indices[index] for index in positions],
        **layout,
    }
    if options.preview_frame is not None:
        index = options.preview_frame
        frame_path = directory / f"{prepared.name}_frame_{index:04d}.png"
        unpack_bitmap(prepared.packed_frames[index], options.width, options.height).save(frame_path)
        preview["selected_frame_path"] = str(frame_path)
        preview["selected_frame_index"] = prepared.selection.indices[index]
    return preview


def _input_report(source):
    if source.kind == "gif":
        duration = sum(source.durations)
    elif source.kind == "video":
        duration = source.frame_count / source.fps
    else:
        duration = None
    return {
        "path": str(source.path),
        "kind": source.kind,
        "width": source.width,
        "height": source.height,
        "frames": source.frame_count,
        "fps": _round(source.fps),
        "duration": _round(duration),
    }


def execute(options, config=None):
    _validate_options(options)
    if options.export and config is None:
        raise ValueError("--export requires --config")
    prepared = prepare_media(options)
    preview = write_preview(prepared, options)
    total = 12 + prepared.frame_bytes * len(prepared.packed_frames)
    export = {"written": False, "header": None, "cpp": None, "bytes": None}
    if options.export:
        written = export_media(
            config,
            prepared.name,
            options.width,
            options.height,
            options.fps,
            prepared.packed_frames,
        )
        if written != total:
            raise RuntimeError("export_media returned an unexpected byte count")
        export = {
            "written": True,
            "header": str(config.output_h),
            "cpp": str(config.output_cpp),
            "bytes": written,
        }
    return {
        "ok": True,
        "mode": "export" if options.export else "preview",
        "asset": prepared.name,
        "width": options.width,
        "height": options.height,
        "fps": options.fps,
        "sampling_fps": _round(prepared.selection.sampling_fps),
        "frames": len(prepared.packed_frames),
        "frame_bytes": prepared.frame_bytes,
        "bytes": total,
        "input": _input_report(prepared.source),
        "selection": {
            "start_frame": prepared.selection.start_frame,
            "end_frame": prepared.selection.end_frame,
            "step": prepared.selection.step,
        },
        "render": {
            "fit": options.fit,
            "crop": list(options.crop) if options.crop else None,
            "dither": _effective_dither(options),
            "threshold": None if _effective_dither(options) else _effective_threshold(options),
            "invert": options.invert,
            "background": options.background,
        },
        "preview": preview,
        "export": export,
    }


def _parse_crop(value):
    try:
        parts = [int(part) for part in value.split(",")]
    except ValueError as error:
        raise ValueError("crop must be left,top,width,height integers") from error
    if len(parts) != 4:
        raise ValueError("crop must be left,top,width,height")
    return tuple(parts)


def build_parser():
    parser = argparse.ArgumentParser(
        description="Preview or export one NanoUI image/GIF/short video without the GUI."
    )
    parser.add_argument("--input", required=True, help="image, GIF, or mp4/avi/mov path")
    parser.add_argument("--width", required=True, type=int, help="target pixel width")
    parser.add_argument("--height", required=True, type=int, help="target pixel height")
    parser.add_argument("--fps", type=int, default=15, help="stored playback FPS (default 15)")
    parser.add_argument("--name", help="asset identifier; defaults to the input filename")
    parser.add_argument("--fit", choices=("cover", "contain", "stretch"), default="cover")
    parser.add_argument("--crop", type=_parse_crop, help="source crop left,top,width,height")
    tone = parser.add_mutually_exclusive_group()
    tone.add_argument("--dither", action="store_true", help="Floyd-Steinberg dithering")
    tone.add_argument("--no-dither", action="store_true", help="hard threshold at 128")
    tone.add_argument("--threshold", type=int, help="hard threshold from 0 to 255")
    parser.add_argument("--invert", action="store_true")
    parser.add_argument("--background", type=int, default=0, help="contain background 0..255")
    parser.add_argument("--start-frame", type=int, help="first source frame (inclusive)")
    parser.add_argument("--end-frame", type=int, help="last source frame (inclusive)")
    parser.add_argument("--start-time", type=float, help="start time in seconds")
    parser.add_argument("--end-time", type=float, help="end time in seconds")
    parser.add_argument("--max-frames", type=int, default=DEFAULT_MAX_FRAMES)
    parser.add_argument("--preview-dir", help="PNG directory; defaults to a temp directory")
    parser.add_argument(
        "--preview-frames",
        type=int,
        default=DEFAULT_PREVIEW_FRAMES,
        help="frames in an animation contact sheet",
    )
    parser.add_argument("--preview-frame", type=int, help="also write this selected frame")
    parser.add_argument("--config", help="nanoui-assets.json, required only for --export")
    parser.add_argument("--export", action="store_true", help="write the generated resources")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config) if args.config else None
        options = MediaOptions(
            input_path=Path(args.input),
            width=args.width,
            height=args.height,
            fps=args.fps,
            name=args.name,
            fit=args.fit,
            crop=args.crop,
            threshold=args.threshold,
            dither=not args.no_dither,
            invert=args.invert,
            background=args.background,
            start_frame=args.start_frame,
            end_frame=args.end_frame,
            start_time=args.start_time,
            end_time=args.end_time,
            max_frames=args.max_frames,
            preview_dir=Path(args.preview_dir) if args.preview_dir else None,
            preview_frames=args.preview_frames,
            preview_frame=args.preview_frame,
            export=args.export,
        )
        report = execute(options, config)
    except (OSError, ValueError) as error:
        print(f"NanoUI media failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0
