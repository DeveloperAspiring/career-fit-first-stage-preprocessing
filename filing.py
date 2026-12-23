"""Parse the original XML without rewriting any bytes or searching for text."""
from bisect import bisect_right
import io
import re
import unicodedata
import zipfile
import zlib
from datetime import date
from xml.etree.ElementTree import TreeBuilder
from xml.parsers import expat

from primary_io import Invalid, check, sha

LIMIT = 64 * 1024 * 1024
FIELDS = ("corp_code", "corp_name", "stock_code", "rcept_no", "rcept_dt", "period", "report_nm", "kind")
KINDS = {"A001": ("사업보고서", {"11011"}), "A002": ("반기보고서", {"11012"}),
         "A003": ("분기보고서", {"11013", "11014"})}


def compact(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def flat(node):
    return " ".join("".join(node.itertext()).split())


def unpack(meta, archive):
    check(0 < len(archive) <= LIMIT and sha(archive) == meta.get("archive_hash"), "ZIP_HASH")
    check(re.fullmatch("[0-9]{14}", meta.get("rcept_no", "")), "RECEIPT")
    member = meta["rcept_no"] + ".xml"
    try:
        with zipfile.ZipFile(io.BytesIO(archive), metadata_encoding="cp949") as source:
            check(0 < len(source.filelist) <= 256, "ZIP_COUNT")
            seen = set()
            size = 0
            for info in source.infolist():
                name = info.filename
                normalized = unicodedata.normalize("NFC", name.casefold())
                check(name == info.orig_filename and normalized not in seen
                      and not name.startswith("/") and "\\" not in name and ":" not in name
                      and not {"", ".", ".."}.intersection(name.rstrip("/").split("/"))
                      and not info.flag_bits & 1
                      and info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED), "ZIP_ENTRY")
                seen.add(normalized)
                with source.open(info):
                    pass  # Check the local header against its central directory name.
                size += info.file_size
                check(size <= 3 * LIMIT, "ZIP_SIZE")
            check(member in seen, "MISSING_RECEIPT")
            member = next(name for name in source.namelist() if name.casefold() == member)
            check(source.getinfo(member).file_size <= LIMIT, "XML_SIZE")
            with source.open(member) as stream:
                data = stream.read(LIMIT + 1)
            check(len(data) == source.getinfo(member).file_size and 0 < len(data) <= LIMIT, "XML_SIZE")
    except (zipfile.BadZipFile, UnicodeError, zlib.error, EOFError, NotImplementedError):
        raise Invalid("INVALID_ZIP") from None
    check(sha(data) == meta.get("content_hash"), "XML_HASH")
    return data


def repair(xml, audit):
    """Only for malformed DART exports. Leave entity references for Expat to validate."""
    check(b"<DOCUMENT" in xml and b"<!DOCTYPE" not in xml, "INVALID_XML")
    output, offsets, growth = bytearray(), [], [0]
    protected = ((b"<!--", b"-->"), (b"<![CDATA[", b"]]>"), (b"<?", b"?>"))
    # Financial captions are text only when unpaired and outside a tag.
    closing = set(re.findall(rb"</([^<>\s]+)\s*>", xml))
    cursor = 0
    while cursor < len(xml):
        hits = re.compile(rb"[<&]").search(xml, cursor)
        if not hits:
            output.extend(xml[cursor:])
            break
        start = hits.start()
        output.extend(xml[cursor:start])
        if xml[start] == 60:
            end = None
            for left, right in protected:
                if xml.startswith(left, start):
                    stop = xml.find(right, start + len(left))
                    check(stop >= 0, "INVALID_XML")
                    end = stop + len(right)
                    break
            if end:
                output.extend(xml[start:end])
                cursor = end
                continue
            label = re.compile(rb"<([^<>=\"'/&\r\n]{1,384})>").match(xml, start)
            value = label[1].decode() if label else ""
            # DART prints accounts, permits and table captions in angle brackets
            # inside text-bearing elements. Never rewrite paired XML elements.
            text_caption = False
            if re.fullmatch(r"(?:[가-힣]{2,64}|표[0-9]{1,4})", value):
                previous = xml.rfind(b"<", max(0, start-65536), start)
                text_caption = previous >= 0 and re.fullmatch(
                    rb"<(?:T[DH]|P)(?:\s[^<>]*)?>[^<>]*", xml[previous:start]) is not None
            if (not (text_caption or value in ("당분기", "전분기", "경고") or (" " in value.strip() and re.fullmatch(
                    r"[가-힣0-9][가-힣A-Za-z0-9~().,%·ㆍ -]*", value)))
                    or label[1] in closing):
                output.append(60)
                cursor = start + 1
                continue
            replacement = b"&lt;"
        else:
            if re.compile(rb"&(?:#|[^;\s&<>\"']+;|(?:amp|apos|quot|lt|gt)\b)").match(xml, start):
                output.append(38)
                cursor = start + 1
                continue
            replacement = b"&amp;"
        check(len(offsets) < 100000, "REPAIR_LIMIT")
        output.extend(replacement)
        offsets.append(len(output))
        growth.append(growth[-1] + len(replacement)-1)
        cursor = start + 1
    check(offsets, "INVALID_XML")
    if audit is not None:
        audit.update(profile="dart-captions-v1", count=len(offsets), parsed_hash=sha(output),
                     map_hash=sha(repr((offsets, growth)).encode("ascii")))
    return bytes(output), lambda pos: pos - growth[bisect_right(offsets, pos)]


