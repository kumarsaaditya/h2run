#!/usr/bin/env python3
"""Train a small classifier and score it against a fixed synthetic test set."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from platform import python_implementation, python_version
from random import Random
from statistics import mean


# Features use quarter-unit ticks. The shifted split moves class 0 toward class 1.
TRAINING_CENTERS = {"balanced-v1": (-16, 12), "shifted-v1": (2, 12)}
TEST_SET = [(4 * feature, int(feature >= 0)) for feature in range(-4, 4)]


def classify(split: str, seed: int) -> dict:
    random = Random(seed)
    centers = [
        mean(center + random.randint(-1, 1) for _ in range(24))
        for center in TRAINING_CENTERS[split]
    ]
    correct = sum(
        int(abs(feature - centers[1]) <= abs(feature - centers[0])) == label
        for feature, label in TEST_SET
    )
    test_set_bytes = json.dumps(TEST_SET, separators=(",", ":")).encode("utf-8")
    return {
        "schema_version": 1,
        "test_set_sha256": sha256(test_set_bytes).hexdigest(),
        "metrics": {
            "correct": correct,
            "examples": len(TEST_SET),
            "accuracy": correct / len(TEST_SET),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parameters", type=Path, help="h2run parameter JSON")
    parser.add_argument("--output", type=Path, required=True, help="Destination for the result JSON")
    parser.add_argument("--runtime-output", type=Path, help="Destination for observed software versions")
    args = parser.parse_args()

    try:
        parameters = json.loads(args.parameters.read_text(encoding="utf-8")) if args.parameters else {}
        if not isinstance(parameters, dict):
            raise ValueError("Parameter JSON must contain an object.")
        split = parameters.get("TRAIN_SPLIT", "balanced-v1")
        if not isinstance(split, str) or split not in TRAINING_CENTERS:
            raise ValueError("TRAIN_SPLIT must be balanced-v1 or shifted-v1.")
        seed_text = parameters.get("SEED", "7")
        if not isinstance(seed_text, str):
            raise ValueError("SEED must be an integer written as a string.")
        seed = int(seed_text)
    except (OSError, ValueError, TypeError) as error:
        parser.error(str(error))

    result = json.dumps(classify(split, seed), indent=2)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(result + "\n", encoding="utf-8")
    if args.runtime_output is not None:
        versions = {"runtime": {"python": python_version(), "python_implementation": python_implementation()}}
        args.runtime_output.parent.mkdir(parents=True, exist_ok=True)
        args.runtime_output.write_text(json.dumps(versions, indent=2) + "\n", encoding="utf-8")
    print(result)


if __name__ == "__main__":
    main()
