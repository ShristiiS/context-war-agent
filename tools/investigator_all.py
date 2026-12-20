"""Run the Investigator on saved Policy Agent rule sheets and score the decisions.
Reads ANTHROPIC_API_KEY and ANTHROPIC_MODEL from .env (or the terminal).
Does not call the Policy Agent. Rule sheets come from results/policy_176.json and
results/policy_threats.json.

  python tools/investigator_all.py
  python tools/investigator_all.py --file "tests/klymb_threat*_cases.json" --name inv_threats
  python tools/investigator_all.py --name inv_176
  python tools/investigator_all.py --failed --name inv_threats
  python tools/investigator_all.py R1.01 R2.01
"""
import glob, json, os, sys
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from agent.pipeline import KEY, MODEL, SKEPTIC_EFFORT, SKEPTIC_MODEL, as_list, decide_case

if not KEY or not MODEL:
    sys.exit("Set ANTHROPIC_API_KEY and ANTHROPIC_MODEL in .env first.")

OUT_DIR = os.path.join(ROOT, "results")
os.makedirs(OUT_DIR, exist_ok=True)
CASE_WORKERS = 3
SHEET_FILES = [
    os.path.join(OUT_DIR, "policy_176.json"),
    os.path.join(OUT_DIR, "policy_threats.json"),
]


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


def load_sheets():
    sheets = {}
    for path in SHEET_FILES:
        if not os.path.exists(path):
            print("Warning: saved rule sheets not found: %s" % path)
            continue
        data = json.load(open(path, encoding="utf-8"))
        for tid, row in data.items():
            if tid not in sheets and isinstance(row, dict):
                sheets[tid] = row.get("output") if isinstance(row.get("output"), dict) else row
    return sheets


args = sys.argv[1:]
run_name = "investigator_last"
file_patterns = []
USE_SKEPTIC = False
rest = []
i = 0
while i < len(args):
    if args[i] == "--name":
        if i + 1 >= len(args):
            sys.exit("Give a name after --name.")
        run_name = args[i + 1]
        i += 2
    elif args[i] == "--skeptic":
        USE_SKEPTIC = True
        i += 1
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
SHEETS = load_sheets()
LAST = os.path.join(OUT_DIR, run_name + ".json")

if "--failed" in rest:
    prev = json.load(open(LAST, encoding="utf-8")) if os.path.exists(LAST) else {}
    want = {t for t, r in prev.items() if r.get("problems") or r.get("failed")}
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
if USE_SKEPTIC:
    skeptic_path = os.path.join(ROOT, "prompts", "skeptic.txt")
    if not os.path.exists(skeptic_path):
        sys.exit("Missing prompts/skeptic.txt")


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


def rule_line(row):
    bits = []
    for cand in as_list((row["answer"] or {}).get("candidates")):
        if not isinstance(cand, dict):
            continue
        vals = []
        for item in as_list(cand.get("values")):
            if isinstance(item, dict):
                vals.append("%s/%s" % (item.get("value"), item.get("verdict")))
        bits.append("%s [%s] %s" % (cand.get("student"), cand.get("status"), ", ".join(vals) or "-"))
    notes = str((row["answer"] or {}).get("notes") or "")
    return "%s | %s | %s | %s" % (row["rule"].get("rule_id"), row["outcome"], "; ".join(bits) or "-", notes)


def run_case(case):
    tid = case["test_id"]
    sheet = SHEETS.get(tid)
    if not isinstance(sheet, dict) or "_error" in sheet:
        print("Warning: no saved rule sheet for %s; skipping." % tid)
        return tid, None
    result = decide_case(case, sheet, use_skeptic=USE_SKEPTIC)
    score = score_case(case, result["decision"], result["evidence"])
    draft_decision = result.get("draft_decision", result["decision"])
    draft_evidence = result.get("draft_evidence", result["evidence"])
    draft_score = score_case(case, draft_decision, draft_evidence)
    decision_ok = result["decision"] == case["expected"].get("decision")
    problems = list(result["problems"])
    if not decision_ok:
        problems.append("decision %s, expected %s" % (result["decision"], case["expected"].get("decision")))
    if score < 100:
        problems.append("score %.1f" % score)
    saved_rows = []
    for row in result["rule_rows"]:
        saved_rows.append({
            "rule_id": row["rule"].get("rule_id"),
            "outcome": row["outcome"],
            "answer": row["answer"],
        })
    saved = {
        "decision": result["decision"],
        "evidence": result["evidence"],
        "score": score,
        "seconds": result["seconds"],
        "decision_ok": decision_ok,
        "problems": problems,
        "failed": (not decision_ok) or score < 100 or bool(result["problems"]),
        "mismatches": result["mismatches"],
        "id_quote_problems": len(result["problems"]),
        "usage": result["usage"],
        "api_calls": result["api_calls"],
        "retries": result["retries"],
        "wait_seconds": result["wait_seconds"],
        "failed_attempts": result["failed_attempts"],
        "rules": saved_rows,
        "investigators": result["investigators"],
        "expected": case["expected"],
        "why": case.get("why") or "",
    }
    if USE_SKEPTIC:
        skeptic = result.get("skeptic") or {}
        saved["skeptic_flags"] = skeptic.get("flags") or []
        saved["redone_rules"] = skeptic.get("redone") or []
        saved["draft_decision"] = draft_decision
        saved["final_decision"] = result["decision"]
        saved["draft_score"] = draft_score
        saved["final_score"] = score
        saved["skeptic"] = skeptic
        saved["skeptic_usage"] = result.get("skeptic_usage") or {}
    return tid, saved


