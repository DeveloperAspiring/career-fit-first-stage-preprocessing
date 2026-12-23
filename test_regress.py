import tempfile
import unittest
from pathlib import Path

from extract import files, extract
from primary_io import Invalid, canonical, parse, sha
from regress import evaluate
from test_extract import BUSINESS, fixture
from test_review import UNKNOWN, session
from review import review


class RegressionTest(unittest.TestCase):
    def test_all_schemas_and_pinned_outputs_required(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            suite = []
            aliases = {"HEADING":"TITLE","PARAGRAPH":"P"}
            for body in (BUSINESS, UNKNOWN):
                meta, blob, _ = fixture(body)
                (root/(sha(blob)+".zip")).write_bytes(blob)
                result = extract(meta,blob,aliases if body == UNKNOWN else None)
                suite.append(dict(metadata=meta,expected={k:sha(v) for k,v in files(result).items()}))
            schema = result["report"]["schema"]
            bundle = canonical({"rules":{schema:aliases}})
            path = root/"suite.json"
            path.write_bytes(canonical(suite))
            proof = parse(evaluate(root,bundle))
            self.assertEqual(proof,dict(cases=2,passed=True,bundle_hash=sha(bundle),suite_hash=sha(path.read_bytes())))
            path.write_bytes(canonical(suite[:1]))
            with self.assertRaisesRegex(Invalid,"COVERAGE"):
                evaluate(root,bundle)
            suite[1]["expected"]["index.json"] = "a"*64
            path.write_bytes(canonical(suite))
            with self.assertRaisesRegex(Invalid,"REGRESSION_DIFFERENCE"):
                evaluate(root,bundle)

def interop_suite(root):
    """Only for the Java process test. Manufacture an isolated, synthetic operator corpus."""
    suite = []
    for i, body in enumerate([BUSINESS, UNKNOWN]):
        meta, blob, _ = fixture(body)
        (root / (sha(blob)+".zip")).write_bytes(blob)
        result = review(meta, blob, session(lambda *_: '{"aliases":{"HEADING":"TITLE","PARAGRAPH":"P"}}'))
        if i:
            (root / "proposal.json").write_bytes(result["proposal.json"])
        expected = {k:sha(result[k]) for k in files(extract(meta,blob))}
        suite.append(dict(metadata=meta,expected=expected))
        (root / ("suite"+str(i))).write_bytes(canonical(suite))
