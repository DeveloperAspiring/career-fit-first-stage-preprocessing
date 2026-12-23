import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from extract import extract, files, main
from primary_io import Invalid, canonical, publish, sha
from filing import tree


def fixture(body, extra=(), prefix="", name="20260814999999.xml"):
    xml = (prefix + '<DOCUMENT><COMPANY-NAME AREGCIK="00000123">샘플</COMPANY-NAME>'
           '<DOCUMENT-NAME ACODE="11012">반기보고서</DOCUMENT-NAME><BODY>'
           '<TU AUNIT="PERIODFROM" AUNITVALUE="20260101"/><TU AUNIT="PERIODTO" AUNITVALUE="20260630"/>'
           + body + '</BODY></DOCUMENT>').encode()
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, xml)
        for path in extra:
            z.writestr(path, "other")
    blob = output.getvalue()
    meta = dict(corp_code="00000123", corp_name="샘플", stock_code="000001", rcept_no="20260814999999",
                rcept_dt="20260814", kind="A002", period="2026.06", report_nm="반기보고서 (2026.06)",
                content_hash=sha(xml), archive_hash=sha(blob))
    return meta, blob, xml


BUSINESS = "<SECTION-1><TITLE>Ⅱ. 사업의 내용</TITLE><P>샘플 사업</P></SECTION-1>"


