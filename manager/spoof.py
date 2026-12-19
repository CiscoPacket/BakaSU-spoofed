#!/usr/bin/env python3
"""Randomize the manager's applicationId, package/namespace, AIDL, and JNI symbols."""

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
SPOOFED_FLAG_LINE = (
    'val isSpoofedBuild = project.findProperty("IS_SPOOFED_BUILD")?.toString()?.toBoolean() ?: false'
)
SPOOFED_FLAG_REPLACEMENT = (
    'val isSpoofedBuild = project.findProperty("IS_SPOOFED_BUILD")?.toString()?.toBoolean() ?: true'
)

APP_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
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
    "long",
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
LEFTOVER_NEEDLES = (
    OLD_APP_ID,
    "org.bakasu",
    "org/bakasu",
    "org_bakasu",
)


def random_segment(rng: random.Random, used: set, length: int = 6) -> str:
    while True:
        word = "".join(rng.choice(string.ascii_lowercase) for _ in range(length))
        if word not in RESERVED_SEGMENTS and word not in used:
            used.add(word)
            return word


def validate_app_id(app_id: str) -> str:
    if not APP_ID_PATTERN.match(app_id):
        raise ValueError(f"Invalid applicationId: {app_id!r}")
    if app_id == OLD_APP_ID:
        raise ValueError(f"Spoofed applicationId must differ from {OLD_APP_ID}")
    for segment in app_id.split("."):
        if segment in RESERVED_SEGMENTS:
            raise ValueError(f"Invalid applicationId segment {segment!r} in {app_id!r}")
    return app_id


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
    if gradle_text.count(DEFAULT_APP_ID_LINE) != 1:
        raise RuntimeError(
            f"Expected exactly one occurrence of {DEFAULT_APP_ID_LINE!r} in {root_gradle} "
            "(is the tree already spoofed?)"
        )
    if gradle_text.count(SPOOFED_FLAG_LINE) != 1:
        raise RuntimeError(
            f"Expected exactly one occurrence of {SPOOFED_FLAG_LINE!r} in {root_gradle}"
        )

    for base_rel, old_pkg, _ in SOURCE_ROOT_MOVES:
        src_dir = manager_dir / base_rel / old_pkg.replace(".", "/")
        if not src_dir.is_dir():
            raise FileNotFoundError(
                f"Expected source directory not found: {src_dir} (is the tree already spoofed?)"
            )


def build_replacements(
    pkg1: str,
    pkg2: str,
    pkg3: str,
    aidl3: str,
) -> List[Tuple[str, str]]:
    return [
        (OLD_AIDL_PKG, f"{pkg1}.{pkg2}.{aidl3}"),
        (OLD_AIDL_PKG.replace(".", "/"), f"{pkg1}/{pkg2}/{aidl3}"),
        (OLD_AIDL_PKG.replace(".", "_"), f"{pkg1}_{pkg2}_{aidl3}"),
        (OLD_SRC_PKG, f"{pkg1}.{pkg2}.{pkg3}"),
        (OLD_SRC_PKG.replace(".", "/"), f"{pkg1}/{pkg2}/{pkg3}"),
        (OLD_SRC_PKG.replace(".", "_"), f"{pkg1}_{pkg2}_{pkg3}"),
    ]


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

    if app_id is not None:
        new_app_id = validate_app_id(app_id)
    else:
        app1 = random_segment(rng, used)
        app2 = random_segment(rng, used)
        app3 = random_segment(rng, used)
        new_app_id = f"{app1}.{app2}.{app3}"

    new_src_pkg = f"{pkg1}.{pkg2}.{pkg3}"
    new_aidl_pkg = f"{pkg1}.{pkg2}.{aidl3}"
    replacements = build_replacements(pkg1, pkg2, pkg3, aidl3)
    target_files = collect_target_files(manager_dir)

    root_gradle = manager_dir / "build.gradle.kts"
    new_app_id_line = f'extra["defaultManagerPackageName"] = "{new_app_id}"'
    modified_files = 0
    total_replacements = 0

    for file_path in target_files:
        with open(file_path, "r", encoding="utf-8", newline="") as handle:
            original = handle.read()
        updated = original
        file_hits = 0

        for old, new in replacements:
            count = updated.count(old)
            if count:
                updated = updated.replace(old, new)
                file_hits += count

        if file_path == root_gradle:
            updated = updated.replace(DEFAULT_APP_ID_LINE, new_app_id_line, 1)
            updated = updated.replace(SPOOFED_FLAG_LINE, SPOOFED_FLAG_REPLACEMENT, 1)
            file_hits += 2

        if updated != original:
            modified_files += 1
            total_replacements += file_hits
            if not dry_run:
                with open(file_path, "w", encoding="utf-8", newline="") as handle:
                    handle.write(updated)

    pkg_by_kind = {
        "src": new_src_pkg.replace(".", "/"),
        "aidl": new_aidl_pkg.replace(".", "/"),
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

    if not dry_run:
        leftovers: List[str] = []
        for file_path in collect_target_files(manager_dir):
            with open(file_path, "r", encoding="utf-8", newline="") as handle:
                text = handle.read()
            for needle in LEFTOVER_NEEDLES:
                if needle in text:
                    rel = file_path.relative_to(manager_dir).as_posix()
                    leftovers.append(f"{rel}: {needle}")
        if leftovers:
            preview = "\n".join(leftovers[:20])
            raise RuntimeError(
                f"Leftover package references found after spoofing ({len(leftovers)}):\n{preview}"
            )

    return {
        "application_id": new_app_id,
        "source_package": new_src_pkg,
        "aidl_package": new_aidl_pkg,
        "modified_files": str(modified_files),
        "replacements": str(total_replacements),
        "moved_dirs": str(moved_dirs),
    }


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Randomize BakaSU manager package identity for spoofed builds."
    )
    parser.add_argument(
        "--application-id",
        help="Explicit applicationId override (default: randomly generated).",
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
            seed=args.seed,
            dry_run=args.dry_run,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    mode = "DRY RUN" if args.dry_run else "DONE"
    print(f"[{mode}] applicationId : {summary['application_id']}")
    print(f"[{mode}] source pkg    : {summary['source_package']}")
    print(f"[{mode}] aidl pkg      : {summary['aidl_package']}")
    print(
        f"[{mode}] updated {summary['modified_files']} file(s) "
        f"({summary['replacements']} replacements), moved {summary['moved_dirs']} dir(s)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
