"""Run one deterministic shard of the complete backend test suite."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=int, required=True)
    parser.add_argument("--count", type=int, default=4)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    files = sorted((root / "backend" / "tests").rglob("test_*.py"))
    if not files or not 1 <= args.count <= len(files) or not 0 <= args.index < args.count:
        parser.error("Shard index must be within a nonempty test partition")
    # Every file belongs to exactly one process. Keep test collection and all
    # parametrized cases inside each file under pytest's normal control.
    selected = files[args.index::args.count]
    print(f"Backend shard {args.index + 1}/{args.count}: {len(selected)}/{len(files)} files", flush=True)
    return subprocess.call(
        [sys.executable, "-m", "pytest", *(str(p.relative_to(root)) for p in selected),
         "-q", "--tb=short", "-p", "no:cacheprovider"],
        cwd=root,
    )


if __name__ == "__main__":
    raise SystemExit(main())
