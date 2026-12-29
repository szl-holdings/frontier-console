"""Independent checkout-side verification. Never import or execute the deployed app."""
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

REPOS = ("szl-forge", "a11oy", "lyte-lattice")
MODELS = ("kimi-k3.1-pro:cloud", "nemotron-3.5-super:cloud")
FIELDS = ("repo", "claim", "commit", "start", "end")
HEX64 = re.compile(r"[0-9a-f]{64}")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def projection(raw):
    """Reconstruct only the fields that the page is allowed to display."""
    if not isinstance(raw, bytes) or len(raw) > 16384:
        raise ValueError("invalid review size")
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(doc, dict) or set(doc) != {
        "schema", "input_sha256", "reviewed_utc", "sources", "reviewers"
    }:
        raise ValueError("invalid report fields")
    if type(doc["schema"]) is not int or doc["schema"] != 1 or not HEX64.fullmatch(doc["input_sha256"]):
        raise ValueError("invalid report header")
    date = datetime.strptime(doc["reviewed_utc"], "%Y-%m-%dT%H:%M:%SZ")
    if date.isoformat() + "Z" != doc["reviewed_utc"]:
        raise ValueError("invalid snapshot time")
    sources, reviewers = doc["sources"], doc["reviewers"]
    if not isinstance(sources, list) or not isinstance(reviewers, list):
        raise ValueError("invalid arrays")
    for row, model in zip(reviewers, MODELS, strict=True):
        if (row["model"] != model or row["returned"] not in (model, model.removesuffix(":cloud"))
                or not HEX64.fullmatch(row["catalog_sha256"])):
            raise ValueError("unexpected reviewer")
        if not isinstance(row["votes"], dict) or set(row["votes"]) != set(REPOS):
            raise ValueError("vote coverage mismatch")
        if any(v not in ("SUPPORTED", "UNPROVEN") for v in row["votes"].values()):
            raise ValueError("invalid vote")
    claims = []
    for src, repo in zip(sources, REPOS, strict=True):
        path = "training/train_wave.py" if repo == "szl-forge" else "README.md"
        if (src["repo"] != repo or src["path"] != path or not HEX64.fullmatch(src["sha256"])
                or not re.fullmatch(r"[0-9a-f]{40}", src["commit"])):
            raise ValueError("source mismatch")
        if (not isinstance(src["claim"], str) or not src["claim"].strip()
                or any(type(src[k]) is not int for k in ("start", "end"))
                or not 1 <= src["start"] <= src["end"] < 2**53):
            raise ValueError("invalid claim or lines")
        claims.append({**{k: src[k] for k in FIELDS}, "kimi": reviewers[0]["votes"][repo],
                       "nemotron": reviewers[1]["votes"][repo]})
    return {"state": "SNAPSHOT", "reviewed_utc": doc["reviewed_utc"],
            "input_sha256": doc["input_sha256"], "claims": claims}


def review_matches(actual, raw):
    try:
        expected = projection(raw)
        # Dict equality alone would treat True and 1, or 372.0 and 372, as identical.
        return json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)
    except (ValueError, TypeError, KeyError, RecursionError):
        return False


def browser_pin(review):
    rows = [[row[k] for k in (*FIELDS, "kimi", "nemotron")] for row in review["claims"]]
    fields = [review["state"], review["reviewed_utc"], review["input_sha256"], rows]
    canonical = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--image", action="store_true", help="print the expected API object digest")
    options = parser.parse_args()
    snapshot = projection(options.file.read_bytes())
    print(hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
          if options.image else browser_pin(snapshot))
