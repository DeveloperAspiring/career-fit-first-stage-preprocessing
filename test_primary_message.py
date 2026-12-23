import json
import unittest
from uuid import uuid4

from primary_message import (
    Invalid, decode, encode, is_replay_of, require_receipt_for, require_report_for,
)

BASE = dict(version=1, stage="PRIMARY", type="ACCEPT",
            messageId="11223344-5566-4788-9090-112233445566",
            workerId=2, taskId=3, attemptId=4, leaseEpoch=5, inputHash="a" * 64)


def message(**fields):
    return decode(encode(BASE | fields))


class PrimaryContractTest(unittest.TestCase):
    def test_golden_digest_and_immutable_result(self):
        report = message()
        self.assertEqual(report["payloadHash"], "b368a9365841c59f7cd3df0cf13607f2a59561b6074f8924689537499eb99f80")
        with self.assertRaises(TypeError):
            report["workerId"] = 0

    def test_assignment_requires_correct_lease_and_input(self):
        job = message(type="ASSIGN", manifestId=str(uuid4()), acceptByUs=10, leaseUntilUs=20, resumeId=91)
        require_report_for(message(), job)
        for bad in [message(leaseEpoch=6), message(inputHash="b" * 64), job]:
            with self.assertRaisesRegex(Invalid, "^CONTEXT_MISMATCH$"):
                require_report_for(bad, job)

    def test_receipt_replay_and_conflict(self):
        report = message()
        receipt = message(type="RECEIPT", decision="ACCEPTED", reportHash=report["payloadHash"])
        require_receipt_for(receipt, report)
        self.assertTrue(is_replay_of(report, message()))
        self.assertFalse(is_replay_of(report, message(messageId=str(uuid4()))))
        changed = message(type="ERROR", errorCode="INPUT_INVALID")
        with self.assertRaisesRegex(Invalid, "^MESSAGE_CONFLICT$"):
            is_replay_of(changed, report)
        with self.assertRaisesRegex(Invalid, "^CONTEXT_MISMATCH$"):
            require_receipt_for(receipt, changed)

    def test_forbidden_shapes_never_echo_payload(self):
        for fields in [dict(raw="secret"), dict(type="ERROR", errorCode="secret"),
                       dict(type="CHECKPOINT", ordinal=2**32, artifactId=str(uuid4()), artifactHash="b" * 64),
                       dict(stage="UNKNOWN"), dict(workerId=2**63), dict(leaseEpoch=True),
                       dict(taskId=0), dict(type="ASSIGN", acceptByUs=8, leaseUntilUs=7, manifestId=str(uuid4()))]:
            with self.assertRaisesRegex(Invalid, "^INVALID_MESSAGE$"):
                message(**fields)

    def test_byte_and_number_boundaries(self):
        wire = encode(BASE)
        self.assertEqual(decode(wire.ljust(4096)), message())
        for raw in [wire.ljust(4097), wire + wire, b"\xef\xbb\xbf" + wire, b"\xff", b"",
                    b'{"taskId":9,' + wire[1:], b'{"x":NaN}', b'[' * 1500 + b']' * 1500,
                    wire.replace(b'"workerId":2', b'"workerId":2e0')]:
            with self.assertRaisesRegex(Invalid, "^INVALID_MESSAGE$"):
                decode(raw)
        self.assertEqual(message(workerId=2**63 - 1)["workerId"], 2**63 - 1)

    def test_modified_body(self):
        fields = json.loads(encode(BASE))
        fields["taskId"] += 1
        with self.assertRaisesRegex(Invalid, "^PAYLOAD_MISMATCH$"):
            decode(json.dumps(fields).encode())


if __name__ == "__main__":
    unittest.main()
