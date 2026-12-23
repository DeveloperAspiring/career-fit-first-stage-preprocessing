"""Master-side CP3 replay, with no model, DB or network access."""
import sys
from pathlib import Path

from filing import LIMIT
from primary_io import check, parse, read, sha
from review import Session, review
from worker import checked_file, fingerprint


def verify(binding, folder, input_hash):
    manifest = read(binding / "manifest.json")
    check(fingerprint(binding.name, manifest) == input_hash)
    m = parse(manifest)
    rules = parse(checked_file(binding / "rules.json", m["bundle"], 4*1024*1024))
    refs = {name: parse(checked_file(binding / (name+".json"), m[name], 16*1024*1024))
            if m[name] is not None else None for name in ("prior", "first")}
    archive = checked_file(binding / "source.zip", m["metadata"]["archive_hash"], LIMIT)
    descriptor = read(folder / "artifact.json", 65536)
    check(sha(descriptor) == folder.name)
    desc = parse(descriptor)
    check(desc["input"] == input_hash and desc["point"] == "CP3" and desc["format"] == "primary-v1")
    with (folder / "model.jsonl").open("rb") as stream:
        def replay(request, remaining):
            saved = parse(stream.readline(512*1024))
            return saved["response"]

        session = Session(m["model"], m["weights"], input_hash, replay, None, lambda: None)
        expected = review(m["metadata"], archive, session, rules=rules["rules"], **refs)
        check(not stream.read(1))
    check(parse(expected["validation.json"])["complete"])
    check(desc["files"] == {k: sha(v) for k, v in expected.items()})
    for name, data in expected.items():
        with (folder / name).open("rb") as stream:
            check(stream.read(len(data)+1) == data)


if __name__ == "__main__":
    try:
        verify(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
    except (ValueError, TypeError, KeyError, RecursionError, AttributeError, IndexError):
        sys.exit(2)
    except OSError:
        sys.exit(3)
