"""One authenticated supervisor pipe, one PRIMARY assignment, no direct DB access."""
import hashlib
import os
import re
import sys
import time
from pathlib import Path
from uuid import UUID, uuid5

import primary_message as wire
from checkpoint import restore
from extract import extract, files
from filing import LIMIT
from primary_io import canonical, check, parse, publish, read, sha
from qwen_client import LocalQwen, Unavailable
from review import Session, review


class Stopped(RuntimeError):
    pass


def fingerprint(identity, manifest):
    m = parse(manifest)
    meta = m["metadata"]
    check(m["parser"] == "toc-utf8-v1" and m["format"] == "primary-v1", "UNSUPPORTED_PARSER")
    check(all(type(m[k]) is int and 0 < m[k] < 2**63 for k in ("version", "rights", "release")))
    check(re.fullmatch("[A-Za-z0-9._-]{1,64}", m["policy"]))
    check(re.fullmatch("[a-f0-9]{64}", m["bundle"]))
    fields = ["PRIMARY", "1", meta["corp_code"], str(m["version"]), str(m["release"]),
              m["policy"], identity, sha(manifest), str(m["rights"]), meta["content_hash"], m["bundle"]]
    return sha(":".join(fields).encode())


def frame(job, kind, **extra):
    context = {k: job[k] for k in ("version","stage","workerId","taskId","attemptId","leaseEpoch","inputHash")}
    context.update(type=kind, **extra)
    context["messageId"] = str(uuid5(UUID(job["messageId"]), sha(canonical(context))))
    return wire.encode(context)


def checked_file(path, digest, maximum):
    data = read(path, maximum)
    check(sha(data) == digest, "FILE_CHANGED")
    return data


