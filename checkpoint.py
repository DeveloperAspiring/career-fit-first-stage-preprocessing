"""STRUCTURE/1 is a complete 009 snapshot. Only master-approved copies are reusable."""
import sys
from pathlib import Path

from extract import extract, files
from filing import LIMIT
from primary_io import check, parse, read, sha

STRUCTURE = {"clean.jsonl", "expanded.jsonl", "index.json", "parts.json", "structure.json"}


def restore(folder, job):
    # The supervisor mounts this descriptor and directory read-only for this lease.
    descriptor = parse(read(folder / "resume.json"))
    check(descriptor == {"task":job["taskId"], "attempt":job["attemptId"], "epoch":job["leaseEpoch"],
                         "checkpoint":job["resumeId"], "hash":descriptor["hash"]}, "RESUME_BINDING")
    manifest = read(folder / "artifact.json", 65536)
    check(sha(manifest) == descriptor["hash"], "RESUME_HASH")
    saved = parse(manifest)
    check(saved["point"] == "CP2" and saved["input"] == job["inputHash"]
          and saved["task"] == job["taskId"] and saved["epoch"] < job["leaseEpoch"]
          and saved["attempt"] != job["attemptId"] and saved["format"] == "structure-v1"
          and set(saved["files"]) == STRUCTURE, "RESUME_CONTEXT")
    raw = {}
    for name, digest in saved["files"].items():
        raw[name] = read(folder / name, 256 * 1024 * 1024)
        check(sha(raw[name]) == digest, "RESUME_CORRUPT")
    report = parse(raw["structure.json"])
    check(not report["warnings"] and report["business_blocks"] > 0, "RESUME_PROFILE")
    return dict(rows=[parse(v) for v in raw["clean.jsonl"].splitlines()],
                selected=[parse(v) for v in raw["expanded.jsonl"].splitlines()],
                index=parse(raw["index.json"]),parts=parse(raw["parts.json"]),report=report)


def reproduce(binding, folder, input_hash):
    from worker import fingerprint, checked_file
    data = read(binding / "manifest.json")
    check(fingerprint(binding.name, data) == input_hash)
    meta = parse(data)["metadata"]
    bundle = parse(checked_file(binding / "rules.json",parse(data)["bundle"],4*1024*1024))
    result = extract(meta, read(binding / "source.zip", LIMIT))
    check(result["report"]["schema"] not in bundle["rules"] and not result["report"]["warnings"])
    for name, expected in files(result).items():
        check(read(folder / name,256*1024*1024) == expected)


if __name__ == "__main__":
    try:
        reproduce(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3])
    except Exception:
        sys.exit(2)
