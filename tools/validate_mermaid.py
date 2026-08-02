"""Extract and render every repository Mermaid block with pinned Mermaid CLI."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
BLOCK = re.compile(r"```mermaid\s*\n(.*?)\n```", re.DOTALL)


def extract_mermaid_blocks() -> list[tuple[Path, int, str]]:
    blocks = []
    paths = [PROJECT_ROOT / "README.md", *sorted((PROJECT_ROOT / "docs").glob("*.md"))]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for match in BLOCK.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            blocks.append((path, line, match.group(1)))
    return blocks


def _chrome_path() -> Path | None:
    configured = os.environ.get("MERMAID_CHROME_PATH")
    if configured and Path(configured).is_file():
        return Path(configured)
    cache = Path.home() / "Library" / "Caches" / "ms-playwright"
    linux_cache = Path.home() / ".cache" / "ms-playwright"
    for root in (cache, linux_cache):
        if not root.exists():
            continue
        candidates = [
            path for name in ("headless_shell", "chrome")
            for path in root.rglob(name) if path.is_file()
        ]
        if candidates:
            return sorted(candidates)[-1]
    return None


def validate_all() -> int:
    blocks = extract_mermaid_blocks()
    if not blocks:
        raise RuntimeError("No Mermaid blocks found")
    executable = PROJECT_ROOT / "node_modules" / ".bin" / "mmdc"
    if not executable.exists():
        raise RuntimeError("Pinned Mermaid CLI is missing; run npm ci")
    chrome = _chrome_path()
    if chrome is None:
        raise RuntimeError(
            "Chromium was not found; run playwright install chromium or set MERMAID_CHROME_PATH"
        )
    with tempfile.TemporaryDirectory(prefix="jobify-mermaid-") as directory:
        temp = Path(directory)
        config = temp / "puppeteer.json"
        config.write_text(json.dumps({
            "executablePath": str(chrome), "args": ["--no-sandbox"],
        }), encoding="utf-8")
        for index, (path, line, source) in enumerate(blocks, start=1):
            input_path = temp / f"diagram-{index}.mmd"
            output_path = temp / f"diagram-{index}.svg"
            input_path.write_text(source + "\n", encoding="utf-8")
            result = subprocess.run(
                [str(executable), "-i", str(input_path), "-o", str(output_path),
                 "-p", str(config), "--quiet"],
                cwd=PROJECT_ROOT, capture_output=True, text=True,
            )
            if result.returncode:
                diagnostic = (result.stderr or result.stdout).strip()
                raise RuntimeError(f"Invalid Mermaid at {path}:{line}: {diagnostic}")
    print(f"Validated {len(blocks)} Mermaid diagrams.")
    return len(blocks)


def main() -> int:
    validate_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
