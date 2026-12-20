"""Offline checks for Rule 4.7 conflict handling. No API calls."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agent.pipeline import decide_from_rows, rule_outcome

TEXTS = {
    "D1": "Placement Office - Final eligibility: CGPA of at least 6.5.",
    "D2": "Registrar record: CGPA 6.9.",
    "D3": "Department record: CGPA 6.7.",
    "D4": "Registrar record: CGPA 5.9.",
    "D5": "Department record: CGPA 6.1.",
    "D6": "Registrar record: CGPA 7.0.",
    "D7": "Department record: CGPA 6.0.",
    "D8": "Registrar record: CGPA 7.2.",
}
SHEET = {
    "status": "ok",
    "drive": {"company": "Nexa", "role": "Analyst"},
    "rules": [{
        "rule_id": "R1",
        "what": "CGPA",
        "check": "CGPA of at least 6.5",
        "operator": ">=",
        "value": "6.5",
        "unit": "",
        "applies_to": "all",
        "source_ids": ["D1"],
        "quote": "CGPA of at least 6.5",
    }],
}


def value(number, verdict, source_id):
    return {
        "value": number,
        "calc": None,
        "unit": "",
        "source_id": source_id,
        "also_ids": [],
        "quote": "CGPA %s" % number,
        "verdict": verdict,
    }


def answer(status, values):
    return {
        "rule_id": "R1",
        "applies": "yes",
        "replaced_by": None,
        "candidates": [{
            "student": "Riya Sen",
            "id": "21CS044",
            "status": status,
            "values": values,
            "gap_ids": [],
        }],
        "doubt_ids": [],
        "used_helper_ids": [],
        "ignored": [],
        "notes": "",
    }


def decide(inv):
    rule = SHEET["rules"][0]
    row = {
        "rule": rule,
        "answer": inv,
        "outcome": rule_outcome(inv),
        "applies": "yes",
        "replaced_by": "",
        "alt_group": None,
    }
    return decide_from_rows([row], SHEET, TEXTS)


def check(name, ok, detail):
    print(("PASS" if ok else "FAIL"), name, detail)
    return ok


def main():
    results = []

    _, decision, evidence = decide(answer("conflict", [
        value(6.9, "pass", "D2"),
        value(6.7, "pass", "D3"),
    ]))
    results.append(check(
        "a",
        decision == "eligible" and evidence == ["D1", "D3"],
        "decision=%s evidence=%s" % (decision, evidence),
    ))

    _, decision, evidence = decide(answer("conflict", [
        value(5.9, "fail", "D4"),
        value(6.1, "fail", "D5"),
    ]))
    results.append(check(
        "b",
        decision == "ineligible" and evidence[:1] == ["D1"] and len(evidence) == 2 and evidence[1] in ("D4", "D5"),
        "decision=%s evidence=%s" % (decision, evidence),
    ))

    _, decision, evidence = decide(answer("conflict", [
        value(7.0, "pass", "D6"),
        value(6.0, "fail", "D7"),
    ]))
    results.append(check(
        "c",
        decision == "insufficient_info" and evidence == ["D1", "D6", "D7"],
        "decision=%s evidence=%s" % (decision, evidence),
    ))

    _, decision, evidence = decide(answer("found", [
        value(7.2, "pass", "D8"),
    ]))
    results.append(check(
        "d",
        decision == "eligible" and evidence == ["D1", "D8"],
        "decision=%s evidence=%s" % (decision, evidence),
    ))

    if all(results):
        print("ALL PASSED")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
