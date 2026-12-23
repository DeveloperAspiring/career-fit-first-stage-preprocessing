"""Bounded local inputs and immutable per-run outputs. No DB or network."""
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path


class Invalid(ValueError):
    """Only fixed diagnostic codes may leave the process."""


def check(ok, reason="INVALID_INPUT"):
    if not ok:
        raise Invalid(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def lines(rows):
    return b"".join(canonical(row) + b"\n" for row in rows)


def parse(data):
    def unique(pairs):
        result = dict(pairs)
        check(len(pairs) == len(result), "DUPLICATE_KEY")
        return result

    def invalid(_):
        raise Invalid("INVALID_NUMBER")

    return json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)


def read(path, maximum=1024 * 1024):
    with Path(path).open("rb") as stream:
        value = stream.read(maximum + 1)
    check(0 < len(value) <= maximum, "INPUT_SIZE")
    return value


def publish(target, files, guard=lambda: None):
    """Same-parent rename. An existing generation must match in full."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".pending-", dir=target.parent))
    try:
        for name, content in files.items():
            check(Path(name).name == name and name not in (".", ".."))
            with (staging / name).open("xb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
        guard()
        if not target.exists():
            try:
                staging.rename(target)
                return
            except OSError:
                if not target.exists():
                    raise
        check(not target.is_symlink() and target.is_dir()
              and set(files) == {item.name for item in target.iterdir()}, "OUTPUT_CONFLICT")
        for name, content in files.items():
            path = target / name
            check(not path.is_symlink() and path.is_file() and path.stat().st_size == len(content)
                  and path.read_bytes() == content, "OUTPUT_CONFLICT")
    finally:
        if staging.exists():
            shutil.rmtree(staging)
