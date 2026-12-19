#!/usr/bin/env python3
"""Randomize the manager's static identity for spoofed builds."""

from __future__ import annotations

import argparse
import os
import random
import re
import secrets
import shutil
import string
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

OLD_APP_ID = "com.resukisu.resukisu"
OLD_SRC_PKG = "org.bakasu.bakasu"
OLD_AIDL_PKG = "org.bakasu.rootService"

DEFAULT_APP_ID_LINE = f'extra["defaultManagerPackageName"] = "{OLD_APP_ID}"'
DEFAULT_APP_NAME_LINE = (
    'extra["defaultManagerAppName"] = if (extra["isPrBuild"] == true) "BakaSU PR" else "BakaSU"'
)
SPOOFED_FLAG_LINE = (
    'val isSpoofedBuild = project.findProperty("IS_SPOOFED_BUILD")?.toString()?.toBoolean() ?: false'
)
SPOOFED_FLAG_REPLACEMENT = (
    'val isSpoofedBuild = project.findProperty("IS_SPOOFED_BUILD")?.toString()?.toBoolean() ?: true'
)

APP_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
KSUD_LIB_PATTERN = re.compile(r"^lib([a-z][a-z0-9_]{3,})\.so$")
INTENT_FILTER_PATTERN = re.compile(r"\s*<intent-filter>.*?</intent-filter>", re.DOTALL)
STRIPPED_FILTER_MARKERS = (
    'android:mimeType="application/zip"',
    'android:mimeType="application/vnd.android.package-archive"',
)

SKIP_DIRS = {".git", ".gradle", ".idea", ".kotlin", "__pycache__", "build"}
TEXT_EXTENSIONS = {
    ".aidl",
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hpp",
    ".java",
    ".kt",
    ".kts",
    ".pro",
    ".txt",
    ".xml",
}
EXACT_EXTRA_FILES = {
    "lint-rules/src/main/resources/META-INF/services/com.android.tools.lint.client.api.IssueRegistry",
}
RESERVED_SEGMENTS = {
    "abstract",
    "action",
    "adbroot",
    "assert",
    "bakasu",
    "boolean",
    "break",
    "byte",
    "case",
    "catch",
    "char",
    "class",
    "com",
    "const",
    "continue",
    "default",
    "do",
    "double",
    "else",
    "enum",
    "extends",
    "false",
    "final",
    "finally",
    "float",
    "for",
    "goto",
    "if",
    "implements",
    "import",
    "instanceof",
    "int",
    "interface",
    "kernelsu",
    "ksu",
    "ksud",
    "long",
    "magica",
    "native",
    "new",
    "null",
    "object",
    "org",
    "package",
    "private",
    "protected",
    "public",
    "return",
    "root",
    "short",
    "static",
    "strictfp",
    "super",
    "switch",
    "synchronized",
    "this",
    "throw",
    "throws",
    "transient",
    "true",
    "try",
    "typeof",
    "val",
    "var",
    "void",
    "volatile",
    "webui",
    "when",
    "while",
}
SOURCE_ROOT_MOVES: Sequence[Tuple[str, str, str]] = (
    ("baselineprofile/src/main/java", OLD_SRC_PKG, "src"),
    ("common/src/main/aidl", OLD_AIDL_PKG, "aidl"),
    ("common/src/main/java", OLD_SRC_PKG, "src"),
    ("lint-rules/src/main/kotlin", OLD_SRC_PKG, "src"),
    ("mobile/src/main/java", OLD_SRC_PKG, "src"),
    ("wear/src/main/java", OLD_SRC_PKG, "src"),
)
COMPONENT_CLASSES: Sequence[str] = (
    "BaseKernelSUApplication",
    "KernelSUApplication",
    "AppZygotePreload",
    "MagicaService",
    "BootCompletedReceiver",
    "MainActivityAlias",
    "MainActivity",
    "ManagerActivity",
    "RemoteWebUIActivity",
    "WebUIActivity",
    "BridgeRequestActivity",
    "WearBridgeSetupActivity",
    "BackgroundCropActivity",
    "CompanionBridgeService",
    "BridgeCompanionDeviceService",
    "DownloadService",
    "FilePickerActivity",
)
# Java enforces matching filenames; Kotlin filenames are only renamed when harmless.
REQUIRED_JAVA_RENAMES: Sequence[Tuple[str, str]] = (
    ("common/src/main/java/{src}/{magica}/AppZygotePreload.java", "AppZygotePreload"),
    ("common/src/main/java/{src}/{magica}/MagicaService.java", "MagicaService"),
    ("common/src/main/java/{src}/{magica}/BootCompletedReceiver.java", "BootCompletedReceiver"),
)
INTENT_STRIP_MANIFESTS: Sequence[str] = (
    "mobile/src/main/AndroidManifest.xml",
    "wear/src/main/AndroidManifest.xml",
)
LEFTOVER_NEEDLES = (
    OLD_APP_ID,
    "org.bakasu",
    "org/bakasu",
    "org_bakasu",
    'android:scheme="ksu"',
    '"libksud.so"',
    'System.loadLibrary("kernelsu")',
    'getNativeLibraryPath("ksud")',
    'getNativeLibraryPath("adbroot")',
    "KernelSUApplication",
    "AppZygotePreload",
    "MagicaService",
    "BootCompletedReceiver",
)


