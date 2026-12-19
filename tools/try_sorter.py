"""Try the Sorter prompt on a few practice cases. Makes one OpenAI call per case.
Usage (PowerShell, from the repo folder):
  $env:OPENAI_API_KEY = "your key"      # only for this terminal window, never saved
  $env:OPENAI_MODEL = "model name from your OpenAI dashboard"
  python tools/try_sorter.py 1.1-E-a 4.6-I 5.12-I 7.4-N
"""
import json, os, sys, urllib.request, urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
env_path = os.path.join(ROOT, ".env")
if os.path.exists(env_path):
    for line in open(env_path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))
KEY = os.environ.get("OPENAI_API_KEY")
MODEL = os.environ.get("OPENAI_MODEL")
if not KEY or not MODEL:
    sys.exit("Set OPENAI_API_KEY and OPENAI_MODEL first (see the top of this file).")
ids = sys.argv[1:]
if not ids:
    sys.exit("Give one or more test ids, e.g. python tools/try_sorter.py 1.1-E-a 4.6-I")

prompt = open(os.path.join(ROOT, "prompts", "sorter.txt"), encoding="utf-8").read()
cases = {c["test_id"]: c for c in json.load(open(os.path.join(ROOT, "tests", "all_test_cases.json"), encoding="utf-8"))}

def call(case_input):
    body = {"model": MODEL, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": prompt},
                         {"role": "user", "content": json.dumps({"question": case_input["question"],
                                                                 "documents": case_input["documents"]}, ensure_ascii=False)}]}
    req = urllib.request.Request("https://api.openai.com/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit("OpenAI error %s: %s" % (e.code, e.read().decode()[:500]))
    u = data.get("usage", {})
    return json.loads(data["choices"][0]["message"]["content"]), u

for tid in ids:
    c = cases.get(tid)
    if not c:
        print("\n!! unknown test id:", tid); continue
    inp, exp = c["input"], c["expected"]
    print("\n" + "=" * 100)
    print(tid, "|", inp["question"])
    print("Expected:", exp["decision"], exp["evidence"], "|", c["why"])
    out, usage = call(inp)
    print("Sorter read the question as:", json.dumps(out.get("question", {}), ensure_ascii=False))
    texts = {d["id"]: d["text"] for d in inp["documents"]}
    seen = set()
    print("%-4s %-16s %-13s %-9s %-6s %-5s %s" % ("ID", "LABEL", "POLICY_TYPE", "ROLL", "REPL", "QUOTE", "DOCUMENT"))
    for d in out.get("documents", []):
        did = str(d.get("id", "")); seen.add(did)
        q = (d.get("quote") or "").strip()
        ok = "ok" if did in texts and q and q in texts[did] else ("BAD" if did in texts else "NO-ID")
        print("%-4s %-16s %-13s %-9s %-6s %-5s %s" % (did, d.get("label", ""), d.get("policy_type", "") or "",
              d.get("about_roll", "") or "", d.get("replaces", "") or "", ok, texts.get(did, "")[:70]))
    missing = [i for i in texts if i not in seen]
    if missing:
        print("!! documents the Sorter skipped:", ", ".join(missing))
    print("tokens:", usage.get("prompt_tokens"), "in /", usage.get("completion_tokens"), "out")