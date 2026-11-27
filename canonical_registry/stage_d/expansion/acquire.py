"""Resume bounded retrieval by accession using the existing public authority transport."""

import argparse
from pathlib import Path
import re
from time import sleep

from canonical_registry.authoritative_lookup.sources import read
from canonical_registry.stage_c.evaluation.authority_access import CHEBI, capture, write


def acquire(accessions, directory, *, retry=False):
    if len(set(accessions)) != len(accessions) or len(accessions) > 80 or any(
        not re.fullmatch(r"CHEBI:[1-9][0-9]{0,8}", key) for key in accessions
    ):
        raise ValueError("Expected at most 80 distinct public ChEBI accessions")
    directory.mkdir(parents=True, exist_ok=True)
    for key in accessions:
        path = directory / (key.replace(":", "_") + ".json")
        url = CHEBI + f"compound/{key}/"
        previous = read(path) if path.exists() else None
        if previous and previous["url"] != url:
            raise ValueError(f"Capture key mismatch for {key}")
        if previous and (previous["status"] == "JSON_CAPTURED" or not retry):
            continue
        result = capture(url)
        result["earlier_attempts"] = (
            [*previous.get("earlier_attempts", []),
             {k: v for k, v in previous.items() if k not in {"data", "earlier_attempts"}}]
            if previous else []
        )
        write(path, result)
        print(key, result["status"], result.get("http_status"), flush=True)
        if result["status"] in {"DNS_FAILURE", "TLS_FAILURE", "RATE_LIMITED", "TRANSPORT_FAILURE"}:
            break
        sleep(.25)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("accessions", nargs="+")
    parser.add_argument("--retry", action="store_true")
    args = parser.parse_args()
    acquire(args.accessions, args.directory, retry=args.retry)
