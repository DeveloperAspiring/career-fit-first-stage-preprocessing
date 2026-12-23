"""Read-only comparison with the two public synthetic fixtures in the test project."""
import sys,io,zipfile,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from filing import FIELDS
from extract import extract,sha
base=Path(sys.argv[1])
data=[json.loads(v) for v in (base/"expected.jsonl").read_bytes().splitlines()]
prior=None
for year in ("2025","2026"):
    expected=[r for r in data if r["rcept_no"].startswith(year)]
    xml=(base/(year+".xml")).read_bytes()
    out=io.BytesIO()
    meta={k:expected[0][k] for k in FIELDS}
    with zipfile.ZipFile(out,"w") as z:z.writestr(meta["rcept_no"]+".xml",xml)
    blob=out.getvalue()
    meta.update(archive_hash=sha(blob),content_hash=sha(xml))
    result=extract(meta,blob)
    assert result["selected"]==[r for r in expected if r['reason']!='qwen_evidence']
    assert not result["report"]["warnings"]
    for key,pos in result["index"].items():
        assert sha(xml[pos["start"]:pos["end"]])==pos["fragment_hash"]
    print(year,len(result['rows']),len(result['selected']),"baseline OK")
    from review import review,Session
    from primary_io import parse
    def ask(request,remaining):
        lookup=json.loads((base/"responses.json").read_bytes())["decisions"]
        answer={k:[] for k in ["include","skip","hold"]}
        for c in request["candidates"]:
            answer[lookup[c["section"].split(" > ")[-1]]].append(c["number"])
        return json.dumps(answer)
    session=Session("Qwen4","1"*64,"2"*64,ask,None,lambda: 5)
    files=review(meta,blob,session,prior=prior,first=prior)
    rows=[parse(x) for x in files['reviewed.jsonl'].splitlines()]
    assert parse(files["validation.json"])["complete"]
    assert [{k:v for k,v in row.items() if k!="review_key"} for row in rows]==[{k:v for k,v in row.items() if k!="review_key"} for row in expected]
    assert set(parse(files["reviewed-index.json"]))=={r['block_id'] for r in expected}
    prior=result["report"]
    print(year,[r["id"] for r in rows],"review OK")
