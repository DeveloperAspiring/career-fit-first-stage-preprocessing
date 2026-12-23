"""Operator-owned pinned corpus, no model. Read bundle bytes from stdin."""
import re
import sys
from pathlib import Path

from extract import extract, files
from filing import LIMIT
from primary_io import canonical, check, parse, read, sha
from review import checked_aliases


def evaluate(root, bundle):
    suite = read(root / "suite.json")
    cases = parse(suite)
    check(type(cases) is list and 0 < len(cases) <= 1024)
    config = parse(bundle)
    check(set(config) == {"rules"} and type(config["rules"]) is dict)
    rules = config["rules"]
    covered = set()
    builtin = False
    for case in cases:
        meta = case["metadata"]
        digest = meta["archive_hash"]
        check(re.fullmatch("[a-f0-9]{64}", digest))
        archive = read(root / (digest + ".zip"), LIMIT)
        original = extract(meta, archive)
        schema = original["report"]["schema"]
        if schema in rules:
            aliases = checked_aliases(rules[schema], set(original["report"]["tags"]))
            result = extract(meta, archive, aliases)
            covered.add(schema)
        else:
            result = original
            builtin = True
        check(not result["report"]["warnings"] and result["selected"], "REGRESSION_INCOMPLETE")
        actual = {name:sha(data) for name,data in files(result).items()}
        check(actual == case["expected"], "REGRESSION_DIFFERENCE")
    check(builtin and covered == set(rules), "COVERAGE")
    return canonical(dict(passed=True, cases=len(cases), suite_hash=sha(suite), bundle_hash=sha(bundle)))


if __name__ == "__main__":
    try:
        bundle = sys.stdin.buffer.read(4194305)
        check(len(sys.argv) == 2 and 0 < len(bundle) <= 4194304)
        sys.stdout.buffer.write(evaluate(Path(sys.argv[1]), bundle))
    except Exception:
        sys.exit(2)