ready = []
for case in todo:
    sheet = SHEETS.get(case["test_id"])
    if not isinstance(sheet, dict) or "_error" in sheet:
        print("Warning: no saved rule sheet for %s; skipping." % case["test_id"])
        continue
    ready.append(case)
if not ready:
    sys.exit("No cases with saved rule sheets.")

print("Model: %s" % MODEL)
if USE_SKEPTIC:
    print("Skeptic model: %s  effort: %s" % (SKEPTIC_MODEL, SKEPTIC_EFFORT or "default"))
print("Running %d case(s) on %s with %d at a time..." % (len(ready), MODEL, CASE_WORKERS))
results = {}
with ThreadPoolExecutor(CASE_WORKERS) as ex:
    for tid, res in ex.map(run_case, ready):
        if res is None:
            continue
        results[tid] = res
        line = "%s  %s  %.1f  %.1fs  calls %d  retries %d" % (
            tid, "PASS" if res["decision_ok"] else "FAIL", res["score"], res["seconds"],
            res["api_calls"], res["retries"])
        if USE_SKEPTIC:
            line += "  flags %d  redo %d" % (
                len(res.get("skeptic_flags") or []), len(res.get("redone_rules") or []))
            if res.get("draft_decision") != res.get("final_decision"):
                line += "  CHANGED %s->%s" % (res.get("draft_decision"), res.get("final_decision"))
        print(line)

prev = json.load(open(LAST, encoding="utf-8")) if os.path.exists(LAST) else {}
prev.update(results)
json.dump(prev, open(LAST, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

print()
file_order = []
for case in ready:
    label = CASE_FILE[case["test_id"]]
    if label not in file_order:
        file_order.append(label)
for label in file_order:
    ids = [c["test_id"] for c in ready if CASE_FILE[c["test_id"]] == label and c["test_id"] in results]
    right = sum(1 for tid in ids if results[tid]["decision_ok"])
    avg = sum(results[tid]["score"] for tid in ids) / len(ids) if ids else 0
    print("%s: %d/%d decisions, average score %.1f" % (label, right, len(ids), avg))

n = len(results)
right = sum(1 for r in results.values() if r["decision_ok"])
avg_score = sum(r["score"] for r in results.values()) / n if n else 0
avg_sec = sum(r["seconds"] for r in results.values()) / n if n else 0
max_sec = max((r["seconds"] for r in results.values()), default=0)
mismatches = sum(len(r["mismatches"]) for r in results.values())
id_quote = sum(r["id_quote_problems"] for r in results.values())
tin = sum((r["usage"] or {}).get("input_tokens", 0) or 0 for r in results.values())
tout = sum((r["usage"] or {}).get("output_tokens", 0) or 0 for r in results.values())
print("DECISIONS %d / %d | average score %.1f | seconds avg %.1f max %.1f | mismatches %d | id/quote problems %d | tokens IN %d / OUT %d" % (
    right, n, avg_score, avg_sec, max_sec, mismatches, id_quote, tin, tout))
total_retries = sum(r.get("retries", 0) or 0 for r in results.values())
error_counts = {}
for r in results.values():
    for item in r.get("failed_attempts") or []:
        label = str((item or {}).get("error") or "error")
        error_counts[label] = error_counts.get(label, 0) + 1
error_text = ", ".join("%s x%d" % (label, error_counts[label]) for label in sorted(error_counts)) or "none"
print("retries %d | errors %s" % (total_retries, error_text))
if USE_SKEPTIC:
    total_flags = sum(len(r.get("skeptic_flags") or []) for r in results.values())
    total_redos = sum(len(r.get("redone_rules") or []) for r in results.values())
    changed = [r for r in results.values() if r.get("draft_decision") != r.get("final_decision")]
    wrong_to_right = 0
    right_to_wrong = 0
    for r in changed:
        expected = (r.get("expected") or {}).get("decision")
        if r.get("draft_decision") != expected and r.get("final_decision") == expected:
            wrong_to_right += 1
        elif r.get("draft_decision") == expected and r.get("final_decision") != expected:
            right_to_wrong += 1
    avg_draft = sum(r.get("draft_score", r["score"]) for r in results.values()) / n if n else 0
    avg_final = sum(r.get("final_score", r["score"]) for r in results.values()) / n if n else 0
    print("flags %d | redos %d | decisions changed %d (wrong->right %d, right->wrong %d) | draft score %.1f vs final score %.1f" % (
        total_flags, total_redos, len(changed), wrong_to_right, right_to_wrong, avg_draft, avg_final))
    skeptic_in = sum(((r.get("skeptic_usage") or {}).get("input_tokens", 0) or 0) for r in results.values())
    skeptic_out = sum(((r.get("skeptic_usage") or {}).get("output_tokens", 0) or 0) for r in results.values())
    print("Skeptic tokens IN %d / OUT %d" % (skeptic_in, skeptic_out))

for tid in [c["test_id"] for c in ready if c["test_id"] in results]:
    res = results[tid]
    if res["decision_ok"] and res["score"] >= 100:
        continue
    case = next(c for c in CASES if c["test_id"] == tid)
    print("\n%s" % tid)
    print("   expected %s %s" % (case["expected"].get("decision"), case["expected"].get("evidence")))
    print("   ours %s %s" % (res["decision"], res["evidence"]))
    print("   why: " + (case.get("why") or ""))
    for row in res["rules"]:
        print("   " + rule_line({"rule": {"rule_id": row["rule_id"]}, "outcome": row["outcome"], "answer": row["answer"]}))
print("\nFull outputs saved in results/%s.json" % run_name)
