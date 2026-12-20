"""Run the full live agent (Policy Agent included) and score the replies.

  python tools/live_test.py --local --name live_local 0-DEMO 1.1-E-a
  python tools/live_test.py --url https://context-war-agent.vercel.app/api/context-war --name live_url
  python tools/live_test.py --file "tests/klymb_threat*_cases.json" --name live_threats --limit 10
"""
import glob, json, os, sys, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

OUT_DIR = os.path.join(ROOT, "results")
os.makedirs(OUT_DIR, exist_ok=True)
WORKERS = 3
DEFAULT_URL = "https://context-war-agent.vercel.app/api/context-war"
DECISIONS = ("eligible", "ineligible", "insufficient_info")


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
    first_file = {}
    source = {}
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
run_name = "live_last"
file_patterns = []
url = DEFAULT_URL
local = False
limit = None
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
    elif args[i] == "--url":
        if i + 1 >= len(args):
            sys.exit("Give a URL after --url.")
        url = args[i + 1]
        i += 2
    elif args[i] == "--local":
        local = True
        i += 1
    elif args[i] == "--limit":
        if i + 1 >= len(args):
            sys.exit("Give a number after --limit.")
        limit = int(args[i + 1])
        i += 2
    else:
        rest.append(args[i])
        i += 1

if file_patterns:
    case_files = expand_files(file_patterns)
else:
    case_files = [os.path.join(ROOT, "tests", "all_test_cases.json")]
    threat = os.path.join(ROOT, "tests")
    # ids may live in threat files; load them too when specific ids are requested
CASES, CASE_FILE = load_cases(case_files)
if [a for a in rest if not a.startswith("--")] and not file_patterns:
    threat_files = expand_files([os.path.join(ROOT, "tests", "klymb_threat*_cases.json")])
    extra, extra_source = load_cases(threat_files)
    have = {c["test_id"] for c in CASES}
    for case in extra:
        if case["test_id"] not in have:
            CASES.append(case)
            CASE_FILE[case["test_id"]] = extra_source[case["test_id"]]
            have.add(case["test_id"])

LAST = os.path.join(OUT_DIR, run_name + ".json")
if [a for a in rest if not a.startswith("--")]:
    want = set(a for a in rest if not a.startswith("--"))
    todo = [c for c in CASES if c["test_id"] in want]
else:
    todo = CASES
if limit is not None:
    todo = todo[:limit]
if not todo:
    sys.exit("No cases selected.")


def evidence_score(submitted, expected_sets):
    best = 0.0
    submitted = list(submitted or [])
    for expected in expected_sets:
        expected = [str(x) for x in (expected or [])]
        denom = len(submitted) + len(expected)
        if denom == 0:
            score = 60.0
        else:
            matching = len(set(submitted) & set(expected))
            score = 120.0 * matching / denom
        if score > best:
            best = score
    return best


def score_case(case, decision, evidence):
    exp = case["expected"]
    sets = [exp.get("evidence") or []]
    for alt in exp.get("accepted_alternatives") or []:
        sets.append(alt or [])
    points = 40.0 if decision == exp.get("decision") else 0.0
    points += evidence_score(evidence, sets)
    return points


def request_body(case):
    inp = case["input"]
    return {
        "case_id": inp.get("case_id"),
        "question": inp.get("question"),
        "documents": inp.get("documents") or [],
    }


def valid_reply(case, reply):
    if not isinstance(reply, dict):
        return False
    sent = case["input"].get("case_id")
    if reply.get("case_id") != sent:
        return False
    if reply.get("decision") not in DECISIONS:
        return False
    evidence = reply.get("evidence")
    if not isinstance(evidence, list) or not (1 <= len(evidence) <= 5):
        return False
    ids = [str(d.get("id")) for d in case["input"].get("documents") or [] if isinstance(d, dict) and d.get("id") not in (None, "")]
    seen = []
    for item in evidence:
        text = str(item)
        if text not in ids or text in seen:
            return False
        seen.append(text)
    return True


def call_local(case):
    from agent.pipeline import run_case
    return run_case(request_body(case), show_steps=False, deadline_seconds=50)


def call_url(case):
    data = json.dumps(request_body(case), ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        return json.loads(resp.read().decode("utf-8"))


def run_one(case):
    started = time.time()
    reply = None
    error = ""
    try:
        reply = call_local(case) if local else call_url(case)
    except Exception as e:
        error = str(e)
        reply = {}
    seconds = time.time() - started
    ok = valid_reply(case, reply)
    decision = reply.get("decision") if isinstance(reply, dict) else None
    evidence = reply.get("evidence") if isinstance(reply, dict) else []
    score = score_case(case, decision, evidence) if ok else 0.0
    decision_ok = ok and decision == case["expected"].get("decision")
    return case["test_id"], {
        "valid": ok,
        "decision": decision,
        "evidence": evidence,
        "decision_ok": decision_ok,
        "score": score,
        "seconds": seconds,
        "error": error,
        "reply": reply,
        "expected": case["expected"],
    }


print("Running %d case(s) %s with %d at a time..." % (
    len(todo), "locally" if local else ("against " + url), WORKERS))
results = {}
with ThreadPoolExecutor(WORKERS) as pool:
    for tid, res in pool.map(run_one, todo):
        results[tid] = res
        print("%s  %s  decision %s  %.1f  %.1fs" % (
            tid,
            "valid" if res["valid"] else "INVALID",
            "ok" if res["decision_ok"] else "wrong",
            res["score"],
            res["seconds"],
        ))

json.dump(results, open(LAST, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
n = len(results)
invalid = sum(1 for r in results.values() if not r["valid"])
right = sum(1 for r in results.values() if r["decision_ok"])
avg = sum(r["score"] for r in results.values()) / n if n else 0
avg_sec = sum(r["seconds"] for r in results.values()) / n if n else 0
max_sec = max((r["seconds"] for r in results.values()), default=0)
print("invalid %d | decisions %d / %d | average score %.1f | seconds avg %.1f max %.1f" % (
    invalid, right, n, avg, avg_sec, max_sec))
print("Full outputs saved in results/%s.json" % run_name)