def execute(raw, root, worker_id, exchange, ask=None, clock=lambda: time.time_ns() // 1000,
            authorized=lambda: True, checkpoints=False):
    job = wire.decode(raw)
    check(job["type"] == "ASSIGN" and job["workerId"] == worker_id and ("resumeId" not in job or checkpoints))
    identity = job["manifestId"]
    binding = root / "bindings" / identity
    run = root / "attempts" / str(worker_id) / str(job["attemptId"])
    limit = job["leaseUntilUs"]
    last = clock()

    def remaining():
        nonlocal last
        current = clock()
        if current < last or current >= limit or not authorized():
            raise Stopped()
        last = current
        return (limit - current) / 1_000_000

    def artifact_files(point, artifact, output):
        body = canonical({"assignment": job["payloadHash"], "artifactId": artifact, "input":job["inputHash"],
                          "task":job["taskId"], "attempt":job["attemptId"], "epoch":job["leaseEpoch"],
                          "point":point, "format":"structure-v1" if point == "CP2" else "primary-v1",
                          "files":{name:sha(data) for name,data in output.items()}})
        publish(run / "artifacts" / artifact, {**output, "artifact.json":body}, remaining)
        return sha(body)

    def send(data):
        remaining()
        report = wire.decode(data)
        wire.require_report_for(report, job)
        response = wire.decode(exchange(data))
        wire.require_receipt_for(response, report)
        if response["decision"] != "ACCEPTED":
            raise Stopped()
        remaining()

    remaining()
    publish(run / "assignment", {"job": raw}, remaining)
    # A terminal report in the outbox can be replayed even after acceptBy.
    if (run / "outbox").exists():
        terminal = read(run / "outbox" / "report", 4096)
        message = wire.decode(terminal)
        check(message["type"] in ("ERROR", "SUBMIT"))
        if message["type"] == "SUBMIT":
            path = run / "artifacts" / message["artifactId"]
            saved = parse(checked_file(path / "artifact.json", message["artifactHash"], 65536))
            check(saved["assignment"] == job["payloadHash"] and saved["artifactId"] == message["artifactId"])
            for name, digest in saved["files"].items():
                check(name == Path(name).name)
                checked = path / name
                with checked.open("rb") as stream:
                    check(hashlib.file_digest(stream, "sha256").hexdigest() == digest, "FILE_CHANGED")
        send(terminal)
        return wire.decode(terminal)["type"]
    if clock() >= job["acceptByUs"] and not (run / "accept-request").exists():
        raise Stopped()
    acceptance = frame(job, "ACCEPT")
    publish(run / "accept-request", {"report": acceptance}, remaining)
    send(acceptance)
    publish(run / "accepted", {"input": job["inputHash"].encode()}, remaining)
    send(frame(job, "PROGRESS", progressSeq=1, substep="PARSE"))
    try:
        manifest = read(binding / "manifest.json")
        check(fingerprint(identity, manifest) == job["inputHash"], "MANIFEST_CHANGED")
        m = parse(manifest)
        bundle = parse(checked_file(binding / "rules.json", m["bundle"], 4*1024*1024))
        check(type(bundle) is dict and set(bundle) == {"rules"} and type(bundle["rules"]) is dict)
        archive = checked_file(binding / "source.zip", m["metadata"]["archive_hash"], LIMIT)
        refs = {name: parse(checked_file(binding / (name+".json"), m[name], 16*1024*1024))
                if m[name] is not None else None for name in ("prior","first")}
        if ask is None:
            def ask(request, time_left):
                if os.environ.get("PRIMARY_ENABLE_MODEL") != "1" or os.environ.get("STRATA_MODEL") != m["model"] \
                        or os.environ.get("PRIMARY_WEIGHTS_HASH") != m["weights"]:
                    raise Unavailable()
                return LocalQwen(m["model"], int(os.environ.get("STRATA_PORT", "18432")),
                                 os.environ.get("STRATA_API_KEY"))(request, time_left)
        cache = None if os.environ.get("PRIMARY_DISABLE_CACHE") == "1" else run / "cache"
        session = Session(m["model"], m["weights"], job["inputHash"], ask, cache, remaining)
        prepared = None
        if "resumeId" in job:
            prepared = restore(root / "resumes" / str(worker_id) / str(job["attemptId"]),job)
            check(prepared["report"]["content_hash"] == m["metadata"]["content_hash"])
        elif checkpoints:
            prepared = extract(m["metadata"], archive)
            if not prepared["report"]["warnings"] and prepared["report"]["schema"] not in bundle["rules"]:
                intermediate = str(uuid5(UUID(job["messageId"]), "structure-v1"))
                digest = artifact_files("CP2", intermediate, files(prepared))
                checkpoint = frame(job,"CHECKPOINT",ordinal=1,artifactId=intermediate,artifactHash=digest)
                publish(run / "checkpoint", {"report":checkpoint}, remaining)
                try:
                    send(checkpoint)
                except (OSError, wire.Invalid) as exc:
                    raise Stopped() from exc
        output = review(m["metadata"], archive, session, rules=bundle["rules"], prepared=prepared, **refs)
        valid = parse(output["validation.json"])["complete"]
        artifact = str(uuid5(UUID(job["messageId"]), job["inputHash"]))
        digest = artifact_files("CP3", artifact, output)
        if valid:
            terminal = frame(job, "SUBMIT", artifactId=artifact, artifactHash=digest)
        else:
            terminal = frame(job, "ERROR", errorCode="INPUT_INVALID")
    except Unavailable:
        terminal = frame(job, "ERROR", errorCode="MODEL_UNAVAILABLE")
    except OSError:
        terminal = frame(job, "ERROR", errorCode="ARTIFACT_UNAVAILABLE")
    except (ValueError, KeyError, TypeError, RecursionError, AttributeError):
        terminal = frame(job, "ERROR", errorCode="INPUT_INVALID")
    if wire.decode(terminal)["type"] == "SUBMIT":
        send(frame(job, "PROGRESS", progressSeq=2, substep="EXPORT"))
    publish(run / "outbox", {"report": terminal}, remaining)
    send(terminal)
    return wire.decode(terminal)["type"]


def main(args):
    def receive():
        line = sys.stdin.buffer.readline(4098)
        check(line.endswith(b"\n"))
        return line.rstrip(b"\r\n")

    def exchange(data):
        sys.stdout.buffer.write(data + b"\n")
        sys.stdout.buffer.flush()
        return receive()

    if len(args) != 2 and not (len(args) == 3 and args[2] == "--checkpoints"):
        return 2
    try:
        outcome = execute(receive(), Path(args[0]), int(args[1]), exchange, checkpoints=len(args)==3)
        return 0 if outcome == "SUBMIT" else 3
    except Stopped:
        return 4
    except Exception:
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