def random_segment(rng: random.Random, used: set, length: int = 6) -> str:
    while True:
        word = "".join(rng.choice(string.ascii_lowercase) for _ in range(length))
        if word not in RESERVED_SEGMENTS and word not in used:
            used.add(word)
            return word


def random_class_name(rng: random.Random, used: set, length: int = 10) -> str:
    while True:
        word = "".join(rng.choice(string.ascii_lowercase) for _ in range(length))
        name = word.capitalize()
        if word not in RESERVED_SEGMENTS and name not in used:
            used.add(name)
            return name


def validate_app_id(app_id: str) -> str:
    if not APP_ID_PATTERN.match(app_id):
        raise ValueError(f"Invalid applicationId: {app_id!r}")
    if app_id == OLD_APP_ID:
        raise ValueError(f"Spoofed applicationId must differ from {OLD_APP_ID}")
    for segment in app_id.split("."):
        if segment in RESERVED_SEGMENTS:
            raise ValueError(f"Invalid applicationId segment {segment!r} in {app_id!r}")
    return app_id


def validate_ksud_lib_name(lib_name: str) -> Tuple[str, str]:
    match = KSUD_LIB_PATTERN.match(lib_name)
    if not match:
        raise ValueError(f"Invalid ksud library name: {lib_name!r} (expected lib<name>.so)")
    stem = match.group(1)
    if stem == "ksud":
        raise ValueError("Spoofed ksud library name must differ from 'libksud.so'")
    return lib_name, stem


