"""Standalone CLI tool for Milestone 1 to inspect any active window via UIA."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

# Allow running directly as `python scripts/cli_inspect.py`
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.doc_extractor import extract_document_from_context
from core.uia_reader import read_window_context


def main() -> int:
    """Inspect the active or specified window and print pruned JSON + privacy tier."""
    parser = argparse.ArgumentParser(
        description="Zero-Screenshot UIA Window & Document Inspector"
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.0,
        help="Seconds to wait before reading (useful for switching to target window).",
    )
    parser.add_argument(
        "--hwnd",
        type=int,
        default=None,
        help="Optional specific window handle (HWND) to inspect.",
    )
    parser.add_argument(
        "--private",
        action="store_true",
        help="Simulate manual Private Mode toggle.",
    )
    args = parser.parse_args()

    if args.delay > 0:
        time.sleep(args.delay)

    ctx = read_window_context(
        hwnd=args.hwnd,
        exclude_pids={os.getpid()},
        manual_private=args.private,
    )

    output = ctx.to_compact_dict()
    output["routing_reasons"] = ctx.routing.reasons if ctx.routing else []
    output["detected_pii_types"] = ctx.routing.detected_pii_types if ctx.routing else []

    if not ctx.blocked:
        doc = extract_document_from_context(ctx)
        output["document_source_type"] = doc.source_type
        output["document_chars"] = len(doc.text)
        output["document_pages"] = doc.page_count

    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
