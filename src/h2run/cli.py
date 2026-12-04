"""Command-line interface for h2run."""

import argparse
from pathlib import Path
import sys

from . import __version__
from .snapshot import SnapshotError, create_snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="h2run", description="Create reproducible research run receipts."
    )
    parser.add_argument("--version", action="version", version=f"h2run {__version__}")
    commands = parser.add_subparsers(title="commands", dest="command")
    snapshot = commands.add_parser(
        "snapshot", help="Archive committed source and write a local receipt."
    )
    snapshot.add_argument("job_script", type=Path, help="Committed Slurm job script")
    snapshot.add_argument(
        "--out", type=Path, required=True, help="New directory for the archive and receipt"
    )

    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0

    try:
        receipt = create_snapshot(args.job_script, args.out)
    except (SnapshotError, OSError) as error:
        print(f"h2run: {error}", file=sys.stderr)
        return 1

    print(receipt)
    return 0
