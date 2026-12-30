"""Submit reviewed local Python projects to GPU Pool."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from . import DEFAULT_IMAGE, Client, Error


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry", help="Python path relative to the project root")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    revisions = parser.add_mutually_exclusive_group()
    revisions.add_argument(
        "--revision", default="HEAD", help="local Git commit, tag or branch"
    )
    revisions.add_argument(
        "--working-tree",
        action="store_true",
        help="read files directly, including uncommitted edits",
    )
    parser.add_argument(
        "--file",
        action="append",
        default=[],
        help="additional relative file to include",
    )
    parser.add_argument(
        "--arg", action="append", default=[], help="argument for the remote script"
    )
    parser.add_argument(
        "--require",
        action="append",
        default=[],
        help="pinned dependency such as numpy==2.2.4",
    )
    parser.add_argument("--experiment", default="default")
    parser.add_argument("--image", default=DEFAULT_IMAGE)
    parser.add_argument("--machine")
    parser.add_argument("--gpu-memory", type=int, default=0)
    parser.add_argument("--memory", type=float, default=2)
    args = parser.parse_args()
    try:
        job = Client().project(
            args.root,
            args.entry,
            files=args.file,
            revision=None if args.working_tree else args.revision,
            argv=args.arg,
            requirements=args.require,
            experiment=args.experiment,
            image=args.image,
            machine=args.machine,
            gpu_gib=args.gpu_memory,
            memory_gib=args.memory,
        )
    except (ValueError, Error, OSError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1
    print(job.id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
