"""009 standalone extraction. Positions always refer to the original XML bytes."""
import re
import sys
from collections import defaultdict

from filing import FIELDS, LIMIT, compact, flat, tree, unpack, verify
from primary_io import canonical, check, lines, parse, publish, read, sha


def path_key(section):
    return tuple(re.sub(r"^(?:[IVX]+|\d+(?:-\d+)?)\.", "", compact(p))
                 for p in section.split(" > ") if compact(p) != "목차")


def table_rows(table):
    pending, headers = {}, []
    check(not table.findall(".//TABLE"), "NESTED_TABLE")
    for number, row in enumerate(table.iter("TR"), 1):
        cells = {k: text for k, (text, _) in pending.items()}
        pending = {k: (text, n-1) for k, (text, n) in pending.items() if n > 1}
        col = 0
        for cell in row:
            while col in cells:
                col += 1
            height, width = int(cell.get("ROWSPAN", "1")), int(cell.get("COLSPAN", "1"))
            check(1 <= height <= 10000 and 1 <= width <= 1024 and col + width <= 2048, "SPAN_LIMIT")
            for offset in range(width):
                slot = col + offset
                check(slot not in cells, "OVERLAPPING_CELLS")
                cells[slot] = flat(cell) if not offset else None
                if height > 1:
                    pending[slot] = cells[slot], height - 1
            col += width
        values = [cells[i] for i in sorted(cells) if cells[i] is not None]
        if not any(values):
            continue
        text = " | ".join(values)
        if any(c.tag == "TH" for c in row):
            headers.append(text)
            check(len(headers) <= 128, "HEADER_LIMIT")
        else:
            yield number, " / ".join([*headers, text])


def select(rows):
    refs, missing = defaultdict(list), []
    targets = defaultdict(set)
    for row in rows:
        section = row["section"]
        if path_key(section)[:1] == ("상세표",):
            targets[compact(section.split(" > ")[-1])].add(section)
    for row in rows:
        if row["is_business"]:
            for match in re.finditer(r"""상세표\s*[-–]\s*(\d+\.\s*[^'"’”\r\n]+?)['"’”]""", row["text"]):
                title = compact(match[1])
                if len(targets[title]) == 1:
                    refs[next(iter(targets[title]))].append(row["block_id"])
                else:
                    missing.append([row["block_id"], title])
    chosen = []
    for row in rows:
        section = row["section"]
        path = path_key(section)
        if row["is_business"]:
            reason = "business"
        elif section in refs:
            reason = "linked_detail"
        elif path[:2] == ("회사의개요", "정관에관한사항"):
            reason = "charter"
        elif path and path[0].startswith("이사의경영진단") and row["kind"] == "A001":
            reason = "annual_management"
        else:
            continue
        item = dict(row, reason=reason, referenced_by=list(dict.fromkeys(refs.get(section, ()))))
        if reason == "charter" and "분기보고서" in compact(row["text"]) and re.search(
                "기재(?:를)?(?:하지않|하지아니|생략)", compact(row["text"])):
            item["omission_notice"] = True
        chosen.append(item)
    return chosen, missing


