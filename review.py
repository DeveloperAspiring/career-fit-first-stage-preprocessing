"""Additive review. Model output selects original rows and cannot rewrite evidence."""
import re
from collections import defaultdict

from extract import extract, files, path_key
from filing import compact
from primary_io import Invalid, canonical, check, lines, parse, publish, read, sha
from qwen_client import Unavailable, validate_model

ROLES = {"TITLE", "P", "TABLE", "TR", "TH", "TD"}
KNOWN = ROLES | set("""A BODY COL COLGROUP COMPANY-NAME COVER COVER-TITLE DOCUMENT DOCUMENT-NAME
EXTRACTION FORMULA-VERSION IMAGE IMG IMG-CAPTION LIBRARY PGBRK SPAN SUMMARY TABLE-GROUP TBODY
TE THEAD TU""".split())
INTEREST = re.compile("사업목적|신규사업|신사업|사업전략|기술개발|연구개발|개발실적|주요계약|수주상황|설비투자|신규투자|사업양수|사업양도|사업결합|사업부문|영업부문|신제품|투자계획|특허|기술이전|생산능력")
ACTION = re.compile("출시|개시|신설|상용화|공급계약|사업목적|본격화|개발완료|기술이전|시장진출|투자계획|양산|수주계약|생산능력")


def checked_aliases(value, allowed):
    check(type(value) is dict and 0 < len(value) <= 32, "BAD_ALIAS")
    for tag, role in value.items():
        check(tag in allowed and re.fullmatch("[A-Z][A-Z0-9_-]{0,63}", tag)
              and tag not in KNOWN and not tag.startswith("SECTION-")
              and type(role) is str and role in ROLES, "BAD_ALIAS")
    return value


def compare(report, first, prior):
    for ref in (first, prior):
        if ref is not None:
            check(ref["corp_code"] == report["corp_code"] and ref["period"] < report["period"]
                  and ref["rcept_no"] != report["rcept_no"] and not ref["warnings"], "WRONG_REFERENCE")
    if first and prior:
        check(first["period"] <= prior["period"], "WRONG_REFERENCE")
    previous = prior or {}
    delta = {}
    for field in ("paths", "tags", "headers"):
        norm = path_key if field == "paths" else compact
        old = {norm(x) for x in previous.get(field, [])}
        current = {norm(x) for x in report[field]}
        delta["new_" + field] = [x for x in report[field] if norm(x) not in old] if prior else []
        delta["lost_" + field] = [x for x in previous.get(field, []) if norm(x) not in current]
    delta["baseline_gap"] = sorted(set((first or {}).get("paths", [])) - set(report["paths"]))
    delta["volume_loss"] = report["business_blocks"] * 2 < previous.get("business_blocks", 0)
    delta["prior"] = previous.get("rcept_no")
    return delta


def candidates(result, delta):
    included = {row["block_id"] for row in result["selected"]}
    best = {}
    for row in result["rows"]:
        if row["block_id"] in included:
            continue
        section, raw = row["section"], row["text"]
        text = compact(raw)
        if len(text) < 10 or re.search("기재하지|기재를생략|기재생략|본문위치로이동", text):
            continue
        new = section in delta["new_paths"]
        header = any(compact(h) in text and INTEREST.search(compact(h)) for h in delta["new_headers"])
        signal = INTEREST.search(text) and ACTION.search(text)
        named = INTEREST.search(compact(section))
        if not (new or header or signal or named):
            continue
        score = 4 * bool(signal) + 2 * header + ("|" not in raw) + 4 * bool(named)
        hit = INTEREST.search(raw)
        start = max(0, hit.start()-45) if hit else 0
        candidate = dict(section=section, block_id=row["block_id"], priority=score, quote=raw[start:start+165],
                         reason="new_path" if new else "new_header" if header else "scope_gap")
        if section not in best or score > best[section]["priority"]:
            best[section] = candidate
    return sorted(best.values(), key=lambda row: (-row["priority"], row["block_id"]))


def decisions(reply, count):
    check(type(reply) is dict and set(reply) == {"include","skip","hold"}, "INVALID_DECISION")
    result = {}
    for key, values in reply.items():
        check(type(values) is list)
        for i in values:
            check(type(i) is int and 1 <= i <= count and i not in result, "INVALID_RANGE")
            result[i] = key
    check(len(result) == count, "MISSING_DECISION")
    return result


class Session:
    def __init__(self, model, weights, binding, ask, cache, remaining):
        validate_model(model)
        check(re.fullmatch("[a-f0-9]{64}", weights) and re.fullmatch("[a-f0-9]{64}", binding))
        self.ident = [model, weights, binding]
        self.ask, self.cache, self.remaining = ask, cache, remaining
        self.responses = []

    def request(self, payload, validate):
        self.remaining()
        key = sha(canonical([self.ident, payload]))
        location = self.cache / key if self.cache else None
        cached = bool(location and location.exists())
        if cached:
            raw = read(location / "response", 65536)
            check(read(location / "digest") == sha(raw).encode(), "CACHE_CORRUPT")
        else:
            reply = self.ask(payload, self.remaining)
            check(isinstance(reply, str) and 0 < len(reply) <= 65536, "INVALID_REPLY")
            raw = reply.encode()
            check(len(raw) <= 65536, "INVALID_REPLY")
        self.remaining()
        self.responses.append(dict(request_hash=key, response=raw.decode()))
        # Keep exact model bytes for replay. Only a single full JSON fence is allowed.
        fence = re.fullmatch(rb"\s*```json[ \t]*\r?\n(.*?)\r?\n```\s*", raw, re.S)
        result = validate(parse(fence[1] if fence else raw))
        if not cached and location:
            publish(location, {"response": raw, "digest": sha(raw).encode()}, self.remaining)
        return key, result


