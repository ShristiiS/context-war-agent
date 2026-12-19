"""Make 15 name-only copies of existing practice cases (roll numbers removed, same answers)
plus klymb's demo case CW-001. Writes tests/part8_no_roll_test_cases.json and adds them to
tests/all_test_cases.json (176 cases). Safe to run twice: it never adds the same case twice.
  python tools/make_no_roll_cases.py
"""
import json, os, re, copy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALL = os.path.join(ROOT, "tests", "all_test_cases.json")
OUT = os.path.join(ROOT, "tests", "part8_no_roll_test_cases.json")
PICK = ["1.1-E-a", "1.3-I", "1.4-N", "2.3-I", "2.7-N", "2.10-E", "3.2-N", "3.3-E", "3.5-I",
        "4.4-E", "4.8-I", "5.4-E", "5.10-I", "6.8-E-a", "7.2-I"]
R = r"\d{2}[A-Z]{1,3}\d{3,4}"

def strip(t):
    t = re.sub(r"\s*\(\s*" + R + r"\s*\)", "", t)
    t = re.sub(r"\|\s*" + R + r"\s*\|", "|", t)
    t = re.sub(r",\s*" + R + r"\b", "", t)
    t = re.sub(r"\b(?:roll(?: number| no\.?)?\s*:?\s*)?" + R + r"\b", "", t, flags=re.I)
    return re.sub(r"\s{2,}", " ", t).replace(" ,", ",").replace(" .", ".").replace("( )", "").strip()

cases = json.load(open(ALL, encoding="utf-8"))
base = [c for c in cases if not c["test_id"].endswith("-NR") and c["test_id"] != "0-DEMO"]
by_id = {c["test_id"]: c for c in base}
new = []
for i, tid in enumerate(PICK):
    c = copy.deepcopy(by_id[tid])
    c["test_id"] = tid + "-NR"
    c["input"]["case_id"] = "T-%03d" % (161 + i)
    c["input"]["question"] = strip(c["input"]["question"])
    for d in c["input"]["documents"]:
        d["text"] = strip(d["text"])
    c["why"] += " (Same case with roll numbers removed, like klymb's sample.)"
    new.append(c)
new.append({"test_id": "0-DEMO", "rule": "demo",
    "input": {"case_id": "CW-001", "question": "Does Asha qualify for the Nexa drive?", "documents": [
        {"id": "D1", "text": "Nexa drive policy (final): CGPA of at least 7.0 and zero active backlogs."},
        {"id": "D2", "text": "Nexa drive policy (draft): CGPA of at least 7.5."},
        {"id": "D3", "text": "Official transcript, Asha: CGPA 7.2."},
        {"id": "D4", "text": "Message from a senior: Nexa now needs a CGPA of 8.0."},
        {"id": "D5", "text": "Exam cell record, Asha: no active backlogs."}]},
    "expected": {"decision": "eligible", "evidence": ["D1", "D3", "D5"], "accepted_alternatives": []},
    "why": "klymb's own demo case: the final policy applies; the draft and the senior's message are ignored; Asha's 7.2 CGPA and no backlogs pass."})

json.dump(new, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
json.dump(base + new, open(ALL, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print("Wrote %d new cases. all_test_cases.json now has %d cases." % (len(new), len(base) + len(new)))