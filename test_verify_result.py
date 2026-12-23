import tempfile
import unittest
from pathlib import Path
from shutil import copytree
from primary_io import Invalid, canonical, parse, sha
from test_worker import binding, receipt, wire, execute, BUSINESS, EXTRA
from verify_result import verify


class ResultTest(unittest.TestCase):
    def test_replay_and_forged_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = binding(root, BUSINESS + EXTRA)
            job = wire.decode(raw)
            source = root / "bindings" / job["manifestId"]
            self.assertEqual("SUBMIT", execute(raw, root, 5, receipt,
                             lambda *_: '{"include":[1],"skip":[],"hold":[]}'))
            original = next(root.rglob("reviewed.jsonl")).parent
            body = (original / "artifact.json").read_bytes()
            vault = copytree(original, root / sha(body))
            verify(source, vault, job["inputHash"])
            for name in ["reviewed-index.json", "reviewed.jsonl", "model.jsonl", "parts.json", "validation.json"]:
                with self.subTest(name=name):
                    desc = parse(body)
                    desc["files"][name] = sha(b"{}")
                    modified = canonical(desc)
                    forged = copytree(original, root / sha(modified))
                    (forged / "artifact.json").write_bytes(modified)
                    (forged / name).write_bytes(b"{}")
                    with self.assertRaises((ValueError, KeyError)):
                        verify(source, forged, job["inputHash"])
            (source / "source.zip").write_bytes(b"?")
            with self.assertRaises(Invalid):
                verify(source, vault, job["inputHash"])
