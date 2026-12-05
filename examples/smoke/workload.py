    #!/usr/bin/env python3
"""Write a deterministic result to verify a scheduled Python job."""

import argparse
import hashlib
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    total = sum((i * i + 3 * i) % 97 for i in range(1, 1_000_001))
    result = {
        "status": "ok",
        "total": total,
        "sha256": hashlib.sha256(str(total).encode("ascii")).hexdigest(),
    }
    output = json.dumps(result, indent=2)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(output + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
