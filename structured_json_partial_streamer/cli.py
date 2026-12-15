"""CLI entrypoint for structured-json-partial-streamer."""
import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from .core import PartialJsonError, StreamingJsonParser, repair_partial_json


DEMO_CHUNKS = [
    '```json\n{"task": "deploy',
    '", "steps": ["build',
    '", "test"], "retries": 2, "ready": tr',
    'ue}',
]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="structured-json-partial-streamer",
        description="Incrementally parse and repair partial streaming LLM JSON payloads.",
    )
    parser.add_argument("--partial-file", default=None, help="Path to partial JSON text file")
    parser.add_argument("--raw", default=None, help="Inline partial JSON string")
    parser.add_argument("--key-policy", choices=("omit", "null"), default="omit", help="Policy for incomplete keys")
    parser.add_argument("--demo", action="store_true", help="Stream and repair built-in token chunks")
    args = parser.parse_args(argv)

    try:
        if args.demo or (args.partial_file is None and args.raw is None):
            sp = StreamingJsonParser(incomplete_key_policy=args.key_policy)
            snapshots = []
            for idx, chunk in enumerate(DEMO_CHUNKS):
                snap = sp.feed(chunk)
                snapshots.append(
                    {
                        "chunk_index": idx,
                        "snapshot": snap.to_dict() if snap else None,
                    }
                )
            print(json.dumps({"status": "ok", "snapshots": snapshots}, indent=2))
            return 0

        text = args.raw if args.raw is not None else Path(args.partial_file).read_text(encoding="utf-8")
        snap = repair_partial_json(text, incomplete_key_policy=args.key_policy)
        print(json.dumps({"status": "ok", "snapshot": snap.to_dict()}, indent=2))
        return 0
    except (PartialJsonError, OSError, ValueError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
