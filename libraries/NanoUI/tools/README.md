# Resource tools

Ordinary example compilation needs no Python. Regeneration needs Python 3.10+
and Pillow (`python -m pip install -r requirements.txt`); video import alone
also needs opencv-python. Tkinter is needed only for the graphical tools.

## Headless media preview and export

`media_builder.py` handles one still image, GIF, or short mp4/avi/mov without
Tkinter. It reuses the GUI's LANCZOS fit, threshold/dither conversion,
`pack_bitmap` packing, 12-byte media header and `export_media` write boundary.
Pillow is enough for images and GIF; video additionally needs OpenCV.

Preview is the default and does not write project outputs. Explicit `--export`
is required to replace the generated resource files:

```bash
# Still image: explicit target size and a hard threshold.
python /path/to/NanoUI/tools/media_builder.py \
  --input art.png --width 128 --height 64 --threshold 128

# Crop source pixels, letterbox into 96x48, then invert.
python /path/to/NanoUI/tools/media_builder.py \
  --input art.png --width 96 --height 48 --fit contain --crop 10,8,300,200 --invert

# GIF or video: sample at 10 FPS, keep 0.2s..1.2s, preview 4 frames.
python /path/to/NanoUI/tools/media_builder.py \
  --input clip.gif --width 128 --height 64 --fps 10 \
  --start-time 0.2 --end-time 1.2 --preview-frames 4

# Export only after the preview looks right. --name defaults to the filename.
python /path/to/NanoUI/tools/media_builder.py \
  --input art.png --width 128 --height 64 --threshold 128 \
  --name title_art --config /path/to/nanoui-assets.json --export
```

`--fit cover` (default) center-crops to the target aspect, `contain` letterboxes
on `--background`, and `stretch` resizes directly. `--crop left,top,width,height`
uses source pixels. Dither is the default tone mode; `--dither` is explicit,
`--no-dither` uses threshold 128, and `--threshold 0..255` selects a hard
threshold. For animation, use either `--start-frame`/`--end-frame` (inclusive)
or `--start-time`/`--end-time`; the GUI-compatible step is
`max(1, round(source_fps / fps))`.

The JSON report goes to stdout and includes target `width`/`height`, stored
`fps`, actual `sampling_fps`, selected `frames`, `frame_bytes`, total `bytes`,
source details, and preview/export paths. Failures go to stderr with status 1.
Preview PNGs are decoded from the exact packed frame bytes. Stills produce one
native-size PNG; animations produce a contact sheet with at most
`--preview-frames` (default 6) evenly chosen frames. `--preview-frame N` also
writes that selected frame at native size. Without `--preview-dir`, previews go
to a new system temporary directory. `--config` is needed only for `--export`;
the existing font and asset preservation behavior is unchanged.

Headless limits are intentionally small: 64 MiB input, 16M source pixels,
10,000 source frames, 2048 per target dimension (4M target pixels), 300 selected
frames by default (512 maximum), 16 MiB packed output, and 24 contact-sheet
frames. `--max-frames` may lower the selected-frame limit. Use the GUI for
larger media.

Create `nanoui-assets.json` beside your application project:

```json
{"app_dirs": ["App"], "output_dir": "Assets/generated"}
```

Run `python /path/to/NanoUI/tools/font_builder.py --config /path/to/nanoui-assets.json`.
Use `--check` to scan and pack without writing. `resource_gui.py` can create/select
this configuration and open font generation or the original image/animation UI.
`asset_builder.py --config ...` opens the image tool directly.

Paths resolve against the configuration, never the working directory. Generated
`nanoui_assets.h`, `nanoui_assets.cpp` and `nanoui_font_provider.cpp` belong to
the consuming application. Compile the two `.cpp` files and add their directory
to include paths. An application with its own font provider sets
`"font_provider": false`; never compile two font providers.

Defaults scan all source string literals in App and framework sources. This is
not a C++ parser: runtime text, translated strings or custom text helpers need
`extra_text`, `sizes` or `text_helpers`. Default BDF heights are 8, 10, 12, 16,
24; missing glyphs/sizes and STYLE_ART need an explicitly configured `ttf_font`.
There is no implicit Windows font dependency or silent replacement font.

A BDF filename/height does not imply coverage of every character. In particular,
the bundled `5x8.bdf` has no Chinese glyphs. The generator packs every scanned
character at every detected size; an 8px framework Toast therefore also requires
8px coverage for Chinese found in an App, even if that App uses 12px text.
`bdf_overrides` can select a different BDF and alignment for individual sizes; its
paths are relative to the configuration, and the file's declared pixel size must
match the mapping key:

```json
{
  "app_dirs": ["App"],
  "output_dir": "Assets/generated",
  "bdf_overrides": {
    "8": {"path": "Fonts/chinese-8px.bdf", "alignment": "center"}
  }
}
```

An override takes precedence over `DEFAULT_FONTS` only at its configured size.
Other sizes continue using the existing default BDFs and `bdf_alignment`. Missing
glyphs in an overridden default-font size are errors even when `ttf_font` is
configured; they are not silently substituted. Explicit `STYLE_ART` text remains
on its separate TTF path.

Without an override, use a `fonts_dir` containing matching BDF inputs, or explicitly
select a font that covers missing characters, for example:

```json
{"app_dirs": ["App"], "output_dir": "Assets/generated", "ttf_font": "Fonts/your-chinese-font.ttf"}
```

That path is an example, not a bundled font: supply your chosen font file with
appropriate usage rights. Paths remain relative to the configuration. Existing
BDF glyphs remain preferred; TTF is used only where BDF coverage is missing.
Without adequate inputs, generation fails rather than silently choosing a font.

Optional fields: `fonts_dir`, `ttf_font`, `bdf_overrides` (pixel-size string to
`path`/`alignment` mapping), `extra_text` (string list), `sizes` (pixel-height list),
`scan_mode` (`all`/`visible`), `bdf_alignment` (`baseline`/`center`),
`font_provider`, `text_helpers` (identifier list). Unknown fields are rejected.
Legacy layouts can specify `output_h`, `output_cpp`, `header_include` separately.
See `nanoui_tools/config.py` for validation. Outputs retain the original NanoUI
font index and 12-byte media header; fonts preserve media, media preserves fonts.

Generation stages files before replacement and keeps the preceding version in
`.bak` files. Python exceptions during replacement restore already replaced
files. This is not a crash-atomic multi-file transaction; keep resources in Git
and regenerate after interrupted power/process execution. Do not run two
generators against the same output concurrently. Unknown resource formats are
rejected instead of silently overwritten.

The bundled BDF files are original font inputs, not merged generated subsets.
See `../assets/fonts/SOURCES.md` for provenance and redistribution limitations.