def extract(meta, archive, aliases=None):
    xml = unpack(meta, archive)
    audit = {}
    root, positions = tree(xml, audit)
    body = verify(meta, root)
    identity = {key: meta[key] for key in FIELDS}
    tags = {node.tag for node in body.iter()}
    edges = sorted({(p.tag, c.tag) for p in body.iter() for c in p})
    schema = sha(canonical([root.tag, meta["kind"], root.findtext("FORMULA-VERSION"), edges]))
    samples = {}
    for node in body.iter():
        if node.tag not in samples and len(samples) < 128:
            samples[node.tag] = " ".join((node.text or "").split())[:120]
        if aliases and node.tag in aliases:
            if aliases[node.tag] in ("P", "TITLE"):
                check(all(child.tag in ("SPAN", "A") for child in node), "STRUCTURAL_ALIAS")
            node.tag = aliases[node.tag]
    rows, index, parts, warnings = [], {}, {}, set()
    total = 0
    business_titles = 0

    def walk(node, path):
        nonlocal total, business_titles
        if node.tag == "COVER-TITLE" and compact(flat(node)) == compact(flat(root.find("DOCUMENT-NAME"))):
            return
        if node.tag in ("TITLE", "IMAGE", "FORMULA-VERSION"):
            return
        table = node.tag == "TABLE"
        if table and node.find(".//TABLE") is not None:
            # A single wrapper cell contains independent paragraphs and tables.
            rows_in_wrapper = node.findall("./TBODY/TR")
            check(len(rows_in_wrapper) == 1 and len(rows_in_wrapper[0]) == 1
                  and rows_in_wrapper[0][0].tag == "TD"
                  and all(c.tag in ("COLGROUP", "TBODY") for c in node), "NESTED_TABLE")
            table = False
        if table or (node.tag in {"P", "TD", "TE", "TU"} and not node.findall(".//TABLE")):
            start, end = positions[node]
            digest = sha(xml[start:end])
            section = " > ".join(path) or "본문"
            count = 0
            for number, value in (table_rows(node) if table else [(0, flat(node))]):
                count += 1
                total += len(value)
                check(total <= LIMIT, "TEXT_LIMIT")
                for offset in range(0, len(value), 600):
                    text = value[offset:offset+600]
                    if not text.strip():
                        continue
                    seq = len(rows) + 1
                    check(seq <= 200000 and len(section) <= 4096, "BLOCK_LIMIT")
                    key = f"{meta['rcept_no']}:{seq}"
                    rows.append(dict(identity, id=seq, section=section, text=text, block_id=key,
                                     is_business=path_key(section)[:1] == ("사업의내용",)))
                    index[key] = dict(start=start, end=end, fragment_hash=digest, text_hash=sha(text.encode()))
                    parts[key] = dict(element=node.tag, row=number, offset=offset)
            if table and not count and flat(node):
                warnings.add("TABLE_WITHOUT_ROWS")
            return
        if (node.text or "").strip() or any((c.tail or "").strip() for c in node):
            warnings.add("UNMAPPED_TEXT")
        current = path
        for child in node:
            if child.tag == "TITLE":
                title = flat(child)
                if title and compact(title) != "목차" and child.get("ATOC") != "N":
                    current = [*path, title]
                    if not path and path_key(title) == ("사업의내용",):
                        business_titles += 1
                else:
                    current = path
            else:
                walk(child, current)

    walk(body, [])
    selected, missing = select(rows)
    if not any(r["is_business"] for r in rows):
        warnings.add("NO_BUSINESS")
    if business_titles > 1:
        warnings.add("AMBIGUOUS_BUSINESS")
    if missing:
        warnings.add("UNRESOLVED_REFERENCE")
    headers = sorted({flat(t)[:180] for t in body.iter("TH") if flat(t)})
    report = dict(identity, archive_hash=meta["archive_hash"], content_hash=meta["content_hash"],
                  schema=schema, tags=sorted(tags), headers=headers, warnings=sorted(warnings),
                  unresolved=missing, paths=sorted({r["section"] for r in rows}),
                  business_blocks=sum(r["is_business"] for r in rows))
    if audit:
        report["repair"] = audit
    return dict(rows=rows, selected=selected, index=index, parts=parts, report=report, samples=samples, edges=edges)


def files(result):
    return {"clean.jsonl": lines(result["rows"]), "expanded.jsonl": lines(result["selected"]),
            "index.json": canonical(result["index"]), "parts.json": canonical(result["parts"]),
            "structure.json": canonical(result["report"])}


def main(args):
    if len(args) != 3:
        return 2
    try:
        result = extract(parse(read(args[0])), read(args[1], LIMIT))
        publish(args[2], files(result))
        return 3 if result["report"]["warnings"] else 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
