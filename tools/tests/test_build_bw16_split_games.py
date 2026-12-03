"""Host-only split build safety checks; no SDK/build/device commands."""

import argparse
import builtins
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "split_games", Path(__file__).parents[1] / "build_bw16_split_games.py"
)
build = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build)
FIXTURE_REGISTRY = Path(__file__).parent / "fixtures/bw16_split_app_registry.json"


def fake_tree(root):
    """Minimal repo/SDK layout for failure-injection tests; no embedded tools."""
    repo, sdk, tools, binaries = [root / x for x in ("repo", "sdk", "tools", "bin")]
    source = repo / "firmware/rtl8720dn/NanoUI"
    (source / "src").mkdir(parents=True)
    (source / "src/CrabitBuildProfile.h").write_text(
        (build.REPO / "firmware/rtl8720dn/NanoUI/src/CrabitBuildProfile.h").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )
    (source / "ble_auth.local.example.h").write_text('#define CRABIT_BLE_AUTH_CODE "REPLACE"\n')
    (source / "config.h").write_text(
        "#define CRABIT_BW16_DIAG_ATTACH_TRACE 1\n"
        "#define CRABIT_BW16_DIAG_ATTACH_ADMISSION_ONLY 1\n",
        encoding="utf-8",
    )
    shared = repo / "firmware/shared"
    for header in ("command_router.h", "comms_link.h", "topics.h", "weather_contract.h"):
        shared.mkdir(parents=True, exist_ok=True)
        (shared / header).write_text(f"// source of truth {header}\n", encoding="utf-8")
        (source / "src/crabit_shared").mkdir(parents=True, exist_ok=True)
        (source / "src/crabit_shared" / header).write_text(
            f'#include "../../../../shared/{header}"\n', encoding="utf-8"
        )
    (repo / "tools").mkdir(parents=True)
    shutil.copy2(
        build.REPO / "tools/bw16_shared_headers.json", repo / "tools/bw16_shared_headers.json"
    )
    shutil.copy2(build.REPO / build.SPLIT_APP_REGISTRY, repo / build.SPLIT_APP_REGISTRY)
    # The SDK staging paths are copied from the real repository; the builder
    # must not guess an App or read anything outside the declared inputs.
    for relative in ("sdk/include/crabit/sdk.h", "sdk/internal/crabit_sdk_app_launch.h"):
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(build.REPO / relative, target)
    (sdk / "variants/common_libs").mkdir(parents=True)
    archive = sdk / "variants/common_libs/lib_arduino.a"
    archive.write_bytes(b"archive")
    (sdk / "variants/common_libs/amebad_img2_is_arduino_std.ld").write_text(
        "MEMORY\n{\n}\nSECTIONS\n{\n}\n"
    )
    (sdk / "platform.txt").write_text(
        "recipe.c.combine.pattern={runtime.platform.path}/variants/common_libs/{build.ldscript}\n"
    )
    tools.mkdir()
    (tools / "postbuild_img2_arduino_windows.exe").write_bytes(b"fake")
    binaries.mkdir()
    for name in ("nm", "objcopy", "objdump"):
        (binaries / f"arm-none-eabi-{name}.exe").write_bytes(b"fake")
    return repo, sdk, tools, binaries, shared


