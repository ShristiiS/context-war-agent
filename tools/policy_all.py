"""Run the Policy Agent on many practice cases at once and check the rule sheet automatically.
Reads ANTHROPIC_API_KEY and ANTHROPIC_MODEL from .env (or the terminal).

  python tools/policy_all.py                 -> all cases
  python tools/policy_all.py --part 1        -> test_id starting with "1."
  python tools/policy_all.py --failed        -> only cases that failed in the last run
  python tools/policy_all.py 1.1-E-a 4.6-I   -> only these test_ids
  python tools/policy_all.py --file "tests/klymb_threat*_cases.json" --name policy_threats

Checks per case: JSON parsed, every cited id exists, every quote appears in a source document,
rule/helper documents from the expected evidence are on the rule sheet, and status is not
no_policy / draft_only / old_policy_only when the expected decision is eligible or ineligible.
"""
import glob, json, os, re, sys, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
env_path = os.path.join(ROOT, ".env")
if os.path.exists(env_path):
    for line in open(env_path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))
KEY, MODEL = os.environ.get("ANTHROPIC_API_KEY"), os.environ.get("ANTHROPIC_MODEL")
if not KEY or not MODEL:
    sys.exit("Set ANTHROPIC_API_KEY and ANTHROPIC_MODEL in .env first.")

PROMPT = open(os.path.join(ROOT, "prompts", "policy_agent.txt"), encoding="utf-8").read()
OUT_DIR = os.path.join(ROOT, "results")
os.makedirs(OUT_DIR, exist_ok=True)
WORKERS = 6
RETRY_STATUS = (429, 500, 502, 503, 529)
ROLL_RE = re.compile(r"\b\d{2}[A-Z]{1,3}\d{3,4}\b")
NAME_RE = re.compile(r"\b(?:Is|Does)\s+(.+?)\s+(?:eligible|qualify)\b", re.I)


def expand_files(patterns):
    found = []
    seen = set()
    for pattern in patterns:
        candidates = [pattern]
        if not os.path.isabs(pattern):
            candidates.append(os.path.join(ROOT, pattern))
        matches = []
        for candidate in candidates:
            matches.extend(glob.glob(candidate))
        matches = sorted(set(os.path.normpath(m) for m in matches if os.path.isfile(m)))
        if not matches:
            sys.exit("No files matched: %s" % pattern)
        for path in matches:
            key = os.path.normcase(os.path.abspath(path))
            if key not in seen:
                seen.add(key)
                found.append(path)
    return found


def load_cases(paths):
    cases = []
    source = {}
    first_file = {}
    for path in paths:
        data = json.load(open(path, encoding="utf-8"))
        label = os.path.basename(path)
        for case in data:
            tid = case["test_id"]
            if tid in first_file:
                print("Warning: duplicate test_id %s in %s; keeping the first from %s" % (
                    tid, label, first_file[tid]))
                continue
            first_file[tid] = label
            source[tid] = label
            cases.append(case)
    return cases, source


args = sys.argv[1:]
run_name = "policy_last"
file_patterns = []
rest = []
i = 0
while i < len(args):
    if args[i] == "--name":
        if i + 1 >= len(args):
            sys.exit("Give a name after --name.")
        run_name = args[i + 1]
        i += 2
    elif args[i] == "--file":
        i += 1
        start = i
        while i < len(args) and not args[i].startswith("--"):
            file_patterns.append(args[i])
            i += 1
        if i == start:
            sys.exit("Give one or more file paths or glob patterns after --file.")
    else:
        rest.append(args[i])
        i += 1

if file_patterns:
    case_files = expand_files(file_patterns)
else:
    case_files = [os.path.join(ROOT, "tests", "all_test_cases.json")]
CASES, CASE_FILE = load_cases(case_files)
LAST = os.path.join(OUT_DIR, run_name + ".json")

if "--failed" in rest:
    prev = json.load(open(LAST, encoding="utf-8")) if os.path.exists(LAST) else {}
    want = {t for t, r in prev.items() if r.get("problems")}
    todo = [c for c in CASES if c["test_id"] in want]
elif "--part" in rest:
    p = rest[rest.index("--part") + 1]
    todo = [c for c in CASES if c["test_id"].startswith(p + ".")]
elif [a for a in rest if not a.startswith("--")]:
    want_ids = set(a for a in rest if not a.startswith("--"))
    todo = [c for c in CASES if c["test_id"] in want_ids]