def recover(meta, archive, result, rules, session):
    report = result["report"]
    schema = report["schema"]
    observed = set(report["tags"]) - KNOWN
    if schema in rules:
        return extract(meta, archive, checked_aliases(rules[schema], observed)), None
    if report["business_blocks"]:
        return result, None
    unknown = [tag for tag in sorted(observed) if not tag.startswith("SECTION-")][:32]
    if not unknown:
        return result, None
    examples = [{"tag": tag, "text": result["samples"].get(tag, ""),
                 "parents": [p for p,c in result["edges"] if c == tag][:5]} for tag in unknown]
    request = dict(action="aliases", examples=examples, roles=sorted(ROLES),
                   instruction='관측된 비표준 태그만 표준 역할로 대응한다. {"aliases":{"HEADING":"TITLE"}} 형식.')

    def validate(value):
        check(type(value) is dict and set(value) == {"aliases"})
        aliases = checked_aliases(value["aliases"], unknown)
        trial = extract(meta, archive, aliases)
        check(trial["report"]["business_blocks"] and not trial["report"]["warnings"], "FAILED_REPARSE")
        return trial, dict(schema=schema, aliases=aliases)

    _, (trial, proposal) = session.request(request, validate)
    return trial, proposal


def review(meta, archive, session, *, first=None, prior=None, rules=None, prepared=None):
    session.remaining()
    result = prepared if prepared is not None else extract(meta, archive)
    proposal, issues = None, []
    try:
        result, proposal = recover(meta, archive, result, rules or {}, session)
    except (ValueError, RecursionError):
        issues.append("RULE_REVIEW_REQUIRED")
    report = result["report"]
    delta = compare(report, first, prior)
    queue = candidates(result, delta)
    selected = list(result["selected"])
    delta["charter_omissions"] = [v["block_id"] for v in selected if v.get("omission_notice")]
    issues.extend(report["warnings"])
    if delta["volume_loss"] or any(path_key(p)[:1] == ("사업의내용",) for p in delta["lost_paths"]):
        issues.append("CHECK_BUSINESS_LOSS")
    index = {row["block_id"]: row for row in result["rows"]}
    per_path = defaultdict(list)
    for row in result["rows"]:
        per_path[row["section"]].append(row["block_id"])
    decisions_log, context = [], []
    for offset in range(0, len(queue), 16):
        batch = queue[offset:offset+16]
        request = dict(action="review", candidates=[
            dict(number=i, section=value["section"], quote=value["quote"])
            for i,value in enumerate(batch, 1)],
            instruction='사업·투자·연구·제품의 구체적 근거 include, 형식만 skip, 불확실 hold. '
                        '모든 번호를 정확히 한 번씩 {"include":[],"skip":[],"hold":[]}로 답한다.')
        if report["warnings"]:
            issues.append("PENDING")
            break
        try:
            key, choices = session.request(request, lambda obj: decisions(obj, len(batch)))
        except (ValueError, RecursionError):
            issues.append("INVALID_REVIEW")
            continue
        for number, candidate in enumerate(batch, 1):
            row = index[candidate["block_id"]]
            choice = choices[number]
            review_key = sha(canonical([key, candidate]))
            decisions_log.append(dict(block_id=row["block_id"], review_key=review_key, decision=choice))
            if choice == "hold":
                issues.append("HOLD")
            if choice != "include":
                continue
            selected.append(dict(row, reason="qwen_evidence", referenced_by=[], review_key=review_key))
            neighbors = per_path[row["section"]]
            pos = neighbors.index(row["block_id"])
            context.append(dict(block_id=row["block_id"], before=neighbors[max(0,pos-3):pos],
                                after=neighbors[pos+1:pos+4]))
    keys = [row["block_id"] for row in selected]
    check(len(set(keys)) == len(keys) and all(set(row["referenced_by"]) <= index.keys() for row in selected))
    locations = {key: result["index"][key] for key in keys}
    status = dict(complete=not issues and len(decisions_log) == len(queue), issues=sorted(set(issues)),
                  candidates=len(queue), decisions=len(decisions_log), model=session.ident[0],
                  weights_hash=session.ident[1], input_hash=session.ident[2])
    output = files(result)
    output.update({"reviewed.jsonl": lines(selected), "reviewed-index.json": canonical(locations),
                   "changes.json": canonical(delta), "candidates.jsonl": lines(queue),
                   "model.jsonl": lines(session.responses), "decisions.jsonl": lines(decisions_log),
                   "context.jsonl": lines(context), "validation.json": canonical(status)})
    if proposal:
        output["proposal.json"] = canonical(proposal)
    session.remaining()
    return output