def tree(xml, audit=None):
    try:
        return parse_tree(xml)
    except expat.ExpatError:
        repaired, original = repair(xml, audit)
        try:
            root, positions = parse_tree(repaired)
        except expat.ExpatError:
            raise Invalid("INVALID_XML") from None
        return root, {node: (original(a), original(b)) for node, (a, b) in positions.items()}


def parse_tree(xml):
    # UTF-8 BOM is allowed. Preserve its three bytes in the coordinate system.
    check(b"\0" not in xml, "ENCODING")
    xml.decode("utf-8-sig")
    parser = expat.ParserCreate()
    builder = TreeBuilder()
    stack, positions = [], {}

    def deny(*args):
        raise Invalid("UNSAFE_XML")

    def start(name, attrs):
        check(name.lower().split(":")[-1] != "include", "UNSUPPORTED_INCLUDE")
        check(len(stack) < 128 and len(positions) < 500_000 and len(attrs) <= 256, "XML_LIMIT")
        node = builder.start(name.upper(), attrs)
        begin = parser.CurrentByteIndex
        match = re.compile(rb"""<(?:[^<>"']|"[^"]*"|'[^']*')*>""").match(xml, begin, begin + 65536)
        check(match, "START_TAG_LIMIT")
        stack.append((node, xml[match.end()-2:match.end()] == b"/>"))
        positions[node] = (begin, None)

    def end(name):
        node, empty = stack.pop()
        builder.end(name.upper())
        begin = positions[node][0]
        stop = parser.CurrentByteIndex
        # Empty tags have no closing event bytes. A following sibling's
        # or parent's closing tag must not be consumed.
        if not empty:
            check(xml[stop:stop+2] == b"</", "XML_POSITION")
            stop = xml.index(b">", stop) + 1
        positions[node] = (begin, stop)

    parser.StartDoctypeDeclHandler = parser.ExternalEntityRefHandler = deny
    parser.XmlDeclHandler = lambda version, encoding, standalone: check(
        encoding is None or encoding.upper() == "UTF-8", "ENCODING")
    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.CharacterDataHandler = builder.data
    parser.Parse(xml, True)
    return builder.close(), positions


def verify(meta, root):
    check(all(isinstance(meta.get(k), str) and meta[k].strip() for k in FIELDS), "METADATA")
    check(re.fullmatch("[0-9]{8}", meta["corp_code"]) and re.fullmatch("[0-9A-Z]{6}", meta["stock_code"])
          and meta["rcept_no"][:8] == meta["rcept_dt"] and meta["kind"] in KINDS, "METADATA")
    label, codes = KINDS[meta["kind"]]
    check(root.tag == "DOCUMENT" and len(root.findall("BODY")) == 1, "NOT_DOCUMENT")
    check(len(root.findall("COMPANY-NAME")) == 1 and
          root.find("COMPANY-NAME").get("AREGCIK") == meta["corp_code"], "WRONG_COMPANY")
    title = root.find("DOCUMENT-NAME")
    check(len(root.findall("DOCUMENT-NAME")) == 1 and title.get("ACODE") in codes
          and label in compact(flat(title))
          and compact(meta["report_nm"]).endswith(label + "(" + meta["period"] + ")"), "REPORT_TYPE")
    dates = {"PERIODFROM": set(), "PERIODTO": set()}
    for node in root.iter():
        unit = node.get("AUNIT", "").upper()
        if unit in dates:
            value = compact(node.get("AUNITVALUE") or flat(node))
            parts = re.fullmatch(r"([0-9]{4})[년./-]?([0-9]{1,2})[월./-]?([0-9]{1,2})일?\.?", value)
            check(parts, "PERIOD")
            dates[unit].add(date(*map(int, parts.groups())))
    check(all(len(values) == 1 for values in dates.values()), "PERIOD")
    begin, end = (next(iter(values)) for values in dates.values())
    check(begin <= end <= date.fromisoformat(meta["rcept_dt"]) and end.strftime("%Y.%m") == meta["period"],
          "PERIOD")
    return root.find("BODY")