class ExtractionTest(unittest.TestCase):
    def test_listed_alphanumeric_stock_code(self):
        meta, data, _ = fixture(BUSINESS)
        meta["stock_code"] = "0017J0"
        self.assertEqual(len(extract(meta, data)["selected"]), 1)
        for code in ("", "01234", "0017j0", "0/0001", "1234567"):
            meta["stock_code"] = code
            with self.assertRaises(Invalid):
                extract(meta, data)

    def test_dart_text_repair_preserves_original_bytes(self):
        piece = '<P ENG="R&D">A & B &amp; C <당분기><한글>값</한글><![CDATA[&]]></P>'
        meta, data, raw = fixture('<TITLE>Ⅱ. 사업의 내용</TITLE><!-- & -->\r\n'+piece*2, prefix="\ufeff")
        out = extract(meta, data)
        self.assertEqual(2, len(out["selected"]))
        for row in out["selected"]:
            self.assertEqual("A & B & C <당분기>값&", row["text"])
            loc = out["index"][row["block_id"]]
            self.assertEqual(piece.encode(), raw[loc["start"]:loc["end"]])
            self.assertEqual(sha(piece.encode()), loc["fragment_hash"])
        for bad in ["&unknown;", "&#xZZ;", "&amp ", "<!-- &", "<가>"]:
            with self.subTest(bad=bad), self.assertRaises(Invalid):
                tree(("<DOCUMENT>A & B "+bad+"</DOCUMENT>").encode())

    def test_unpaired_korean_financial_caption_with_araea(self):
        line = "<P><경고> <이사ㆍ감사 전체의 보수현황></P>"
        meta, data, raw = fixture("<TITLE>Ⅱ. 사업의 내용</TITLE>" + line)
        result = extract(meta, data)
        row, = result["selected"]
        self.assertEqual("<경고> <이사ㆍ감사 전체의 보수현황>", row["text"])
        pos = result["index"][row["block_id"]]
        self.assertEqual(line.encode(), raw[pos["start"]:pos["end"]])

    def test_only_unpaired_korean_cell_captions_are_text(self):
        piece = '<TABLE><TR><TD WIDTH="30"><금융자산></TD><TD><부채>값</부채></TD></TR></TABLE>'
        meta, data, raw = fixture("<TITLE>Ⅱ. 사업의 내용</TITLE>" + piece)
        result = extract(meta, data)
        row, = result["selected"]
        self.assertIn("<금융자산>", row["text"])
        self.assertIn("값", row["text"])
        self.assertNotIn("<부채>", row["text"])
        pos = result["index"][row["block_id"]]
        self.assertIn("<금융자산>".encode(), raw[pos["start"]:pos["end"]])
        with self.assertRaises(Invalid):
            tree("<DOCUMENT><구조오류></DOCUMENT>".encode())

    def test_paragraph_caption_preserves_markup(self):
        piece = '<P>취득 <식품유통허가증> 현황</P><P><표1>표 제목</P><P><이름>값</이름></P>'
        meta, data, raw = fixture("<TITLE>Ⅱ. 사업의 내용</TITLE>" + piece)
        result = extract(meta, data)
        self.assertEqual(["취득 <식품유통허가증> 현황", "<표1>표 제목", "값"],
                         [row["text"] for row in result["selected"]])
        for row in result["selected"]:
            pos = result["index"][row["block_id"]]
            self.assertTrue(raw[pos["start"]:pos["end"]].startswith(b"<P>"))

    def test_wrapper_tables_only(self):
        inner = "<TABLE><TR><TD>값</TD></TR></TABLE>"
        start = "<TITLE>Ⅱ. 사업의 내용</TITLE><TABLE><TBODY><TR><TD><P>표제</P>"
        end = "</TD></TR></TBODY></TABLE>"
        out = extract(*fixture(start + inner + end)[:2])
        self.assertEqual(["표제", "값"], [r["text"] for r in out["selected"]])
        with self.assertRaises(Invalid):
            extract(*fixture(start + inner + "</TD><TD>다른 열" + end)[:2])

    def test_original_coordinates_bom_empty_elements_and_duplicates(self):
        piece = '<P note="a&gt;b">한글 &amp; US</P>'
        meta, data, xml = fixture("<TITLE>Ⅱ. 사업의 내용</TITLE><P/>" + piece * 2, prefix="\ufeff")
        result = extract(meta, data)
        self.assertEqual(2, len(result["selected"]))
        one, two = result["index"].values()
        self.assertEqual(one["end"], two["start"])
        for pos in one, two:
            segment = xml[pos["start"]:pos["end"]]
            self.assertEqual(piece.encode(), segment)
            self.assertEqual(sha(segment), pos["fragment_hash"])
            self.assertEqual(sha("한글 & US".encode()), pos["text_hash"])

    def test_nested_toc_and_linked_detail(self):
        meta, data, _ = fixture("""<TITLE>목 차</TITLE><SECTION-1><TITLE>II. 사업의 내용</TITLE>
          <SECTION-2><TITLE>연구</TITLE><P>'상세표-1. 연구실적' 참조</P></SECTION-2></SECTION-1>
          <SECTION-1><TITLE>XII. 상세표</TITLE><SECTION-2><TITLE>1. 연구실적</TITLE>
          <TABLE><TR><TH COLSPAN="2">과제</TH></TR><TR><TD ROWSPAN="2">기술</TD><TD>A</TD></TR>
          <TR><TD>B</TD></TR></TABLE></SECTION-2></SECTION-1>""")
        out = extract(meta, data)
        a, b, c = out["selected"]
        self.assertEqual(a["section"], "II. 사업의 내용 > 연구")
        self.assertEqual(c["text"], "과제 / 기술 | B")
        self.assertEqual(b["referenced_by"], [a["block_id"]])
        self.assertEqual(out["parts"][c["block_id"]]["row"], 3)
        self.assertFalse(out["report"]["warnings"])

    def test_splits_preserve_full_text_and_unmatched_reference(self):
        text = "가" * 601
        meta, data, _ = fixture("<TITLE>II. 사업의 내용</TITLE><P>" + text + "</P><P>'상세표-7. 부록'</P>")
        out = extract(meta, data)
        self.assertEqual(text, "".join(row["text"] for row in out["rows"][:2]))
        self.assertEqual("UNRESOLVED_REFERENCE", out["report"]["warnings"][0])

    def test_rejects_traversal_duplicate_wrong_member_and_bad_hash(self):
        for extra, member in [(("글.xml","글.xml"), "20260814999999.xml"), (("../note",), "20260814999999.xml"),
                              (("20260814999999.XML",), "20260814999999.xml"), ((), "other.xml")]:
            with self.assertRaises(Invalid):
                extract(*fixture(BUSINESS, extra, name=member)[:2])
        meta, data, _ = fixture(BUSINESS)
        for key in ["archive_hash", "content_hash", "corp_code", "period", "kind", "rcept_dt"]:
            with self.subTest(key=key), self.assertRaises(Invalid):
                extract(dict(meta, **{key: "00000000"}), data)

    def test_dtd_encoding_and_depth(self):
        for raw in [b'<xi:include href="other"/>',b'<?xml version="1.0" encoding="EUC-KR"?><D/>',
                    b'<!DOCTYPE D [<!ENTITY x "bad">]><D>&x;</D>', b"<x>"*129+b"</x>"*129]:
            with self.assertRaises(Invalid):
                tree(raw)

    def test_publication_repeat_conflict_and_cli(self):
        meta, data, _ = fixture(BUSINESS)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "result"
            content = files(extract(meta, data))
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda _: publish(target, content), range(8)))
            (root/"meta").write_bytes(canonical(meta))
            (root/"input").write_bytes(data)
            self.assertEqual(0, main([root/"meta", root/"input", target]))
            with self.assertRaisesRegex(Invalid, "OUTPUT_CONFLICT"):
                publish(target, {"clean.jsonl": b"other"})
            self.assertEqual((target/"clean.jsonl").read_bytes(), content["clean.jsonl"])