def sdk_args(repo, sdk, tools, binaries, output, **overrides):
    values = {
        "sdk": sdk,
        "toolchain": binaries,
        "tools": tools,
        "output": output,
        "game_namespace": [],
        "pwsh": "mock-pwsh",
        "arduino_cli": "mock-cli",
        "arduboy30": [],
        "diag_history": False,
        "sdk_app": None,
        "sdk_memory_probe": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


class SplitGamesTests(unittest.TestCase):
    def test_bounds(self):
        for size in (1, 0xF1000):
            build.check_extension(size)
        for size in (0, -1, 0xF1001):
            with self.assertRaises(ValueError):
                build.check_extension(size)
        with self.assertRaises(ValueError):
            build.check_extension(16, 0x08106000)

    def test_selectors_preserved_extended_and_guarded(self):
        self.assertEqual(build.selectors([]), build.DEFAULT_SELECTORS)
        names = build.selectors(["NewGame", "foo::Bar", "NewGame"])
        self.assertEqual(names[-2:], ("NewGame", "foo::Bar"))
        text = build.split_linker("MEMORY\n{\n}\nSECTIONS\n{\n}\n", names)
        for name in (*build.DEFAULT_SELECTORS, "NewGame", "3foo3Bar"):
            self.assertIn(f".text.*{name}* .rodata.*{name}*", text)
        self.assertIn("ORIGIN = 0x08107000, LENGTH = 0xF1000", text)
        for name in ("", "*", "foo.bar", "Foo); evil", "a/b", "3Bad"):
            with self.assertRaises(ValueError):
                build.selectors([name])
        with self.assertRaises(ValueError):
            build.split_linker("changed", names)

    def test_resource_and_support_placement_is_exact(self):
        resources = build.resource_placements()
        self.assertEqual(resources, build.RESOURCE_SECTIONS)
        patterns = build.resource_patterns(resources)
        self.assertIn("*(.rodata.cn_bitmap_pool)", patterns)
        self.assertIn("*(.rodata._ZL7font5x7)", patterns)
        text = build.split_linker(
            "MEMORY\n{\n}\nSECTIONS\n{\n}\n",
            build.DEFAULT_SELECTORS,
            resources=resources,
        )
        for pattern in patterns:
            self.assertIn(pattern, text)
        self.assertIn("ORIGIN = 0x08107000, LENGTH = 0xF1000", text)
        for symbol, section in (
            ("bad-name", ".rodata.bad"),
            ("symbol", ".text.symbol"),
            ("symbol", ".data.symbol"),
        ):
            with self.assertRaises(ValueError):
                build.resource_placements(((symbol, section),))
        with self.assertRaisesRegex(ValueError, "listed twice"):
            build.resource_placements((("a", ".rodata.a"), ("a", ".rodata.b")))

    def test_required_resources_and_optional_support_are_checked(self):
        nm = (
            "08107000 00000010 r asset_my_media\n"
            "08107010 00000004 r cn_glyph_count\n"
            "08107020 00000010 t SpritesCompat::draw\n"
            "0e001000 00000010 t arduboyFont5x7()::font\n"
        )
        objects = (
            "08107000 l     O .extflash\t00000010 asset_my_media\n"
            "08107010 l     O .extflash\t00000004 cn_glyph_count\n"
        )
        placed = build.check_resources(
            nm,
            objects,
            0x100,
            (
                ("asset_my_media", ".rodata.asset_my_media"),
                ("cn_glyph_count", ".rodata.cn_glyph_count"),
            ),
            required=True,
        )
        self.assertEqual([item["symbol"] for item in placed], ["asset_my_media", "cn_glyph_count"])
        self.assertEqual(
            build.check_resources(nm, objects, 0x100, (("font5x7", ".rodata._ZL7font5x7"),)), []
        )
        with self.assertRaisesRegex(ValueError, "Required margin resource missing"):
            build.check_resources(
                nm, objects, 0x100, (("font5x7", ".rodata._ZL7font5x7"),), required=True
            )
        with self.assertRaisesRegex(ValueError, "stayed in main"):
            build.check_resources(
                nm.replace("08107000", "0e001000"),
                objects,
                0x100,
                (("asset_my_media", ".rodata.asset_my_media"),),
            )
        with self.assertRaisesRegex(ValueError, "without a real read-only object"):
            build.check_resources(nm, "", 0x100, (("asset_my_media", ".rodata.asset_my_media"),))
        build.check_symbols(nm, (), 0x100, optional=("SpritesCompat",))
        with self.assertRaisesRegex(ValueError, "support symbol stayed in main"):
            build.check_symbols(nm, (), 0x100, optional=("arduboyFont5x7",))

    def test_fixed_six_is_the_default_game_profile(self):
        self.assertEqual(
            build.FIXED_GAME_IDS,
            ("arduboy3d", "castle_boy", "hopper", "hollow", "lasers", "samegame"),
        )

    def test_catalogue_selection_is_opt_in_and_validated(self):
        catalog = build.load_arduboy30_catalog(build.REPO)
        self.assertEqual(len(catalog["games"]), 21)
        selected = build.arduboy30_selection(catalog, ["all"])
        self.assertEqual(len(selected), 21)
        with self.assertRaisesRegex(ValueError, "Unknown Arduboy 30 id"):
            build.arduboy30_selection(catalog, ["not-a-game"])

    def test_arduboy30_selection_only_enables_ids(self):
        header = build.arduboy30_header(
            [
                {"id": "pong", "app_class": "PongApp", "menu_label": "Pong"},
                {"id": "jumpboy", "app_class": "JumpBoyApp", "menu_label": "JumpBoy"},
            ]
        )
        self.assertIn("#define CRABIT_ARDUBOY30_COUNT 2", header)
        self.assertIn("#define CRABIT_ARDUBOY30_ENABLE_PONG 1", header)
        self.assertIn("#define CRABIT_ARDUBOY30_ENABLE_JUMPBOY 1", header)
        self.assertNotIn("PongApp", header)
        self.assertNotIn('"Pong"', header)
        empty = build.arduboy30_header([])
        self.assertIn("#define CRABIT_ARDUBOY30_COUNT 0", empty)
        self.assertNotIn("ENABLE_", empty)
        with self.assertRaisesRegex(ValueError, "collides after macro conversion"):
            build.arduboy30_header(
                [
                    {"id": "a-b", "app_class": "ABApp", "menu_label": "AB"},
                    {"id": "a_b", "app_class": "AB2App", "menu_label": "AB2"},
                ]
            )

    def test_registry_entries_are_checked_for_selected_ports(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            folder = repo / "firmware/rtl8720dn/NanoUI/app/apps/games/pong"
            folder.mkdir(parents=True)
            (folder / "app.h").write_text("class PongApp {};\n", encoding="utf-8")
            (folder / "README.md").write_text("# Pong\n", encoding="utf-8")
            license_text = b"MIT\n"
            (folder / "LICENSE").write_bytes(license_text)
            registry = repo / build.ARDUBOY30_REGISTRY
            registry.parent.mkdir(parents=True, exist_ok=True)
            registry.write_text(
                '#include "apps/games/pong/app.h"\n'
                "#if defined(CRABIT_ARDUBOY30_ENABLE_PONG)\n"
                '    entryFor<PongApp>("pong", "Pong", Category::CasualRhythm),\n#endif\n',
                encoding="utf-8",
            )
            game = {
                "id": "pong",
                "app_class": "PongApp",
                "menu_label": "Pong",
                "source": {"license_sha256": build.license_sha256(license_text)},
            }
            self.assertEqual(build.arduboy30_paths(repo, [game])[0], folder / "app.h")
            _text, entries = build.load_arduboy30_registry_entries(repo)
            self.assertEqual(
                entries["pong"], build.RegistryEntry("Pong", "PongApp", "CasualRhythm", False)
            )
            # A built-in game is never selectable through --arduboy30.
            registry.write_text(
                '#include "apps/games/hollow/app.h"\n'
                '    builtInEntryFor<HollowSeekerApp>("hollow", "Hollow Seeker", '
                "Category::JumpAction),\n",
                encoding="utf-8",
            )
            built_in = dict(
                game, id="hollow", app_class="HollowSeekerApp", menu_label="Hollow Seeker"
            )
            with self.assertRaisesRegex(ValueError, "not registered as selectable"):
                build.arduboy30_paths(repo, [built_in])
            registry.write_text(
                '#include "apps/games/pong/app.h"\n'
                "#if defined(CRABIT_ARDUBOY30_ENABLE_PONG)\n"
                '    entryFor<WrongApp>("pong", "Pong", Category::CasualRhythm),\n#endif\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "app class mismatch"):
                build.arduboy30_paths(repo, [game])

    def test_selected_ports_write_support_selectors_into_linker(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, sdk, tools, binaries, _shared = fake_tree(Path(tmp))
            output = repo / "build/with-ports"
            args = sdk_args(repo, sdk, tools, binaries, output, arduboy30=["pong"])

            def injected(command, log, *, cwd=None):
                raise RuntimeError("stop after staging")

            with (
                patch.object(build, "REPO", repo),
                patch.object(build, "load_arduboy30_catalog", return_value={"games": []}),
                patch.object(build, "load_arduboy30_registry_entries", return_value=("", {})),
                patch.object(build, "check_registry_catalog", return_value=None),
                patch.object(
                    build,
                    "arduboy30_selection",
                    return_value=[
                        {
                            "id": "pong",
                            "namespace": "PongSandbox",
                            "app_class": "PongApp",
                            "menu_label": "Pong",
                        }
                    ],
                ),
                patch.object(build, "arduboy30_paths", return_value=[]),
                patch.object(build.shutil, "which", return_value="mock-pwsh"),
                patch.object(build, "run", side_effect=injected),
            ):
                with self.assertRaisesRegex(RuntimeError, "stop after staging"):
                    build.build(args)
            report = json.loads((output / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["game_profile"], "arduboy30-catalogue")
            self.assertEqual(report["arduboy30"], ["pong"])
            self.assertEqual(report["support_selectors"], list(build.SUPPORT_SELECTORS))
            self.assertEqual(
                report["selectors"][-len(build.SUPPORT_SELECTORS) :],
                list(build.SUPPORT_SELECTORS),
            )
            self.assertEqual(report["failed_stage"], "compile")
            linker = (output / "split-games.ld").read_text(encoding="utf-8")
            for name in build.ARDUBOY30_SUPPORT_SELECTORS:
                token = (
                    name
                    if "::" not in name
                    else "".join(str(len(part)) + part for part in name.split("::"))
                )
                self.assertIn(f".text.*{token}* .rodata.*{token}*", linker)
            # Only a catalogue selection force-loads the audited libm members.
            self.assertIn("*libm.a:lib_a-s_matherr.o(.text* .rodata*)", linker)
            self.assertIn("LENGTH = 0xF1000", linker)
            selected = (output / "NanoUI/app/arduboy30_selected.h").read_text(encoding="utf-8")
            self.assertIn("#define CRABIT_ARDUBOY30_ENABLE_PONG 1", selected)

    def test_math_patterns_are_exact_members_and_tolerate_absence(self):
        table = build.ARDUBOY30_MATH_OBJECTS
        self.assertEqual(len(table), 29)
        members = [member for member, _symbol, _sections in table]
        self.assertEqual(len(set(members)), len(members))
        patterns = build.arduboy30_math_patterns(table)
        for pattern, (member, _symbol, sections) in zip(patterns, table):
            self.assertEqual(pattern, f"*libm.a:{member}({' '.join(sections)})")
            self.assertNotIn("libm.a:*(", pattern)
        text = build.split_linker("MEMORY\n{\n}\nSECTIONS\n{\n}\n", ("Foo",), math_objects=table)
        self.assertNotIn("--whole-archive", text)
        self.assertIn("*libm.a:lib_a-s_matherr.o(.text* .rodata*)", text)
        # Absent members are never required: an empty image passes unchanged.
        self.assertEqual(build.check_arduboy30_math("", 0x1000, table), [])
        good = "08107010 00000010 T floor\n08107020 00000100 T __kernel_rem_pio2\n"
        self.assertEqual(
            build.check_arduboy30_math(good, 0x1000, table), ["__kernel_rem_pio2", "floor"]
        )
        with self.assertRaisesRegex(ValueError, "not in extension"):
            build.check_arduboy30_math("0e0840e0 00000108 T floor\n", 0x1000, table)

    def test_symbols_must_exist_inside_extension(self):
        text = "08107000 00000010 t NewGame::tick()\r\n08107010 00000008 r vtable for NewApp\r\n"
        build.check_symbols(text, ("NewGame", "NewApp"), 32)
        for name in ("Missing", "Game"):
            with self.assertRaises(ValueError):
                build.check_symbols(text, (name,), 32)
        for bad in (
            "0e007000 00000010 t NewGame::tick()",
            "08107018 00000010 t NewGame::tick()",
            "08107000 00000000 t NewGame::tick()",
        ):
            with self.assertRaises(ValueError):
                build.check_symbols(bad, ("NewGame",), 32)

    def test_game_requires_code_and_readonly_assets_and_weak_symbols_count(self):
        code = "08107000 00000008 W NewGame::tick()\n"
        assets = "08107008 00000008 r NewGame::sprites\n"
        build.check_symbols(code + assets, ("NewGame",), 16, asset_names=("NewGame",))
        for text in (code, assets, code + assets.replace("08107008", "0e007008")):
            with self.assertRaises(ValueError):
                build.check_symbols(text, ("NewGame",), 16, asset_names=("NewGame",))
        build.check_symbols("08107000 00000008 V vtable for NewApp", ("NewApp",), 16)
        namespace = build.GAME_NAMESPACES[-1]
        with self.assertRaises(ValueError):
            build.check_symbols(
                f"08107000 00000008 W {namespace}::tick()\n"
                f"08107008 00000008 V vtable for {namespace}::App",
                (namespace,),
                16,
                asset_names=(namespace,),
            )

    def test_section_parser(self):
        self.assertEqual(
            build.parse_sections(
                " 0 .extflash 00000020 08107000 08107000 00027000 2**3\r\n CONTENTS"
            ),
            {".extflash": (32, 0x08107000, 0x08107000)},
        )

    def test_code_section_assets_require_elf_object_type(self):
        text = "08107000 00000008 T NewGame::tick()\n08107008 00000008 t NewGame::pixels\n"
        objects = "08107008 l     O .extflash\t00000008 NewGame::pixels\n"
        build.check_symbols(text, ("NewGame",), 16, asset_names=("NewGame",), objects=objects)
        for wrong in (
            "",
            objects.replace("O .extflash", "F .extflash"),
            objects.replace("08107008", "0e007008"),
        ):
            with self.assertRaises(ValueError):
                build.check_symbols(text, ("NewGame",), 16, asset_names=("NewGame",), objects=wrong)

    def test_auth_only_from_template(self):
        template = '#pragma once\n#define CRABIT_BLE_AUTH_CODE "REPLACE"\n'
        self.assertIn('#define CRABIT_BLE_AUTH_CODE "000000"', build.public_header(template))
        for text in ("", template * 2, template.replace("REPLACE", "000000")):
            with self.assertRaises(ValueError):
                build.public_header(text)

    def test_profile_is_copy_only(self):
        path = build.REPO / "firmware/rtl8720dn/NanoUI/src/CrabitBuildProfile.h"
        original = path.read_text(encoding="utf-8")
        result = build.experimental_profile(original)
        self.assertIn("#define CRABIT_BW16_NETWORK_GAME 0", result)
        self.assertIn("#define CRABIT_BW16_ARDUBOY_PORTS 1", result)
        self.assertEqual(
            result.replace(
                "\n#define CRABIT_BW16_ARDUBOY_PORTS 1\n#define CRABIT_BW16_NETWORK_GAME 0", "", 1
            ),
            original,
        )
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        with self.assertRaises(ValueError):
            build.experimental_profile("changed")

    def test_sdk_profile_macros_are_opt_in(self):
        profile = "#define CRABIT_BUILD_PROFILE_H\n"
        baseline = build.sdk_app_profile(profile)
        self.assertIn("#define CRABIT_BW16_SDK_APP 1", baseline)
        self.assertIn("#define CRABIT_BW16_UI_FRAME_TRACE 1", baseline)
        self.assertNotIn("CRABIT_BW16_MEM_PROBE", baseline)
        probe = build.sdk_app_profile(profile, memory_probe=True)
        self.assertEqual(
            probe,
            baseline.replace(
                "#define CRABIT_BW16_UI_FRAME_TRACE 1",
                "#define CRABIT_BW16_UI_FRAME_TRACE 1\n#define CRABIT_BW16_MEM_PROBE 1",
            ),
        )
        with self.assertRaises(ValueError):
            build.sdk_app_profile("changed")

    def test_sdk_memory_probe_requires_explicit_app(self):
        with self.assertRaisesRegex(ValueError, "--sdk-memory-probe requires --sdk-app"):
            build.build(argparse.Namespace(sdk_memory_probe=True))

    def test_sdk_include_flag_rejects_unsafe_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            safe = Path(tmp) / "sdk_include"
            self.assertEqual(build.sdk_include_flag(safe), f"-I{safe.resolve().as_posix()}")
            for name in (
                "with space/sdk_include",
                "with'quote/sdk_include",
                'with"quote/sdk_include',
            ):
                with self.assertRaisesRegex(ValueError, "without whitespace or quotes"):
                    build.sdk_include_flag(Path(tmp) / name)

    def test_sdk_app_headers_reject_unstaged_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "app.h").write_text("// app\n", encoding="utf-8")
            (folder / "part.h").write_text("// part\n", encoding="utf-8")
            self.assertEqual(build.sdk_app_headers(folder), ("app.h", "part.h"))
            (folder / "extra.cpp").write_text("// not staged\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "stages only .h files"):
                build.sdk_app_headers(folder)
            (folder / "extra.cpp").unlink()
            (folder / "app.h").unlink()
            with self.assertRaisesRegex(ValueError, "must provide app.h"):
                build.sdk_app_headers(folder)

    def test_sdk_app_rejects_public_headers_outside_bw16_subset(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "app.json").write_text(
                json.dumps({"schema_version": 1, "id": "probe", "title": "Probe"}),
                encoding="utf-8",
            )
            (folder / "app.h").write_text(
                '#include "crabit/sdk.h"\n#include "crabit/sensors.h"\n', encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "bw16-experience does not provide"):
                build.load_sdk_app(folder)

    def test_sdk_app_preparation_reaches_compile_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, sdk, tools, binaries, _shared = fake_tree(Path(tmp))
            app = build.REPO / "sdk/examples/timer"
            output = repo / "build/sdk-app"
            args = sdk_args(repo, sdk, tools, binaries, output, sdk_app=app)
            calls = []

            def reach_compile(command, log, *, cwd=None):
                calls.append([str(item) for item in command])
                raise RuntimeError("compile boundary reached")

            with (
                patch.object(build, "REPO", repo),
                patch.object(build.shutil, "which", return_value="mock-pwsh"),
                patch.object(build, "run", side_effect=reach_compile),
            ):
                with self.assertRaisesRegex(RuntimeError, "compile boundary reached"):
                    build.build(args)

            report = json.loads((output / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["failed_stage"], "compile")
            self.assertEqual(report["game_profile"], "fixed-six-pre-catalogue")
            self.assertEqual(report["arduboy30"], [])
            self.assertEqual(report["arduboy30_built_in"], list(build.FIXED_GAME_IDS))
            self.assertEqual(report["sdk_app"]["id"], "timer")
            self.assertEqual(report["sdk_app"]["title"], "Timer")
            sketch = output / "NanoUI"
            self.assertTrue((sketch / "src/sdk_app/app.h").is_file())
            self.assertTrue((sketch / "src/sdk_app/timer_model.h").is_file())
            self.assertTrue((sketch / "src/sdk_include/crabit/sdk.h").is_file())
            self.assertTrue((sketch / "src/sdk_include/NanoUI/NanoUI.h").is_file())
            self.assertTrue((sketch / "src/sdk_internal/crabit_sdk_app_launch.h").is_file())
            self.assertTrue((sketch / "src/sdk_entry/crabit_sdk_app_entry.cpp").is_file())
            self.assertEqual(
                (sketch / "src/sdk_include/crabit/sdk.h").read_bytes(),
                (build.REPO / "sdk/include/crabit/sdk.h").read_bytes(),
            )
            profile = (sketch / "src/CrabitBuildProfile.h").read_text(encoding="utf-8")
            self.assertIn("#define CRABIT_BW16_SDK_APP 1", profile)
            self.assertIn("#define CRABIT_BW16_UI_FRAME_TRACE 1", profile)
            self.assertNotIn("#define CRABIT_BW16_MEM_PROBE 1", profile)
            config = (sketch / "config.h").read_text(encoding="utf-8")
            for macro in ("DIAG_ATTACH_TRACE", "DIAG_ATTACH_ADMISSION_ONLY"):
                self.assertIn(f"#define CRABIT_BW16_{macro} 0\n", config)
            self.assertFalse((sketch / "app/arduboy30_selected.h").exists())
            compile_calls = [call for call in calls if call and call[0] == "mock-cli"]
            self.assertEqual(len(compile_calls), 1)
            command = compile_calls[0]
            self.assertIn(f"compiler.c.extra_flags={report['sdk_app']['include_flag']}", command)
            self.assertIn(str(sketch), command)
            self.assertIn("--library", command)

    def test_fixed_six_build_has_no_catalogue_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, sdk, tools, binaries, _shared = fake_tree(Path(tmp))
            output = repo / "build/fixed-six"
            args = sdk_args(repo, sdk, tools, binaries, output)
            calls = []

            def reach_compile(command, log, *, cwd=None):
                calls.append([str(item) for item in command])
                raise RuntimeError("compile boundary reached")

            with (
                patch.object(build, "REPO", repo),
                patch.object(build.shutil, "which", return_value="mock-pwsh"),
                patch.object(build, "run", side_effect=reach_compile),
            ):
                with self.assertRaisesRegex(RuntimeError, "compile boundary reached"):
                    build.build(args)

            report = json.loads((output / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["failed_stage"], "compile")
            self.assertEqual(report["game_profile"], "fixed-six-pre-catalogue")
            self.assertEqual(report["arduboy30"], [])
            self.assertEqual(report["sdk_app"], None)
            self.assertEqual(report["split_app_selectors"], [])
            self.assertTrue(report["split_apps"])
            self.assertTrue(all(entry["placement"] == "main" for entry in report["split_apps"]))
            self.assertEqual(
                tuple(report["selectors"]),
                (
                    *build.DEFAULT_SELECTORS,
                    build.ARDUBOY30_FOLDER_SELECTOR,
                    *build.SUPPORT_SELECTORS,
                ),
            )
            self.assertEqual(report["support_selectors"], list(build.SUPPORT_SELECTORS))
            self.assertEqual(
                [item["symbol"] for item in report["resource_sections"]],
                [symbol for symbol, _section in build.RESOURCE_SECTIONS],
            )
            sketch = output / "NanoUI"
            self.assertFalse((sketch / "src/sdk_app").exists())
            self.assertFalse((sketch / "app/arduboy30_selected.h").exists())
            self.assertFalse((sketch / "app/arduboy30_registry.h").exists())
            linker = (output / "split-games.ld").read_text(encoding="utf-8")
            for pattern in build.resource_patterns():
                self.assertIn(pattern, linker)
            for selector in build.SUPPORT_SELECTORS:
                token = (
                    selector
                    if "::" not in selector
                    else "".join(str(len(part)) + part for part in selector.split("::"))
                )
                self.assertIn(f".text.*{token}*", linker)
            compile_calls = [call for call in calls if call and call[0] == "mock-cli"]
            self.assertEqual(len(compile_calls), 1)
            self.assertFalse(
                any(item.startswith("compiler.c.extra_flags=") for item in compile_calls[0])
            )

    def test_registry_extension_app_must_not_leak_to_main(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, sdk, tools, binaries, _shared = fake_tree(Path(tmp))
            shutil.copy2(FIXTURE_REGISTRY, repo / build.SPLIT_APP_REGISTRY)
            output = repo / "build/ordinary-app"
            args = sdk_args(repo, sdk, tools, binaries, output)

            def injected(command, log, *, cwd=None):
                name = Path(command[0]).name
                if command[0] == "mock-cli":
                    elf = output / "compile/application.axf"
                    elf.parent.mkdir(parents=True, exist_ok=True)
                    elf.write_bytes(b"\x7fELF" + b"\0" * 60)
                    return ""
                if name == "arm-none-eabi-objdump.exe" and log.name == "sections.log":
                    return " 0 .extflash 00001000 08107000 08107000 00027000 2**4\n"
                if name == "arm-none-eabi-nm.exe":
                    names = (*build.DEFAULT_SELECTORS, build.ARDUBOY30_FOLDER_SELECTOR)
                    lines = []
                    for index, app_class in enumerate(names):
                        code = 0x08107000 + index * 0x20
                        data = code + 0x10
                        lines.append(f"{code:08x} 00000010 t {app_class}::tick()\n")
                        lines.append(f"{data:08x} 00000010 r {app_class}::label\n")
                    for index, symbol in enumerate(build.REQUIRED_GAME_LOGIC):
                        address = 0x08107000 + (len(names) + index) * 0x20
                        lines.append(f"{address:08x} 00000010 t {symbol}()\n")
                    # The fixture extension App leaked into the main image.
                    lines.append("0e001000 00000010 t FixturePanelApp::tick()\n")
                    return "".join(lines)
                return ""

            with (
                patch.object(build, "REPO", repo),
                patch.object(build.shutil, "which", return_value="mock-pwsh"),
                patch.object(build, "run", side_effect=injected),
            ):
                with self.assertRaisesRegex(ValueError, "Ordinary App stayed in main"):
                    build.build(args)

            report = json.loads((output / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["failed_stage"], "split_apps")
            self.assertEqual(report["split_app_selectors"], ["FixturePanelApp"])
            self.assertIn("FixturePanelApp", report["split_app_selectors"])
            self.assertEqual(report["symbol_checks"], "PASS")
            self.assertNotIn("split_app_checks", report)
            linker = (output / "split-games.ld").read_text(encoding="utf-8")
            self.assertIn(".text.*FixturePanelApp* .rodata.*FixturePanelApp*", linker)

    def test_output_path_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            sdk = root / "sdk"
            sdk.mkdir()
            safe = repo / "build/fresh"
            self.assertEqual(build.validate_output(safe, repo, [sdk]), safe.resolve())
            for path in (repo, root, repo / "tools/new", sdk / "new", root / "sdk"):
                with self.assertRaises(ValueError):
                    build.validate_output(path, repo, [sdk])
            safe.mkdir(parents=True)
            with self.assertRaises(ValueError):
                build.validate_output(safe, repo, [sdk])

    def test_copy_never_opens_auth_or_backups(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / "source", Path(tmp) / "target"
            source.mkdir()
            for name in ("ble_auth.local.h", "BLE_AUTH.LOCAL.H", "font.bak", "good.cpp"):
                (source / name).touch()
            (source / "build-old").mkdir()
            (source / "nested").mkdir()
            (source / "nested/ble_auth.local.h").touch()
            forbidden = {str(p) for p in source.rglob("*") if p.is_file() and p.name != "good.cpp"}
            real_open = builtins.open

            def guarded_open(file, *args, **kwargs):
                if str(file) in forbidden:
                    raise AssertionError("Forbidden input opened")
                return real_open(file, *args, **kwargs)

            with patch.object(builtins, "open", side_effect=guarded_open):
                build.copy_clean(source, target)
            self.assertEqual(
                sorted(p.relative_to(target).as_posix() for p in target.rglob("*")),
                ["good.cpp", "nested"],
            )

    def test_stock_copy_excludes_generated_not_dependencies(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / "tools", Path(tmp) / "fresh"
            (source / "bsp/image/PMU_bins/NONE").mkdir(parents=True)
            for name in (
                "application.axf",
                "application.map",
                "km0_km4_image2.bin",
                "ram_2.bin",
                "postbuild_img2_arduino_windows.exe",
                "bsp/image/km0_image2_all.bin",
                "bsp/image/PMU_bins/NONE/km0_image2_all.bin",
            ):
                (source / name).touch()
            build.copy_clean(source, target, stock_tools=True)
            self.assertFalse((target / "application.axf").exists())
            self.assertFalse((target / "bsp/image/km0_image2_all.bin").exists())
            self.assertTrue((target / "bsp/image/PMU_bins/NONE/km0_image2_all.bin").exists())
            self.assertTrue((target / "postbuild_img2_arduino_windows.exe").exists())

    def test_zero_exit_failure_logs_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "command.log"
            for text in (
                b"The system cannot find the file specified",
                b"Invalid number of parameters",
                b"fatal error: missing",
                b"Access is denied",
            ):
                with patch.object(
                    build.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, text)
                ):
                    with self.assertRaises(RuntimeError):
                        build.run(["never-executed"], log)
                    self.assertEqual(log.read_bytes(), text)
            with patch.object(
                build.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0, b"1 file(s) copied.\nis_law = 1"),
            ):
                build.run(["never-executed"], log)

    def test_compile_evidence_survives_symbol_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, sdk, tools, binaries, _shared = fake_tree(Path(tmp))
            output = repo / "build/symbol-fail"
            args = sdk_args(repo, sdk, tools, binaries, output)

            def injected(command, log, *, cwd=None):
                name = Path(command[0]).name
                if command[0] == "mock-cli":
                    elf = output / "compile/application.axf"
                    elf.parent.mkdir(parents=True, exist_ok=True)
                    elf.write_bytes(b"\x7fELF" + b"\0" * 60)
                    return ""
                if name == "arm-none-eabi-objdump.exe" and log.name == "sections.log":
                    return " 0 .extflash 00000020 08107000 08107000 00027000 2**4\n"
                if name == "arm-none-eabi-nm.exe":
                    raise RuntimeError("simulated symbol failure")
                return ""

            with (
                patch.object(build, "REPO", repo),
                patch.object(build.shutil, "which", return_value="mock-pwsh"),
                patch.object(build, "run", side_effect=injected),
            ):
                with self.assertRaisesRegex(RuntimeError, "simulated symbol failure"):
                    build.build(args)
            report = json.loads((output / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["compile_link"], "PASS")
            self.assertEqual(report["extension_checks"], "PASS")
            self.assertEqual(report["sections"][".extflash"]["bytes"], 32)
            self.assertEqual(report["failed_stage"], "symbols")
            self.assertIn("simulated symbol failure", report["failure"])
            self.assertNotIn("symbol_checks", report)
            self.assertNotIn("main_only_extract", report)
            self.assertNotIn("fresh_stock_pack", report)
            self.assertEqual(report["status"], "FAIL")
            self.assertTrue(report["original_sdk_archive_unchanged"])

    def test_archive_hash_finally_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, sdk, tools, binaries, shared = fake_tree(root)
            archive = sdk / "variants/common_libs/lib_arduino.a"
            for mutate in (False, True):
                output = repo / "build" / str(mutate)
                args = sdk_args(repo, sdk, tools, binaries, output)

                def fail(*args, **kwargs):
                    if mutate:
                        archive.write_bytes(b"changed")
                    raise RuntimeError("simulated compile failure; no command executed")

                with (
                    patch.object(build, "REPO", repo),
                    patch.object(build.shutil, "which", return_value="mock-pwsh"),
                    patch.object(build, "run", side_effect=fail),
                ):
                    with self.assertRaises(RuntimeError):
                        build.build(args)
                report = json.loads((output / "report.json").read_text(encoding="utf-8"))
                self.assertEqual(report["original_sdk_archive_unchanged"], not mutate)
                self.assertFalse(report["flashable"])
                self.assertEqual(report["hardware"], "NOT TESTED")
                self.assertEqual(report["status"], "FAIL")
                for header in (
                    "command_router.h",
                    "comms_link.h",
                    "topics.h",
                    "weather_contract.h",
                ):
                    staged = output / "NanoUI/src/crabit_shared" / header
                    self.assertEqual(staged.read_bytes(), (shared / header).read_bytes())


if __name__ == "__main__":
    unittest.main()
