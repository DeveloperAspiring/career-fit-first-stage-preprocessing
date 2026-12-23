"""DART/1. Outbound TLS, one DB lease at a time. Shared by the two standalone checkouts."""
import json
import multiprocessing as mp
import os
from threading import Thread
from pathlib import Path
import random
import re
import socket
import ssl
import struct
import tempfile
import time
from uuid import UUID

MAX_FILE = 256 * 1024 * 1024
MAX_TOTAL = 512 * 1024 * 1024


def require(ok):
    if not ok:
        raise ValueError("INVALID_LINK")


def read_exact(link, size):
    data = bytearray()
    while len(data) < size:
        chunk = link.recv(min(size - len(data), 65536))
        if not chunk:
            raise EOFError()
        data.extend(chunk)
    return bytes(data)


def read_length(link):
    return struct.unpack(">I", read_exact(link, 4))[0]


def read(link):
    size = read_length(link)
    require(0 < size <= 16384)
    header = json.loads(read_exact(link, size))
    require(isinstance(header, dict))
    return header


def send(link, **header):
    data = json.dumps(header, separators=(",", ":")).encode()
    require(len(data) <= 16384)
    link.sendall(struct.pack(">I", len(data)) + data)


def download(link, root, names):
    require(isinstance(names, list) and 1 <= len(names) <= 20)
    total = 0
    for name in names:
        require(isinstance(name, str) and len(name) <= 220)
        parts = name.split("/")
        require(parts[0] in ("bindings", "resumes", "inputs", "vault"))
        require(all(re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]*", part)
                    and not part.endswith(".") and not Path(part).is_reserved() for part in parts))
        path = root.joinpath(*parts)
        require(path.resolve().is_relative_to(root))
        size = read_length(link)
        total += size
        require(size <= MAX_FILE and total <= MAX_TOTAL)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            while size:
                chunk = read_exact(link, min(size, 65536))
                output.write(chunk)
                size -= len(chunk)


def uploads(root, job, msg):
    if msg["type"] not in ("SUBMIT", "CHECKPOINT"):
        return {}
    artifact = str(UUID(msg["artifactId"]))
    if job["stage"] == "SECONDARY":
        return {"result.json": root / "artifacts" / (artifact + ".json")}
    folder = root / "attempts" / str(job["workerId"]) / str(job["attemptId"]) / "artifacts" / artifact
    return {p.name: p for p in sorted(folder.iterdir())}


def exchange(link, pipe, root, job):
    while True:
        if not pipe.poll(5):
            link.settimeout(25)
            send(link, type="PING")
            require(read(link)["type"] == "OK")
            link.settimeout(300)
            continue
        frame = pipe.recv_bytes(4096)
        report = json.loads(frame)
        files = uploads(root, job, report)
        send(link, type="REPORT", wire=frame.decode(), files=list(files))
        total = 0
        for file in files.values():
            require(file.is_file() and file.resolve().is_relative_to(root) and not file.is_symlink())
            size = file.stat().st_size
            total += size
            require(size <= MAX_FILE and total <= MAX_TOTAL)
            link.sendall(struct.pack(">I", size))
            with file.open("rb") as src:
                while chunk := src.read(65536):
                    link.sendall(chunk)
        response = read(link)
        require(response["type"] == "RECEIPT")
        receipt = json.loads(response["wire"])
        pipe.send_bytes(response["wire"].encode())
        print(report["type"], receipt["decision"], flush=True)
        require(receipt["decision"] == "ACCEPTED")
        if report["type"] in ("SUBMIT", "ERROR"):
            return


def run_bound(handler, *arguments):
    # A lost launcher must not leave GPU inference running for the remainder of the lease.
    parent = mp.parent_process()
    if parent is not None:
        def watch():
            parent.join()
            os._exit(72)
        Thread(target=watch, daemon=True).start()
    handler(*arguments)


def process(link, handler, stage, worker, header, work, options):
    raw = header["wire"].encode()
    job = json.loads(raw)
    require(job["type"] == "ASSIGN" and job["workerId"] == worker and job["stage"] == stage
            and type(job["attemptId"]) is int and job["attemptId"] > 0 and len(raw) <= 4096)
    print("ASSIGN", stage, job["attemptId"], "resume" if "resumeId" in job else "new", flush=True)
    with tempfile.TemporaryDirectory(dir=work, prefix="lease-") as tmp:
        root = Path(tmp).resolve()
        download(link, root, header["files"])
        ctx = mp.get_context("spawn")
        parent, child = ctx.Pipe()
        proc = ctx.Process(target=run_bound, args=(handler, child, root, raw, worker, options))
        try:
            proc.start()
            child.close()
            exchange(link, parent, root, job)
            proc.join(30)
            require(proc.exitcode == 0)
        finally:
            parent.close()
            child.close()
            if proc.pid is not None:
                if proc.is_alive():
                    proc.kill()
                proc.join()
                proc.close()


def serve(stage, handler, config, work, options=None):
    work = work.resolve()
    work.mkdir(exist_ok=True, parents=True, mode=0o700)
    delay = 1
    while True:
        try:
            settings = json.loads(config.read_text(encoding="utf-8-sig"))
            require(settings["stage"] == stage)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_3
            context.load_verify_locations(cadata=settings["certificate"])
            host = settings["host"]
            with socket.create_connection((host, settings["port"]), timeout=12) as raw:
                with context.wrap_socket(raw, server_hostname=host) as link:
                    link.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    send(link, protocol="DART/1", stage=stage, key=settings["key"], token=settings["token"])
                    ready = read(link)
                    require(ready["type"] == "READY")
                    worker = ready["workerId"]
                    print("ONLINE", stage, worker, flush=True)
                    link.settimeout(300)
                    waiting = False
                    while True:
                        send(link, type="PULL")
                        header = read(link)
                        if header["type"] == "IDLE":
                            if not waiting:
                                print("WAITING", stage, flush=True)
                            waiting = True
                            delay = 1
                            time.sleep(3)
                        else:
                            require(header["type"] == "ASSIGN")
                            process(link, handler, stage, worker, header, work, options)
                            waiting = False
                            delay = 1
        except KeyboardInterrupt:
            print("STOPPED", stage, flush=True)
            return
        except (OSError, EOFError, KeyError, TypeError, ValueError, RuntimeError) as error:
            print("RECONNECT", stage, type(error).__name__, "in", delay, "s", flush=True)
            try:
                time.sleep(delay + random.random())
            except KeyboardInterrupt:
                return
            delay = min(delay * 2, 30)
