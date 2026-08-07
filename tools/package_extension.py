#!/usr/bin/env python3
"""Create a deterministic, auditable ZIP from a built Jobify extension."""

from __future__ import annotations

import argparse
import json
import stat
import zipfile
from pathlib import Path


EXPECTED_FILES = {
    "manifest.json",
    "background/service_worker.js",
    "content/form_bridge.js",
    "sidepanel/sidepanel.css",
    "sidepanel/sidepanel.html",
    "sidepanel/sidepanel.js",
}
FIXED_TIME = (1980, 1, 1, 0, 0, 0)


def build_archive(source: Path, output: Path) -> Path:
    source = source.resolve(strict=True)
    manifest_path = source / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    version = manifest.get("version")
    if version != "0.5.5":
        raise ValueError("Expected reviewed extension version 0.5.5")

    paths = sorted(path for path in source.rglob("*") if path.is_file())
    relative = {path.relative_to(source).as_posix() for path in paths}
    if relative != EXPECTED_FILES:
        missing = sorted(EXPECTED_FILES - relative)
        extra = sorted(relative - EXPECTED_FILES)
        raise ValueError(f"Unexpected build contents; missing={missing}, extra={extra}")
    for path in paths:
        if path.is_symlink():
            raise ValueError(f"Symlinks are not allowed: {path}")

    output.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    if temporary.exists():
        temporary.unlink()
    try:
        with zipfile.ZipFile(
            temporary,
            mode="w",
            compression=zipfile.ZIP_STORED,
            strict_timestamps=True,
        ) as archive:
            for path in paths:
                name = path.relative_to(source).as_posix()
                info = zipfile.ZipInfo(name, FIXED_TIME)
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | 0o644) << 16
                info.compress_type = zipfile.ZIP_STORED
                archive.writestr(info, path.read_bytes())
        temporary.replace(output)
    finally:
        if temporary.exists():
            temporary.unlink()
    return output


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("extension/dist"))
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("extension/artifacts/jobify-reviewed-autofill-0.5.5.zip"),
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    print(build_archive(args.source, args.output))
