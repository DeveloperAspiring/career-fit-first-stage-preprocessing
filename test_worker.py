import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import primary_message as wire
from primary_io import canonical, sha, Invalid
from test_extract import fixture, BUSINESS
from test_review import EXTRA
from worker import fingerprint, execute, Stopped


def receipt(frame, decision="ACCEPTED"):
    msg = wire.decode(frame)
    data = {k:msg[k] for k in ("stage","version","workerId","taskId","attemptId","leaseEpoch","inputHash","messageId")}
    return wire.encode(dict(data,type="RECEIPT",decision=decision,reportHash=msg["payloadHash"]))


def binding(root, body=BUSINESS):
    identity = str(uuid4())
    folder = root / "bindings" / identity
    folder.mkdir(parents=True)
    meta, data, _ = fixture(body)
    rules = canonical({"rules":{}})
    manifest = canonical(dict(metadata=meta, parser="toc-utf8-v1", format="primary-v1", version=2, rights=1, release=1, policy="v1", first=None, prior=None,
                              bundle=sha(rules), weights="0"*64, model="Qwen4"))
    (folder / "manifest.json").write_bytes(manifest)
    (folder / "source.zip").write_bytes(data)
    (folder / "rules.json").write_bytes(rules)
    now = time.time_ns()//1000
    return wire.encode(dict(type="ASSIGN", version=1, stage="PRIMARY", workerId=5, attemptId=6, taskId=7,
                            leaseEpoch=1, messageId=str(uuid4()), manifestId=identity,
                            inputHash=fingerprint(identity, manifest), acceptByUs=now+15000000,
                            leaseUntilUs=now+30000000))


class WorkerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_separate_process_no_model(self):
        assignment = binding(self.root)
        env = {k:v for k,v in os.environ.items() if not k.startswith(("STRATA_", "PRIMARY_"))}
        with subprocess.Popen([sys.executable,"-B",str(Path(__file__).with_name("worker.py")),str(self.root),"5"],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env) as child:
            child.stdin.write(assignment+b"\n")
            child.stdin.flush()
            for kind in ("ACCEPT","PROGRESS","PROGRESS","SUBMIT"):
                raw = child.stdout.readline().strip()
                msg = wire.decode(raw)
                wire.require_report_for(msg,wire.decode(assignment))
                self.assertEqual(kind,msg["type"])
                child.stdin.write(receipt(raw)+b"\n")
                child.stdin.flush()
            self.assertEqual(0,child.wait(10))
            self.assertEqual(b"",child.stderr.read())
        artifact = self.root / "attempts/5/6/artifacts" / msg["artifactId"]
        self.assertEqual(sha((artifact/"artifact.json").read_bytes()),msg["artifactHash"])

    def test_uncached_worker_does_not_consult_or_publish_response_cache(self):
        assignment = binding(self.root, BUSINESS+EXTRA)
        ask = Mock(return_value='{"include":[1],"skip":[],"hold":[]}')
        cache = self.root/"attempts/5/6/cache"
        cache.parent.mkdir(parents=True)
        # The path cannot be used as a directory. Any lookup/write via the normal cache fails.
        cache.write_bytes(b"unavailable")
        with unittest.mock.patch.dict(os.environ, {"PRIMARY_DISABLE_CACHE": "1"}):
            self.assertEqual("SUBMIT", execute(assignment, self.root, 5, receipt, ask))
        ask.assert_called_once()
        self.assertEqual(b"unavailable", cache.read_bytes())

    def test_retransmit_identical_report_and_refuse_damage(self):
        assignment = binding(self.root, BUSINESS+EXTRA)
        records = []
        ask = Mock(return_value='{"include":[1],"skip":[],"hold":[]}')
        def exchange(raw):
            records.append(raw)
            if len(records) == 4:
                raise ConnectionError()
            return receipt(raw)
        with self.assertRaises(ConnectionError):
            execute(assignment,self.root,5,exchange,ask)
        self.assertEqual("SUBMIT",execute(assignment,self.root,5,exchange,ask))
        ask.assert_called_once()
        self.assertEqual(records[3],records[4])
        with self.assertRaises(Stopped):
            execute(assignment,self.root,5,exchange,ask,clock=lambda: wire.decode(assignment)["leaseUntilUs"])
        next(self.root.rglob("reviewed.jsonl")).write_bytes(b"other")
        with self.assertRaisesRegex(Invalid,"FILE_CHANGED"):
            execute(assignment,self.root,5,exchange,ask)
        self.assertEqual(len(records),5)

    def test_expiry_cancellation_and_bad_owner(self):
        assignment = binding(self.root,BUSINESS+EXTRA)
        with self.assertRaises(Invalid):
            execute(assignment,self.root,9,receipt)
        with self.assertRaises(Stopped):
            execute(assignment,self.root,5,receipt,authorized=lambda:False)
        clock = [1]
        def slow(*args):
            clock[0] = wire.decode(assignment)["leaseUntilUs"]
            return '{"include":[1],"skip":[],"hold":[]}'
        with self.assertRaises(Stopped):
            execute(assignment,self.root,5,receipt,slow,clock=lambda:clock[0])
        self.assertFalse(list(self.root.rglob("artifact.json")))
        self.assertFalse(list(self.root.rglob("outbox")))

    def test_rejected_accept_stops_before_reading_inputs(self):
        job = binding(self.root)
        with self.assertRaises(Stopped):
            execute(job,self.root,5,lambda x:receipt(x,"STALE"))
        self.assertFalse(list(self.root.rglob("artifacts")))

    def test_tampered_manifest_and_disabled_model(self):
        job = binding(self.root,BUSINESS+EXTRA)
        records = []
        def exchange(raw):
            records.append(wire.decode(raw))
            return receipt(raw)
        with unittest.mock.patch.dict(os.environ,{"PRIMARY_ENABLE_MODEL":"0"}):
            self.assertEqual("ERROR", execute(job,self.root,5,exchange))
        self.assertEqual("MODEL_UNAVAILABLE",records[-1]["errorCode"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job = binding(root)
            next(root.rglob("manifest.json")).write_bytes(b"{}")
            self.assertEqual("ERROR",execute(job,root,5,exchange))
            self.assertEqual("INPUT_INVALID",records[-1]["errorCode"])
