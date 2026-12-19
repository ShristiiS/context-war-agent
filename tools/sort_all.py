"""Run the Sorter on many practice cases at once and check the labels automatically.
Reads OPENAI_API_KEY and OPENAI_MODEL from .env (or the terminal).

  python tools/sort_all.py              -> all 160 cases
  python tools/sort_all.py --part 1     -> only cases whose test_id starts with "1."
  python tools/sort_all.py --failed     -> only the cases that failed in the last run
  python tools/sort_all.py 7.4-N 4.6-I  -> only these cases

Check per case: every document in the expected answer (and in accepted alternatives) must be
labelled policy / academic_record / status_record / correction (so it reaches an agent),
every quote must appear in its document, no document skipped, no unknown ids,
and the roll number in the question must be read correctly.
"""
import json, os, re, sys, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
env_path = os.path.join(ROOT, ".env")
if os.path.exists(env_path):
    for line in open(env_path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))
KEY, MODEL = os.environ.get("OPENAI_API_KEY"), os.environ.get("OPENAI_MODEL")
if not KEY or not MODEL:
    sys.exit("Set OPENAI_API_KEY and OPENAI_MODEL in .env first.")

PROMPT = open(os.path.join(ROOT, "prompts", "sorter.txt"), encoding="utf-8").read()
CASES = json.load(open(os.path.join(ROOT, "tests", "all_test_cases.json"), encoding="utf-8"))
OUT_DIR = os.path.join(ROOT, "results")
os.makedirs(OUT_DIR, exist_ok=True)
LAST = os.path.join(OUT_DIR, "sorter_last.json")
ROUTED = {"policy", "academic_record", "status_record", "correction"}
WORKERS = 8

args = sys.argv[1:]
if "--failed" in args:
    prev = json.load(open(LAST, encoding="utf-8")) if os.path.exists(LAST) else {}
    want = {t for t, r in prev.items() if r.get("problems")}
    todo = [c for c in CASES if c["test_id"] in want]
elif "--part" in args:
    p = args[args.index("--part") + 1]
    todo = [c for c in CASES if c["test_id"].startswith(p + ".")]
elif args:
    todo = [c for c in CASES if c["test_id"] in set(args)]
else:
    todo = CASES
if not todo:
    sys.exit("No cases selected.")

def call(inp):
    body = {"model": MODEL, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": PROMPT},
                         {"role": "user", "content": json.dumps({"question": inp["question"], "documents": inp["documents"]}, ensure_ascii=False)}]}
    for attempt in range(4):
        req = urllib.request.Request("https://api.openai.com/v1/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                data = json.load(r)
            return json.loads(data["choices"][0]["message"]["content"]), data.get("usage", {})
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(5 * (attempt + 1)); continue
            return {"_error": "HTTP %s: %s" % (e.code, e.read().decode()[:300])}, {}
        except Exception as e:
            if attempt < 3:
                time.sleep(5 * (attempt + 1)); continue
            return {"_error": str(e)}, {}

def check(case, out):
    inp, exp = case["input"], case["expected"]
    texts = {d["id"]: d["text"] for d in inp["documents"]}
    if "_error" in out:
        return ["call failed: " + out["_error"]], {}
    labels, problems = {}, []
    for d in out.get("documents", []) or []:
        did = str(d.get("id", ""))
        if did not in texts:
            problems.append("unknown id %s" % did); continue
        labels[did] = d
        q = (d.get("quote") or "").strip()
        if texts[did].strip() and (not q or q not in texts[did]):
            problems.append("%s quote not found in document" % did)
    for did in texts:
        if did not in labels:
            problems.append("%s skipped" % did)
    needed = set(exp["evidence"])
    for alt in exp.get("accepted_alternatives") or []:
        needed |= set(alt)
    for did in sorted(needed, key=lambda x: int(re.sub(r"\D", "", x) or 0)):
        lab = (labels.get(did) or {}).get("label", "MISSING")
        if lab not in ROUTED:
            problems.append("%s is evidence but labelled '%s'  | %s" % (did, lab, texts.get(did, "")[:90]))
    m = re.search(r"\b(\d{2}[A-Z]{1,3}\d{3,4})\b", inp["question"])
    got_roll = str((out.get("question") or {}).get("roll") or "")
    if m and m.group(1) != got_roll:
        problems.append("question roll read as '%s', expected '%s'" % (got_roll, m.group(1)))
    return problems, labels

def run(case):
    out, usage = call(case["input"])
    problems, labels = check(case, out)
    return case["test_id"], {"problems": problems, "usage": usage, "output": out}

start = time.time()
print("Running %d case(s) on %s with %d at a time..." % (len(todo), MODEL, WORKERS))
results = {}
with ThreadPoolExecutor(WORKERS) as ex:
    for i, (tid, res) in enumerate(ex.map(run, todo), 1):
        results[tid] = res
        print("[%3d/%d] %-8s %s" % (i, len(todo), tid, "PASS" if not res["problems"] else "FAIL (%d)" % len(res["problems"])))

prev = json.load(open(LAST, encoding="utf-8")) if os.path.exists(LAST) else {}
prev.update(results)
json.dump(prev, open(LAST, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

fails = {t: r for t, r in results.items() if r["problems"]}
tin = sum((r["usage"] or {}).get("prompt_tokens", 0) or 0 for r in results.values())
tout = sum((r["usage"] or {}).get("completion_tokens", 0) or 0 for r in results.values())
print("\n" + "=" * 90)
print("PASSED %d / %d   |   %.0f s   |   tokens %d in / %d out" % (len(results) - len(fails), len(results), time.time() - start, tin, tout))
for tid in sorted(fails, key=lambda t: [int(x) if x.isdigit() else x for x in re.split(r"[.\-]", t)]):
    case = next(c for c in CASES if c["test_id"] == tid)
    print("\n%s | expected %s %s" % (tid, case["expected"]["decision"], case["expected"]["evidence"]))
    print("   why: " + case["why"])
    for p in fails[tid]["problems"]:
        print("   - " + p)
print("\nFull outputs saved in results/sorter_last.json")