def collect_target_files(manager_dir: Path) -> List[Path]:
    targets: List[Path] = []
    for root, dirnames, filenames in os.walk(manager_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        root_path = Path(root)
        for filename in sorted(filenames):
            file_path = root_path / filename
            rel_posix = file_path.relative_to(manager_dir).as_posix()
            if file_path.suffix in TEXT_EXTENSIONS or rel_posix in EXACT_EXTRA_FILES:
                targets.append(file_path)
    return targets


def validate_preconditions(manager_dir: Path) -> None:
    root_gradle = manager_dir / "build.gradle.kts"
    if not root_gradle.is_file():
        raise FileNotFoundError(f"Missing manager build script: {root_gradle}")
    gradle_text = root_gradle.read_text(encoding="utf-8")
    for required_line in (DEFAULT_APP_ID_LINE, DEFAULT_APP_NAME_LINE, SPOOFED_FLAG_LINE):
        if gradle_text.count(required_line) != 1:
            raise RuntimeError(
                f"Expected exactly one occurrence of {required_line!r} in {root_gradle} "
                "(is the tree already spoofed?)"
            )
    if gradle_text.index(SPOOFED_FLAG_LINE) > gradle_text.index('extra["managerVersionName"] = getGitDescribe()'):
        raise RuntimeError(
            "isSpoofedBuild must be declared before getGitDescribe() in manager/build.gradle.kts"
        )

    for base_rel, old_pkg, _ in SOURCE_ROOT_MOVES:
        src_dir = manager_dir / base_rel / old_pkg.replace(".", "/")
        if not src_dir.is_dir():
            raise FileNotFoundError(
                f"Expected source directory not found: {src_dir} (is the tree already spoofed?)"
            )
    magica_dir = manager_dir / "common/src/main/java" / OLD_SRC_PKG.replace(".", "/") / "magica"
    if not magica_dir.is_dir():
        raise FileNotFoundError(f"Expected directory not found: {magica_dir}")


def strip_fingerprint_intent_filters(text: str) -> Tuple[str, int]:
    removed = 0

    def repl(match: re.Match) -> str:
        nonlocal removed
        block = match.group(0)
        if any(marker in block for marker in STRIPPED_FILTER_MARKERS):
            removed += 1
            return ""
        return block

    return INTENT_FILTER_PATTERN.sub(repl, text), removed


def prune_empty_parents(start: Path, stop_at: Path) -> None:
    current = start
    stop_resolved = stop_at.resolve()
    while current.resolve() != stop_resolved:
        if any(current.iterdir()):
            break
        current.rmdir()
        current = current.parent


def spoof_manager(
    manager_dir: Path,
    app_id: Optional[str],
    app_name: Optional[str],
    ksud_lib_name: Optional[str],
    seed: Optional[int],
    dry_run: bool,
) -> Dict[str, str]:
    manager_dir = manager_dir.resolve()
    validate_preconditions(manager_dir)

    rng = random.Random(seed) if seed is not None else secrets.SystemRandom()
    used: set = set()
    pkg1 = random_segment(rng, used)
    pkg2 = random_segment(rng, used)
    pkg3 = random_segment(rng, used)
    aidl3 = random_segment(rng, used)
    magica_pkg = random_segment(rng, used)
    launch_action = random_segment(rng, used, length=8).upper()
    fileprovider_suffix = random_segment(rng, used, length=8)
    wearfiles_suffix = random_segment(rng, used, length=8)
    webui_affinity = random_segment(rng, used, length=8)
    deep_link_scheme = random_segment(rng, used, length=7)
    internal_scheme = random_segment(rng, used, length=8)
    log_tag = random_class_name(rng, used, length=8)

    if app_id is not None:
        new_app_id = validate_app_id(app_id)
    else:
        app1 = random_segment(rng, used)
        app2 = random_segment(rng, used)
        app3 = random_segment(rng, used)
        new_app_id = f"{app1}.{app2}.{app3}"

    if app_name is not None:
        cleaned_app_name = app_name.strip()
        if not cleaned_app_name or '"' in cleaned_app_name or "\\" in cleaned_app_name:
            raise ValueError(f"Invalid app name: {app_name!r}")
        new_app_name = cleaned_app_name
    else:
        new_app_name = random_segment(rng, used, length=6).capitalize()

    if ksud_lib_name is not None:
        new_ksud_lib, new_ksud_stem = validate_ksud_lib_name(ksud_lib_name)
        used.add(new_ksud_stem)
    else:
        new_ksud_stem = random_segment(rng, used, length=8)
        new_ksud_lib = f"lib{new_ksud_stem}.so"

    new_core_stem = random_segment(rng, used, length=8)
    new_adb_stem = random_segment(rng, used, length=8)
    new_core_lib = f"lib{new_core_stem}.so"
    new_adb_lib = f"lib{new_adb_stem}.so"

    class_map: Dict[str, str] = {}
    for cls_name in COMPONENT_CLASSES:
        class_map[cls_name] = random_class_name(rng, used, length=10)

    class_pattern = re.compile(
        r"\b(" + "|".join(sorted(class_map.keys(), key=len, reverse=True)) + r")\b"
    )

    new_src_pkg = f"{pkg1}.{pkg2}.{pkg3}"
    new_src_slash = f"{pkg1}/{pkg2}/{pkg3}"
    new_src_jni = f"{pkg1}_{pkg2}_{pkg3}"
    new_aidl_pkg = f"{pkg1}.{pkg2}.{aidl3}"

    # Longest and most specific replacements must run before broader package rules.
    ordered_replacements: List[Tuple[str, str]] = [
        (
            f"{OLD_SRC_PKG.replace('.', '_')}_magica_AppZygotePreload_",
            f"{new_src_jni}_{magica_pkg}_{class_map['AppZygotePreload']}_",
        ),
        (
            f"{OLD_SRC_PKG}.magica.LAUNCH",
            f"{new_src_pkg}.{magica_pkg}.{launch_action}",
        ),
        (OLD_AIDL_PKG, new_aidl_pkg),
        (OLD_AIDL_PKG.replace(".", "/"), f"{pkg1}/{pkg2}/{aidl3}"),
        (OLD_AIDL_PKG.replace(".", "_"), f"{pkg1}_{pkg2}_{aidl3}"),
        (OLD_SRC_PKG, new_src_pkg),
        (OLD_SRC_PKG.replace(".", "/"), new_src_slash),
        (OLD_SRC_PKG.replace(".", "_"), new_src_jni),
        (f"{new_src_pkg}.magica", f"{new_src_pkg}.{magica_pkg}"),
        (f"{new_src_slash}/magica", f"{new_src_slash}/{magica_pkg}"),
        (".fileprovider", f".{fileprovider_suffix}"),
        (".wearfiles", f".{wearfiles_suffix}"),
        ("${applicationId}.webui", f"${{applicationId}}.{webui_affinity}"),
        ('android:scheme="ksu"', f'android:scheme="{deep_link_scheme}"'),
    ]

    exact_file_replacements: Dict[str, List[Tuple[str, str]]] = {
        "build.gradle.kts": [
            (DEFAULT_APP_ID_LINE, f'extra["defaultManagerPackageName"] = "{new_app_id}"'),
            (DEFAULT_APP_NAME_LINE, f'extra["defaultManagerAppName"] = "{new_app_name}"'),
            (SPOOFED_FLAG_LINE, SPOOFED_FLAG_REPLACEMENT),
        ],
        "common/src/main/cpp/CMakeLists.txt": [
            ('project("kernelsu")', f'project("{new_core_stem}")'),
            ("add_library(kernelsu", f"add_library({new_core_stem}"),
            ("target_include_directories(kernelsu ", f"target_include_directories({new_core_stem} "),
            ("        kernelsu\n", f"        {new_core_stem}\n"),
            ("add_library(adbroot SHARED adbroot.cc)", f"add_library({new_adb_stem} SHARED adbroot.cc)"),
            ("target_link_libraries(adbroot ${log-lib})", f"target_link_libraries({new_adb_stem} ${{log-lib}})"),
        ],
        "common/src/main/java/org/bakasu/bakasu/Natives.kt": [
            ('System.loadLibrary("kernelsu")', f'System.loadLibrary("{new_core_stem}")'),
        ],
        "common/src/main/java/org/bakasu/bakasu/magica/AppZygotePreload.java": [
            ('public static final String TAG = "KernelSUMagica";', f'public static final String TAG = "{log_tag}";'),
            ('new File(appInfo.nativeLibraryDir, "libksud.so")', f'new File(appInfo.nativeLibraryDir, "{new_ksud_lib}")'),
            ('System.loadLibrary("kernelsu")', f'System.loadLibrary("{new_core_stem}")'),
        ],
        "common/src/main/java/org/bakasu/bakasu/data/shell/KsuCli.kt": [
            ('getNativeLibraryPath("ksud")', f'getNativeLibraryPath("{new_ksud_stem}")'),
            ('getNativeLibraryPath("adbroot")', f'getNativeLibraryPath("{new_adb_stem}")'),
        ],
        "common/src/main/java/org/bakasu/bakasu/ui/navigation/LaunchIntent.kt": [
            ('private const val SCHEME_KSU = "ksu"', f'private const val SCHEME_KSU = "{deep_link_scheme}"'),
        ],
        "mobile/src/main/java/org/bakasu/bakasu/ui/util/Shortcut.kt": [
            ('const val SCHEME_KSU = "ksu"', f'const val SCHEME_KSU = "{deep_link_scheme}"'),
            ('"${MainActivity::class.java.name}Alias"', "org.bakasu.bakasu.ui.MainActivityAlias::class.java.name"),
        ],
        "mobile/src/main/java/org/bakasu/bakasu/ui/navigation/IntentDispatcher.kt": [
            ('.scheme("kernelsu")', f'.scheme("{internal_scheme}")'),
        ],
        "wear/src/main/java/org/bakasu/bakasu/ui/wear/WebUIActivity.kt": [
            ('.setData("kernelsu://webui/$moduleId".toUri())', f'.setData("{internal_scheme}://webui/$moduleId".toUri())'),
        ],
    }

    # Verify exact single-file edits exist before mutating anything.
    for rel_posix, pairs in exact_file_replacements.items():
        path = manager_dir / rel_posix
        if not path.is_file():
            raise FileNotFoundError(f"Expected file not found: {path}")
        with open(path, "r", encoding="utf-8", newline="") as handle:
            content = handle.read()
        for old, _ in pairs:
            count = content.count(old)
            if count != 1:
                raise RuntimeError(
                    f"Expected exactly one occurrence of {old!r} in {rel_posix}, found {count}"
                )

    target_files = collect_target_files(manager_dir)
    modified_files = 0
    total_replacements = 0
    stripped_filters = 0

    for file_path in target_files:
        rel_posix = file_path.relative_to(manager_dir).as_posix()
        with open(file_path, "r", encoding="utf-8", newline="") as handle:
            original = handle.read()
        updated = original
        file_hits = 0

        for old, new in exact_file_replacements.get(rel_posix, []):
            updated = updated.replace(old, new, 1)
            file_hits += 1

        if rel_posix in INTENT_STRIP_MANIFESTS:
            updated, removed = strip_fingerprint_intent_filters(updated)
            stripped_filters += removed
            file_hits += removed

        for old, new in ordered_replacements:
            count = updated.count(old)
            if count:
                updated = updated.replace(old, new)
                file_hits += count

        # Skip Android resource XML when renaming Kotlin/Java component classes.
        is_res_file = "/src/main/res/" in rel_posix
        if not is_res_file:
            updated, cls_hits = class_pattern.subn(lambda m: class_map[m.group(1)], updated)
            file_hits += cls_hits

        if updated != original:
            modified_files += 1
            total_replacements += file_hits
            if not dry_run:
                with open(file_path, "w", encoding="utf-8", newline="") as handle:
                    handle.write(updated)

    pkg_by_kind = {
        "src": new_src_slash,
        "aidl": f"{pkg1}/{pkg2}/{aidl3}",
    }
    moved_dirs = 0
    for base_rel, old_pkg, kind in SOURCE_ROOT_MOVES:
        base_dir = manager_dir / base_rel
        src_dir = base_dir / old_pkg.replace(".", "/")
        dst_dir = base_dir / pkg_by_kind[kind]
        if dst_dir.exists():
            raise FileExistsError(f"Destination directory already exists: {dst_dir}")
        moved_dirs += 1
        if not dry_run:
            dst_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src_dir), str(dst_dir))
            prune_empty_parents(src_dir.parent, base_dir)

    old_magica_dir = manager_dir / "common/src/main/java" / new_src_slash / "magica"
    new_magica_dir = manager_dir / "common/src/main/java" / new_src_slash / magica_pkg
    if new_magica_dir.exists():
        raise FileExistsError(f"Destination directory already exists: {new_magica_dir}")
    moved_dirs += 1
    if not dry_run:
        shutil.move(str(old_magica_dir), str(new_magica_dir))
        for template, old_cls in REQUIRED_JAVA_RENAMES:
            java_src = manager_dir / template.format(src=new_src_slash, magica=magica_pkg)
            java_dst = java_src.with_name(f"{class_map[old_cls]}.java")
            java_src.rename(java_dst)

    if not dry_run:
        leftovers: List[str] = []
        for file_path in collect_target_files(manager_dir):
            rel = file_path.relative_to(manager_dir).as_posix()
            if "/src/main/res/" in rel:
                continue
            with open(file_path, "r", encoding="utf-8", newline="") as handle:
                text = handle.read()
            for needle in LEFTOVER_NEEDLES:
                if needle == '"libksud.so"' and rel.endswith("DynamicManagerRepository.kt"):
                    continue
                if needle in text:
                    leftovers.append(f"{rel}: {needle}")
        if leftovers:
            preview = "\n".join(leftovers[:20])
            raise RuntimeError(
                f"Leftover package or fingerprint references found after spoofing ({len(leftovers)}):\n{preview}"
            )

    return {
        "application_id": new_app_id,
        "app_name": new_app_name,
        "source_package": new_src_pkg,
        "aidl_package": new_aidl_pkg,
        "ksud_lib": new_ksud_lib,
        "core_lib": new_core_lib,
        "adb_lib": new_adb_lib,
        "deep_link_scheme": deep_link_scheme,
        "stripped_filters": str(stripped_filters),
        "modified_files": str(modified_files),
        "replacements": str(total_replacements),
        "moved_dirs": str(moved_dirs),
    }


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Randomize BakaSU manager package, manifest, and native library identity."
    )
    parser.add_argument(
        "--application-id",
        help="Explicit applicationId override (default: randomly generated).",
    )
    parser.add_argument(
        "--app-name",
        help="Explicit launcher label override (default: randomly generated).",
    )
    parser.add_argument(
        "--ksud-lib-name",
        help="Explicit ksud library filename override, e.g. libabcdefgh.so (default: randomly generated).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        help="Optional PRNG seed for reproducible runs.",
    )
    parser.add_argument(
        "--manager-dir",
        type=Path,
        default=Path(__file__).resolve().parent,
        help="Path to the manager directory (default: directory containing this script).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes without modifying files or moving directories.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    try:
        summary = spoof_manager(
            manager_dir=args.manager_dir,
            app_id=args.application_id,
            app_name=args.app_name,
            ksud_lib_name=args.ksud_lib_name,
            seed=args.seed,
            dry_run=args.dry_run,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    mode = "DRY RUN" if args.dry_run else "DONE"
    print(f"[{mode}] applicationId : {summary['application_id']}")
    print(f"[{mode}] app_name      : {summary['app_name']}")
    print(f"[{mode}] source pkg    : {summary['source_package']}")
    print(f"[{mode}] aidl pkg      : {summary['aidl_package']}")
    print(f"[{mode}] ksud lib      : {summary['ksud_lib']}")
    print(f"[{mode}] core lib      : {summary['core_lib']}")
    print(f"[{mode}] adb lib       : {summary['adb_lib']}")
    print(f"[{mode}] scheme        : {summary['deep_link_scheme']}://")
    print(f"[{mode}] stripped {summary['stripped_filters']} intent-filter(s)")
    print(
        f"[{mode}] updated {summary['modified_files']} file(s) "
        f"({summary['replacements']} replacements), moved {summary['moved_dirs']} dir(s)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