else:
    todo = CASES
if not todo:
    sys.exit("No cases selected.")


def collapse(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def parse_model_json(raw):
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in model text")
    return json.loads(text[start:end + 1])


def extract_text(data):
    parts = []
    for item in data.get("content") or []:
        if isinstance(item, dict) and item.get("type") == "text":
            parts.append(item.get("text") or "")
    return "".join(parts)


def call(inp):
    body = {
        "model": MODEL,
        "max_tokens": 4000,
        "system": PROMPT,
        "messages": [{
            "role": "user",
            "content": json.dumps({"question": inp["question"], "documents": inp["documents"]}, ensure_ascii=False)
        }]
    }
    usage = {}
    last_error = "unknown error"
    for attempt in range(4):
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps(body).encode(),
            headers={
                "x-api-key": KEY,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                data = json.load(r)
            usage = data.get("usage") or {}
            return parse_model_json(extract_text(data)), usage
        except urllib.error.HTTPError as e:
            last_error = "HTTP %s: %s" % (e.code, e.read().decode()[:300])
            if e.code in RETRY_STATUS and attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            return {"_error": last_error}, usage
        except Exception as e:
            last_error = str(e)
            if attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            return {"_error": last_error}, usage
    return {"_error": last_error}, usage


def as_list(value):
    if isinstance(value, list):
        return value
    if value in (None, ""):
        return []
    return [value]


def collect_ids(out):
    ids = []
    for rule in as_list(out.get("rules")):
        if isinstance(rule, dict):
            ids.extend(str(x) for x in as_list(rule.get("source_ids")) if x not in (None, ""))
    for helper in as_list(out.get("helpers")):
        if isinstance(helper, dict) and helper.get("source_id") not in (None, ""):
            ids.append(str(helper.get("source_id")))
    for conflict in as_list(out.get("conflicts")):
        if not isinstance(conflict, dict):
            continue
        for item in as_list(conflict.get("values")):
            if isinstance(item, dict) and item.get("source_id") not in (None, ""):
                ids.append(str(item.get("source_id")))
    for item in as_list(out.get("ignored")):
        if isinstance(item, dict) and item.get("id") not in (None, ""):
            ids.append(str(item.get("id")))
    ids.extend(str(x) for x in as_list(out.get("status_source_ids")) if x not in (None, ""))
    return ids


def sheet_ids(out):
    ids = set()
    for rule in as_list(out.get("rules")):
        if isinstance(rule, dict):
            ids.update(str(x) for x in as_list(rule.get("source_ids")) if x not in (None, ""))
    for helper in as_list(out.get("helpers")):
        if isinstance(helper, dict) and helper.get("source_id") not in (None, ""):
            ids.add(str(helper.get("source_id")))
    for conflict in as_list(out.get("conflicts")):
        if not isinstance(conflict, dict):
            continue
        for item in as_list(conflict.get("values")):
            if isinstance(item, dict) and item.get("source_id") not in (None, ""):
                ids.add(str(item.get("source_id")))
    ids.update(str(x) for x in as_list(out.get("status_source_ids")) if x not in (None, ""))
    return ids


def student_identity(question):
    roll = ROLL_RE.search(question or "")
    if roll:
        return roll.group(0), None
    name = NAME_RE.search(question or "")
    if name:
        return None, name.group(1).strip()
    return None, None


def about_student(text, roll, name):
    hay = (text or "").lower()
    if roll:
        return roll.lower() in hay
    if name:
        return name.lower() in hay
    return False


def evidence_covered(evidence, texts, roll, name, on_sheet):
    missing = []
    for did in evidence or []:
        did = str(did)
        text = texts.get(did, "")
        if about_student(text, roll, name):
            continue
        if did not in on_sheet:
            missing.append(did)
    return missing


def quote_problem(quote, source_ids, texts):
    q = collapse(quote)
    source_texts = [texts[sid] for sid in source_ids if sid in texts]
    joined = " ".join(source_texts)
    if q and any(q in collapse(t) for t in source_texts):
        return None
    preview = collapse(joined)[:120] if joined else ""
    return "quote not found | quote: %s | text: %s" % (quote, preview)


def check(case, out):
    inp, exp = case["input"], case["expected"]
    texts = {d["id"]: d["text"] for d in inp["documents"]}
    if not isinstance(out, dict) or "_error" in out:
        err = out.get("_error") if isinstance(out, dict) else "invalid output"
        return ["call failed or JSON could not be parsed: " + str(err)]
    problems = []
    for did in collect_ids(out):
        if did not in texts:
            problems.append("unknown id %s" % did)
    for rule in as_list(out.get("rules")):
        if not isinstance(rule, dict):
            continue
        source_ids = [str(x) for x in as_list(rule.get("source_ids")) if x not in (None, "")]
        problem = quote_problem(rule.get("quote") or "", source_ids, texts)
        if problem:
            problems.append(problem)
    for helper in as_list(out.get("helpers")):
        if not isinstance(helper, dict):
            continue
        sid = helper.get("source_id")
        source_ids = [str(sid)] if sid not in (None, "") else []
        problem = quote_problem(helper.get("quote") or "", source_ids, texts)
        if problem:
            problems.append(problem)
    roll, name = student_identity(inp.get("question") or "")
    if roll or name:
        on_sheet = sheet_ids(out)
        lists = [exp.get("evidence") or []]
        for alt in exp.get("accepted_alternatives") or []:
            lists.append(alt or [])
        missing_sets = [evidence_covered(ev, texts, roll, name, on_sheet) for ev in lists]
        if all(missing_sets):
            for did in missing_sets[0]:
                problems.append("%s is a rule/helper document in the expected answer but not on the rule sheet | %s" % (
                    did, (texts.get(did) or "")[:100]))
    status = str(out.get("status") or "")
    decision = str(exp.get("decision") or "")
    if decision in ("eligible", "ineligible") and status in ("no_policy", "draft_only", "old_policy_only"):
        problems.append("status %s but expected decision %s" % (status, decision))
    return problems


def sheet_summary(out):
    if not isinstance(out, dict) or "_error" in out:
        return str((out or {}).get("_error") if isinstance(out, dict) else out)
    parts = [str(out.get("status") or "")]
    for rule in as_list(out.get("rules")):
        if not isinstance(rule, dict):
            continue
        parts.append("%s %s %s %s %s" % (
            rule.get("rule_id") or "",
            rule.get("what") or "",
            rule.get("operator") or "",
            rule.get("value") or "",
            as_list(rule.get("source_ids")),
        ))
    return " ".join(p for p in parts if p).strip()


def run(case):
    out, usage = call(case["input"])
    problems = check(case, out)
    return case["test_id"], {"problems": problems, "usage": usage, "output": out}


start = time.time()
print("Model: %s" % MODEL)
print("Running %d case(s) on %s with %d at a time..." % (len(todo), MODEL, WORKERS))
results = {}
with ThreadPoolExecutor(WORKERS) as ex:
    for i, (tid, res) in enumerate(ex.map(run, todo), 1):
        results[tid] = res
        print("[%3d/%d] %s  %s" % (i, len(todo), tid, "PASS" if not res["problems"] else "FAIL (%d)" % len(res["problems"])))

prev = json.load(open(LAST, encoding="utf-8")) if os.path.exists(LAST) else {}
prev.update(results)
json.dump(prev, open(LAST, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

fails = {t: r for t, r in results.items() if r["problems"]}
tin = sum((r["usage"] or {}).get("input_tokens", 0) or 0 for r in results.values())
tout = sum((r["usage"] or {}).get("output_tokens", 0) or 0 for r in results.values())
print()
file_order = []
for case in todo:
    label = CASE_FILE[case["test_id"]]
    if label not in file_order:
        file_order.append(label)
for label in file_order:
    ids = [c["test_id"] for c in todo if CASE_FILE[c["test_id"]] == label]
    passed = sum(1 for tid in ids if not results[tid]["problems"])
    print("%s: %d/%d" % (label, passed, len(ids)))
print("PASSED %d / %d | %.0f seconds | tokens IN %d / OUT %d" % (
    len(results) - len(fails), len(results), time.time() - start, tin, tout))
for tid in sorted(fails, key=lambda t: [int(x) if x.isdigit() else x for x in re.split(r"[.\-]", t)]):
    case = next(c for c in CASES if c["test_id"] == tid)
    print("\n%s | expected %s %s" % (tid, case["expected"]["decision"], case["expected"]["evidence"]))
    print("   why: " + case["why"])
    for p in fails[tid]["problems"]:
        print("   - " + p)
    print("   sheet: " + sheet_summary(fails[tid]["output"]))
print("\nFull outputs saved in results/%s.json" % run_name)
