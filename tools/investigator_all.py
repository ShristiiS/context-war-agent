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
import ast, glob, json, os, re, sys, time, urllib.request, urllib.error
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
SKEPTIC_MODEL = (os.environ.get("SKEPTIC_MODEL") or "").strip() or MODEL
SKEPTIC_EFFORT = (os.environ.get("SKEPTIC_EFFORT") or "").strip()

PROMPT = open(os.path.join(ROOT, "prompts", "investigator.txt"), encoding="utf-8").read()
OUT_DIR = os.path.join(ROOT, "results")
os.makedirs(OUT_DIR, exist_ok=True)
CASE_WORKERS = 3
RETRY_STATUS = (429, 500, 502, 503, 529)
SHEET_FILES = [
    os.path.join(OUT_DIR, "policy_176.json"),
    os.path.join(OUT_DIR, "policy_threats.json"),
]
STATUS_DECISION = {
    "no_policy": "insufficient_info",
    "draft_only": "insufficient_info",
    "old_policy_only": "insufficient_info",
    "cancelled": "ineligible",
}
CALC_OK = re.compile(r"^[0-9.+\-*/() ]+$")
NUM_OPS = {">=", ">", "<=", "<", "=", "==", "!="}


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
SKEPTIC_PROMPT = ""
if USE_SKEPTIC:
    skeptic_path = os.path.join(ROOT, "prompts", "skeptic.txt")
    if not os.path.exists(skeptic_path):
        sys.exit("Missing prompts/skeptic.txt")
    SKEPTIC_PROMPT = open(skeptic_path, encoding="utf-8").read()


def collapse(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def norm_quote(text):
    return collapse(text).lower()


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


def call(system, user_content):
    body = {
        "model": MODEL,
        "max_tokens": 4000,
        "system": system,
        "messages": [{"role": "user", "content": user_content}],
    }
    usage = {}
    last_error = "unknown error"
    raw = ""
    stats = {"calls": 1, "retries": 0, "wait_seconds": 0.0, "failed": []}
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
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.load(r)
            usage = data.get("usage") or {}
            raw = extract_text(data)
            return parse_model_json(raw), usage, raw, stats
        except urllib.error.HTTPError as e:
            last_error = "HTTP %s: %s" % (e.code, e.read().decode()[:300])
            label = str(e.code)
            if e.code in RETRY_STATUS and attempt < 3:
                wait = 5 * (attempt + 1)
                stats["failed"].append({"error": label, "wait_seconds": wait})
                stats["retries"] += 1
                stats["wait_seconds"] += wait
                time.sleep(wait)
                continue
            stats["failed"].append({"error": label, "wait_seconds": 0})
            return {"_error": last_error}, usage, raw, stats
        except Exception as e:
            last_error = str(e)
            label = last_error
            if attempt < 3:
                wait = 5 * (attempt + 1)
                stats["failed"].append({"error": label, "wait_seconds": wait})
                stats["retries"] += 1
                stats["wait_seconds"] += wait
                time.sleep(wait)
                continue
            stats["failed"].append({"error": label, "wait_seconds": 0})
            return {"_error": last_error}, usage, raw, stats
    return {"_error": last_error}, usage, raw, stats


def skeptic_call(system, user_content):
    body = {
        "model": SKEPTIC_MODEL,
        "max_tokens": 16000 if SKEPTIC_EFFORT else 4000,
        "system": system,
        "messages": [{"role": "user", "content": user_content}],
    }
    if SKEPTIC_EFFORT:
        body["thinking"] = {"type": "adaptive"}
        body["output_config"] = {"effort": SKEPTIC_EFFORT}
    usage = {}
    last_error = "unknown error"
    raw = ""
    stats = {"calls": 1, "retries": 0, "wait_seconds": 0.0, "failed": []}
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
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.load(r)
            usage = data.get("usage") or {}
            raw = extract_text(data)
            return parse_model_json(raw), usage, raw, stats
        except urllib.error.HTTPError as e:
            last_error = "HTTP %s: %s" % (e.code, e.read().decode()[:300])
            label = str(e.code)
            if e.code in RETRY_STATUS and attempt < 3:
                wait = 5 * (attempt + 1)
                stats["failed"].append({"error": label, "wait_seconds": wait})
                stats["retries"] += 1
                stats["wait_seconds"] += wait
                time.sleep(wait)
                continue
            stats["failed"].append({"error": label, "wait_seconds": 0})
            return {"_error": last_error}, usage, raw, stats
        except Exception as e:
            last_error = str(e)
            label = last_error
            if attempt < 3:
                wait = 5 * (attempt + 1)
                stats["failed"].append({"error": label, "wait_seconds": wait})
                stats["retries"] += 1
                stats["wait_seconds"] += wait
                time.sleep(wait)
                continue
            stats["failed"].append({"error": label, "wait_seconds": 0})
            return {"_error": last_error}, usage, raw, stats
    return {"_error": last_error}, usage, raw, stats


def as_list(value):
    if isinstance(value, list):
        return value
    if value in (None, ""):
        return []
    return [value]


def parse_number(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"-?\d+,\d+", text):
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def safe_calc(expr):
    text = str(expr or "").strip()
    if not text or not CALC_OK.fullmatch(text):
        return None
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError:
        return None
    allowed = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant, ast.Add, ast.Sub,
               ast.Mult, ast.Div, ast.USub, ast.UAdd, ast.Load)
    for node in ast.walk(tree):
        if not isinstance(node, allowed):
            return None
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
            return None
    try:
        result = eval(compile(tree, "<calc>", "eval"), {"__builtins__": {}}, {})
    except Exception:
        return None
    if isinstance(result, bool) or not isinstance(result, (int, float)):
        return None
    return float(result)


def compare(op, left, right):
    if op == ">=":
        return left >= right
    if op == ">":
        return left > right
    if op == "<=":
        return left <= right
    if op == "<":
        return left < right
    if op in ("=", "=="):
        return left == right
    if op == "!=":
        return left != right
    return None


def known_id(did, texts):
    return did not in (None, "") and str(did) in texts


def drop_unknown(answer, texts, problems):
    if not isinstance(answer, dict):
        return answer
    for cand in as_list(answer.get("candidates")):
        if not isinstance(cand, dict):
            continue
        kept_values = []
        for item in as_list(cand.get("values")):
            if not isinstance(item, dict):
                continue
            sid = item.get("source_id")
            if sid not in (None, "") and not known_id(sid, texts):
                problems.append("unknown id %s" % sid)
                continue
            kept_also = []
            for aid in as_list(item.get("also_ids")):
                if known_id(aid, texts):
                    kept_also.append(str(aid))
                elif aid not in (None, ""):
                    problems.append("unknown id %s" % aid)
            item["also_ids"] = kept_also
            kept_values.append(item)
        cand["values"] = kept_values
        kept_gaps = []
        for gid in as_list(cand.get("gap_ids")):
            if known_id(gid, texts):
                kept_gaps.append(str(gid))
            elif gid not in (None, ""):
                problems.append("unknown id %s" % gid)
        cand["gap_ids"] = kept_gaps
    for key in ("doubt_ids", "used_helper_ids"):
        kept = []
        for did in as_list(answer.get(key)):
            if known_id(did, texts):
                kept.append(str(did))
            elif did not in (None, ""):
                problems.append("unknown id %s" % did)
        answer[key] = kept
    kept_ignored = []
    for item in as_list(answer.get("ignored")):
        if not isinstance(item, dict):
            continue
        did = item.get("id")
        if did in (None, "") or known_id(did, texts):
            kept_ignored.append(item)
        else:
            problems.append("unknown id %s" % did)
    answer["ignored"] = kept_ignored
    return answer


def check_quotes(answer, texts, problems):
    for cand in as_list(answer.get("candidates")):
        if not isinstance(cand, dict):
            continue
        for item in as_list(cand.get("values")):
            if not isinstance(item, dict):
                continue
            sid = str(item.get("source_id") or "")
            quote = item.get("quote") or ""
            if sid not in texts or not quote or norm_quote(quote) not in norm_quote(texts[sid]):
                problems.append("quote not found | quote: %s | text: %s" % (
                    quote, collapse(texts.get(sid, ""))[:120]))


def apply_code_verdicts(answer, rule, mismatches):
    op = str(rule.get("operator") or "").strip()
    rule_num = parse_number(rule.get("value"))
    numeric = op in NUM_OPS and rule_num is not None
    for cand in as_list(answer.get("candidates")):
        if not isinstance(cand, dict):
            continue
        for item in as_list(cand.get("values")):
            if not isinstance(item, dict):
                continue
            calc = item.get("calc")
            number = None
            if calc not in (None, "", "null"):
                number = safe_calc(calc)
            elif parse_number(item.get("value")) is not None:
                number = parse_number(item.get("value"))
            item["_number"] = number
            if numeric and number is not None:
                code_verdict = "pass" if compare(op, number, rule_num) else "fail"
                ai_verdict = str(item.get("verdict") or "")
                if ai_verdict != code_verdict:
                    mismatches.append("%s AI %s code %s" % (rule.get("rule_id"), ai_verdict, code_verdict))
                item["verdict"] = code_verdict


def candidate_outcome(cand):
    status = str(cand.get("status") or "")
    verdicts = [str(v.get("verdict") or "") for v in as_list(cand.get("values")) if isinstance(v, dict)]
    if status in ("pending", "missing"):
        return "missing"
    if not verdicts or any(v == "unknown" or v == "" for v in verdicts):
        return "unclear"
    if status == "conflict" and len(set(verdicts)) == 1 and verdicts[0] in ("pass", "fail"):
        return verdicts[0]
    if "pass" in verdicts and "fail" in verdicts:
        return "conflict"
    if all(v == "pass" for v in verdicts):
        return "pass"
    if all(v == "fail" for v in verdicts):
        return "fail"
    return "unclear"


def rule_outcome(answer):
    if not isinstance(answer, dict) or "_error" in answer:
        return "unclear"
    outcomes = []
    for cand in as_list(answer.get("candidates")):
        if isinstance(cand, dict):
            outcomes.append(candidate_outcome(cand))
    if not outcomes:
        outcome = "missing"
    elif len(outcomes) == 1:
        outcome = outcomes[0]
    elif len(set(outcomes)) == 1 and outcomes[0] in ("pass", "fail"):
        outcome = outcomes[0]
    elif len(set(outcomes)) == 1:
        outcome = outcomes[0]
    else:
        outcome = "ambiguous"
    if as_list(answer.get("doubt_ids")):
        return "doubt"
    return outcome


def unique_ids(ids, texts):
    seen = []
    for did in ids:
        did = str(did)
        if did in texts and did not in seen:
            seen.append(did)
    return seen


def rule_source_ids(rule):
    return [str(x) for x in as_list(rule.get("source_ids")) if x not in (None, "")]


def first_number(text):
    match = re.search(r"-?\d+(?:[.,]\d+)?", str(text or ""))
    if not match:
        return None
    return match.group(0).replace(",", ".")


def parse_limit(text, fallback_op="", fallback_unit=""):
    low = str(text or "").lower()
    num = first_number(text)
    op = str(fallback_op or "")
    if any(x in low for x in ("at least", "or more", "or higher", "minimum", "not less")):
        op = ">="
    elif any(x in low for x in ("more than", "above", "exceed", "greater than")):
        op = ">"
    elif any(x in low for x in ("at most", "or less", "maximum", "not more", "or lower")):
        op = "<="
    elif any(x in low for x in ("less than", "below", "under", "fewer")):
        op = "<"
    elif not op:
        op = ">="
    unit = str(fallback_unit or "")
    if "%" in str(text or "") and not unit:
        unit = "%"
    return op, num, unit


def conflict_sources(conflict):
    ids = []
    for item in as_list((conflict or {}).get("values")):
        if isinstance(item, dict) and item.get("source_id") not in (None, ""):
            ids.append(str(item.get("source_id")))
    return ids


def is_policy_conflict(conflict):
    what = collapse((conflict or {}).get("what")).lower()
    values = []
    for item in as_list((conflict or {}).get("values")):
        if isinstance(item, dict):
            values.append(collapse(item.get("value")).lower())
    blob = what + " " + " ".join(values)
    hints = ("minimum", "at least", "or more", "or higher", "at most", "maximum",
             "required", "must be", "not less", "not more")
    if any(h in blob for h in hints):
        return True
    if "student" in what or "record" in what:
        return False
    def plain(value):
        text = value.replace("%", "").replace("cgpa", "").strip()
        return parse_number(text) is not None
    if values and all(plain(v) for v in values):
        return False
    return False


def find_rule_for_conflict(conflict, rules):
    cwhat = collapse((conflict or {}).get("what")).lower()
    sources = set(conflict_sources(conflict))
    for rule in rules:
        rwhat = collapse(rule.get("what")).lower()
        check = collapse(rule.get("check")).lower()
        if rwhat and rwhat in cwhat:
            return rule
        if "conflict" in check and sources & set(rule_source_ids(rule)):
            return rule
        if not collapse(rule.get("value")) and sources & set(rule_source_ids(rule)):
            token = (rwhat.split() or [""])[0]
            if token and token in cwhat:
                return rule
    return None


def make_conflict_rule(template, conflict, item, index, slot):
    text = collapse((item or {}).get("value"))
    sid = str((item or {}).get("source_id") or "")
    if template:
        rule = dict(template)
        op, num, unit = parse_limit(text, rule.get("operator"), rule.get("unit"))
    else:
        rule = {
            "rule_id": "C%d" % (index + 1),
            "what": collapse((conflict or {}).get("what")) or "conflict rule",
            "applies_to": "all",
        }
        op, num, unit = parse_limit(text)
    rule["check"] = text or rule.get("check") or ""
    rule["operator"] = op
    if num is not None:
        rule["value"] = num
    elif text:
        rule["value"] = text
    if unit:
        rule["unit"] = unit
    rule["source_ids"] = [sid] if sid else []
    rule["quote"] = text or rule.get("quote") or ""
    rule["_call_key"] = "%s#%s" % (rule.get("rule_id") or "C", sid or slot)
    rule["_alt_group"] = "conflict-%d" % index
    return rule


def public_rule(rule):
    return {k: v for k, v in (rule or {}).items() if not str(k).startswith("_")}


def applies_of(answer):
    value = str((answer or {}).get("applies") or "yes").strip().lower()
    if value in ("yes", "no", "unknown"):
        return value
    return "yes"


def requirement_key(rule):
    what = collapse((rule or {}).get("what")).lower()
    what = re.sub(r"\([^)]*waiver[^)]*\)", "", what)
    what = collapse(what.replace("waiver", ""))
    unit = collapse((rule or {}).get("unit")).lower()
    return (what, unit)


def same_requirement(left, right):
    return requirement_key(left) == requirement_key(right)


def limit_ease(rule):
    num = parse_number((rule or {}).get("value"))
    if num is None:
        num = parse_number(first_number((rule or {}).get("value")))
    op = str((rule or {}).get("operator") or "")
    if num is None:
        return (1, 0.0)
    if op in (">=", ">"):
        return (0, num)
    if op in ("<=", "<"):
        return (0, -num)
    return (0, 0.0)


def is_waiver_rule(rule):
    blob = " ".join([
        str((rule or {}).get("what") or ""),
        str((rule or {}).get("check") or ""),
        str((rule or {}).get("applies_to") or ""),
        str((rule or {}).get("quote") or ""),
    ]).lower()
    return any(word in blob for word in ("waiver", "relax", "exception"))


def value_number(item):
    if not isinstance(item, dict):
        return None
    if item.get("_number") is not None:
        return item.get("_number")
    return parse_number(item.get("value"))


def closest_value(items, rule):
    if not items:
        return None
    limit = parse_number((rule or {}).get("value"))
    if limit is None:
        limit = parse_number(first_number((rule or {}).get("value")))
    if limit is None:
        return items[0]
    best = items[0]
    best_dist = None
    for item in items:
        num = value_number(item)
        if num is None:
            continue
        dist = abs(num - limit)
        if best_dist is None or dist < best_dist:
            best = item
            best_dist = dist
    return best


def chosen_values(answer, rule, verdict=None):
    chosen = []
    for cand in as_list((answer or {}).get("candidates")):
        if not isinstance(cand, dict):
            continue
        values = [v for v in as_list(cand.get("values")) if isinstance(v, dict)]
        if verdict is not None:
            values = [v for v in values if str(v.get("verdict") or "") == verdict]
        groups = {}
        order = []
        for item in values:
            key = str(item.get("verdict") or "")
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(item)
        for key in order:
            group = groups[key]
            if len(group) == 1:
                chosen.append(group[0])
            else:
                picked = closest_value(group, rule)
                if picked is not None:
                    chosen.append(picked)
    return chosen


def value_cite_ids(item, include_also=True):
    ids = []
    if isinstance(item, dict) and item.get("source_id") not in (None, ""):
        ids.append(str(item.get("source_id")))
        if include_also:
            for aid in as_list(item.get("also_ids")):
                if aid not in (None, ""):
                    ids.append(str(aid))
    return ids


def gap_ids(answer):
    ids = []
    for cand in as_list((answer or {}).get("candidates")):
        if isinstance(cand, dict):
            ids.extend(str(x) for x in as_list(cand.get("gap_ids")) if x not in (None, ""))
    return ids


def helper_ids(answer):
    return [str(x) for x in as_list((answer or {}).get("used_helper_ids")) if x not in (None, "")]


def doubt_ids(answer):
    return [str(x) for x in as_list((answer or {}).get("doubt_ids")) if x not in (None, "")]


def split_rule_sources(rules):
    policy, waivers = [], []
    for rule in rules:
        ids = rule_source_ids(rule)
        if is_waiver_rule(rule):
            waivers.extend(ids)
        else:
            policy.extend(ids)
    return policy, waivers


def row_evidence_parts(row):
    members = row.get("members") or [row]
    outcome = row.get("outcome")
    if row.get("kind") == "alternatives":
        if outcome == "fail":
            easy = min(members, key=lambda m: limit_ease(m.get("rule") or {}))
            policy, waivers = split_rule_sources([easy.get("rule") or {}])
            records = []
            for item in chosen_values(easy.get("answer"), easy.get("rule"), "fail"):
                records.extend(value_cite_ids(item, include_also=False))
            records.extend(helper_ids(easy.get("answer")))
            return policy, waivers, records
        policy, waivers = split_rule_sources([m.get("rule") or {} for m in members])
        records = []
        mid = list(waivers)
        for member in members:
            answer = member.get("answer")
            rule = member.get("rule")
            if member.get("outcome") in ("missing",):
                records.extend(gap_ids(answer))
                continue
            want = "pass" if outcome == "pass" else None
            for item in chosen_values(answer, rule, want):
                records.extend(value_cite_ids(item))
            if outcome != "pass":
                records.extend(gap_ids(answer))
                mid.extend(doubt_ids(answer))
            records.extend(helper_ids(answer))
        return policy, mid, records

    rule = row.get("rule") or {}
    answer = row.get("answer")
    policy, waivers = split_rule_sources([rule])
    if outcome == "missing":
        return policy, waivers, gap_ids(answer)
    if outcome == "fail":
        records = []
        for item in chosen_values(answer, rule, "fail"):
            records.extend(value_cite_ids(item, include_also=False))
        records.extend(helper_ids(answer))
        return policy, waivers, records
    if outcome == "pass":
        records = []
        for item in chosen_values(answer, rule, "pass"):
            records.extend(value_cite_ids(item))
        records.extend(helper_ids(answer))
        return policy, waivers, records
    records = list(gap_ids(answer))
    for item in chosen_values(answer, rule):
        records.extend(value_cite_ids(item))
    records.extend(helper_ids(answer))
    return policy, waivers + doubt_ids(answer), records


def order_evidence(policy, mid, records, texts):
    ordered = unique_ids(policy, texts)
    for did in unique_ids(mid, texts):
        if did not in ordered:
            ordered.append(did)
    for did in unique_ids(records, texts):
        if did not in ordered:
            ordered.append(did)
    return ordered


def row_evidence(row, texts):
    policy, mid, records = row_evidence_parts(row)
    return order_evidence(policy, mid, records, texts)


def smallest_row(rows, texts):
    best = None
    best_size = None
    for row in rows:
        size = len(row_evidence(row, texts))
        if best is None or size < best_size:
            best = row
            best_size = size
    return best


def combine_alternatives(members):
    outcomes = [m.get("outcome") for m in members]
    if outcomes and all(o == "pass" for o in outcomes):
        outcome = "pass"
    elif outcomes and all(o == "fail" for o in outcomes):
        outcome = "fail"
    else:
        outcome = "mixed"
    first = members[0]
    return {
        "rule": first.get("rule"),
        "answer": first.get("answer"),
        "outcome": outcome,
        "kind": "alternatives",
        "members": members,
        "applies": "unknown",
    }


def effective_rows(rule_rows):
    active = [row for row in rule_rows if row.get("applies") != "no"]
    used = set()
    combined = []
    groups = {}
    order = []
    for row in active:
        group = row.get("alt_group")
        if group:
            if group not in groups:
                groups[group] = []
                order.append(("alt", group))
            groups[group].append(row)
            used.add(id(row))
    unknown = [row for row in active if id(row) not in used and row.get("applies") == "unknown"]
    unknown_groups = []
    for row in unknown:
        placed = False
        for group in unknown_groups:
            if same_requirement(row.get("rule"), group[0].get("rule")):
                group.append(row)
                placed = True
                break
        if not placed:
            unknown_groups.append([row])
        used.add(id(row))
    for kind, group in order:
        members = groups[group]
        if len(members) == 1:
            combined.append(members[0])
        else:
            combined.append(combine_alternatives(members))
    for group in unknown_groups:
        if len(group) == 1:
            combined.append(group[0])
        else:
            combined.append(combine_alternatives(group))
    for row in active:
        if id(row) not in used:
            combined.append(row)
    return combined


def cited_rules_of(row):
    if not row:
        return []
    if row.get("kind") == "alternatives":
        members = row.get("members") or []
        if row.get("outcome") == "fail" and members:
            easy = min(members, key=lambda m: limit_ease(m.get("rule") or {}))
            return [easy.get("rule") or {}]
        return [m.get("rule") or {} for m in members]
    return [row.get("rule") or {}]


def replaced_by_of(answer):
    value = (answer or {}).get("replaced_by")
    if value in (None, "", "null"):
        return ""
    return str(value).strip()


def add_replaced_sources(evidence, cited_rules, all_rows, texts):
    evidence = list(evidence or [])
    cited = {}
    for rule in cited_rules:
        rid = str((rule or {}).get("rule_id") or "")
        if rid and rid not in cited:
            cited[rid] = rule
    extras = {}
    for row in all_rows or []:
        if row.get("applies") != "no":
            continue
        target = replaced_by_of(row.get("answer"))
        if not target or target not in cited:
            continue
        extras.setdefault(target, [])
        for sid in rule_source_ids(row.get("rule") or {}):
            if sid not in extras[target]:
                extras[target].append(sid)
    for target, skipped_ids in extras.items():
        sources = [sid for sid in rule_source_ids(cited[target]) if sid in evidence]
        if not sources:
            continue
        for sid in skipped_ids:
            while sid in evidence:
                evidence.remove(sid)
        sources = [sid for sid in rule_source_ids(cited[target]) if sid in evidence]
        if not sources:
            continue
        insert_at = max(evidence.index(sid) for sid in sources) + 1
        for sid in skipped_ids:
            if sid in texts and sid not in evidence:
                evidence.insert(insert_at, sid)
                insert_at += 1
    return evidence


def build_evidence(decision, sheet, rule_rows, texts, all_rows=None):
    rows = [row for row in rule_rows if row.get("outcome") != "skipped"]
    cited = []
    if decision == "eligible":
        policy, mid, records = [], [], []
        for row in rows:
            p, m, r = row_evidence_parts(row)
            policy.extend(p)
            mid.extend(m)
            records.extend(r)
            cited.extend(cited_rules_of(row))
        evidence = order_evidence(policy, mid, records, texts)
    elif decision == "ineligible":
        fails = [row for row in rows if row.get("outcome") == "fail"]
        row = smallest_row(fails, texts)
        if row:
            evidence = row_evidence(row, texts)
            cited = cited_rules_of(row)
        else:
            evidence = unique_ids(as_list(sheet.get("status_source_ids")), texts)
    else:
        bad = [row for row in rows if row.get("outcome") != "pass"]
        row = smallest_row(bad, texts)
        if row:
            evidence = row_evidence(row, texts)
            cited = cited_rules_of(row)
        else:
            ids = [str(x) for x in as_list(sheet.get("status_source_ids"))]
            for conflict in as_list(sheet.get("conflicts")):
                if isinstance(conflict, dict):
                    ids.extend(conflict_sources(conflict))
            evidence = unique_ids(ids, texts)
    evidence = add_replaced_sources(evidence, cited, all_rows if all_rows is not None else rule_rows, texts)
    return evidence[:5]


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


def user_message(question, sheet, rule, helpers, documents):
    lines = [
        "Question: " + question,
        "",
        "Rule sheet:",
        json.dumps({
            "rules": sheet.get("rules") or [],
            "helpers": sheet.get("helpers") or [],
            "conflicts": sheet.get("conflicts") or [],
        }, ensure_ascii=False),
        "",
        "Check ONLY rule: %s" % (rule.get("rule_id") or ""),
        json.dumps(public_rule(rule), ensure_ascii=False),
        "",
        "Helpers:",
        json.dumps(helpers, ensure_ascii=False),
        "",
        "Documents:",
    ]
    for doc in documents:
        lines.append("%s: %s" % (doc.get("id"), doc.get("text")))
    return "\n".join(lines)


def investigate_rule(case, sheet, rule, helpers, extra_line=None):
    content = user_message(case["input"]["question"], sheet, rule, helpers, case["input"]["documents"])
    if extra_line:
        content = content + "\n" + extra_line
    parsed, usage, raw, stats = call(PROMPT, content)
    return rule.get("_call_key") or rule.get("rule_id"), parsed, usage, raw, stats


def add_stats(totals, usage, stats):
    totals["usage_in"] += (usage or {}).get("input_tokens", 0) or 0
    totals["usage_out"] += (usage or {}).get("output_tokens", 0) or 0
    totals["api_calls"] += (stats or {}).get("calls", 0) or 0
    totals["retries"] += (stats or {}).get("retries", 0) or 0
    totals["wait_seconds"] += (stats or {}).get("wait_seconds", 0) or 0
    totals["failed_attempts"].extend((stats or {}).get("failed") or [])


def answer_without_ignored(answer):
    if not isinstance(answer, dict):
        return answer
    cleaned = dict(answer)
    cleaned.pop("ignored", None)
    return cleaned


def sheet_rule_ids(sheet):
    ids = set()
    for rule in as_list((sheet or {}).get("rules")):
        if isinstance(rule, dict) and rule.get("rule_id") not in (None, ""):
            ids.add(str(rule.get("rule_id")))
    return ids


def clean_flags(parsed, sheet, texts):
    flags = []
    known_rules = sheet_rule_ids(sheet)
    if not isinstance(parsed, dict):
        return flags
    for item in as_list(parsed.get("flags")):
        if not isinstance(item, dict):
            continue
        rid = str(item.get("rule_id") or "")
        if rid not in known_rules:
            continue
        docs = []
        for did in as_list(item.get("doc_ids")):
            if known_id(did, texts):
                docs.append(str(did))
        flags.append({
            "rule_id": rid,
            "problem": str(item.get("problem") or ""),
            "doc_ids": docs,
        })
    return flags


def deciding_policy_ids(decision, decided, texts):
    rows = [row for row in decided if row.get("outcome") != "skipped"]
    ids = []
    if decision == "eligible":
        for row in rows:
            for rule in cited_rules_of(row):
                ids.extend(rule_source_ids(rule))
    elif decision == "ineligible":
        fails = [row for row in rows if row.get("outcome") == "fail"]
        row = smallest_row(fails, texts)
        if row:
            for rule in cited_rules_of(row):
                ids.extend(rule_source_ids(rule))
    else:
        bad = [row for row in rows if row.get("outcome") != "pass"]
        row = smallest_row(bad, texts)
        if row:
            for rule in cited_rules_of(row):
                ids.extend(rule_source_ids(rule))
    return ids


def finalize_evidence(evidence, sheet, decision, decided, texts, documents):
    evidence = list(evidence or [])
    status = str((sheet or {}).get("status") or "")
    if status == "ok":
        rule_sources = []
        for rule in as_list(sheet.get("rules")):
            if isinstance(rule, dict):
                rule_sources.extend(rule_source_ids(rule))
        if not any(sid in evidence for sid in rule_sources):
            evidence = deciding_policy_ids(decision, decided or [], texts) + evidence
    evidence = unique_ids(evidence, texts)[:5]
    if not evidence:
        rules = [r for r in as_list((sheet or {}).get("rules")) if isinstance(r, dict)]
        if rules:
            evidence = unique_ids(rule_source_ids(rules[0]), texts)[:5]
        if not evidence and documents:
            first = documents[0].get("id")
            if first not in (None, ""):
                evidence = [str(first)]
    return evidence


def skeptic_message(case, sheet, investigators, decision, evidence):
    lines = [
        "Question: " + case["input"]["question"],
        "",
        "Documents:",
    ]
    for doc in case["input"]["documents"]:
        lines.append("%s: %s" % (doc.get("id"), doc.get("text")))
    lines.extend([
        "",
        "Rule sheet:",
        json.dumps({
            "rules": sheet.get("rules") or [],
            "helpers": sheet.get("helpers") or [],
            "conflicts": sheet.get("conflicts") or [],
            "status": sheet.get("status"),
            "status_source_ids": sheet.get("status_source_ids") or [],
        }, ensure_ascii=False),
        "",
        "Investigator answers:",
    ])
    for rid, item in investigators.items():
        parsed = (item or {}).get("parsed")
        lines.append("%s: %s" % (rid, json.dumps(answer_without_ignored(parsed), ensure_ascii=False)))
    lines.extend([
        "",
        "Draft decision: %s" % decision,
        "Draft evidence: %s" % json.dumps(evidence, ensure_ascii=False),
    ])
    return "\n".join(lines)


def rows_from_answers(work, answers, sheet, texts, problems, mismatches):
    investigators = {}
    rule_rows = []
    for rule in work:
        rid = str(rule.get("_call_key") or rule.get("rule_id") or "")
        parsed, usage, raw, stats = answers.get(rid, ({"_error": "missing investigator answer"}, {}, "", {}))
        investigators[rid] = {"raw": raw, "parsed": parsed, "usage": usage, "api": stats}
        if not isinstance(parsed, dict) or "_error" in parsed:
            problems.append("investigator failed for %s: %s" % (rid, (parsed or {}).get("_error")))
            answer = {"candidates": [], "doubt_ids": [], "used_helper_ids": [], "notes": "call failed"}
        else:
            answer = drop_unknown(parsed, texts, problems)
            check_quotes(answer, texts, problems)
            apply_code_verdicts(answer, rule, mismatches)
        applies = applies_of(answer)
        outcome = "skipped" if applies == "no" else rule_outcome(answer)
        rule_rows.append({
            "rule": rule,
            "answer": answer,
            "outcome": outcome,
            "applies": applies,
            "replaced_by": replaced_by_of(answer),
            "alt_group": rule.get("_alt_group"),
        })
    decided = effective_rows(rule_rows)
    if any(row["outcome"] == "fail" for row in decided):
        decision = "ineligible"
    elif any(row["outcome"] != "pass" for row in decided):
        decision = "insufficient_info"
    else:
        decision = "eligible"
    evidence = build_evidence(decision, sheet, decided, texts, rule_rows)
    return investigators, rule_rows, decided, decision, evidence


def decide_case(case, sheet):
    texts = {d["id"]: d["text"] for d in case["input"]["documents"]}
    status = str(sheet.get("status") or "")
    conflicts = [c for c in as_list(sheet.get("conflicts")) if c]
    problems = []
    mismatches = []
    rule_rows = []
    investigators = {}
    usage_in = 0
    usage_out = 0
    started = time.time()

    documents = case["input"]["documents"]
    skeptic_info = {
        "flags": [],
        "redone": [],
        "draft_decision": None,
        "raw": "",
        "parsed": None,
    }

    if status != "ok":
        decision = STATUS_DECISION.get(status, "insufficient_info")
        evidence = unique_ids(as_list(sheet.get("status_source_ids")), texts)[:5]
        evidence = finalize_evidence(evidence, sheet, decision, [], texts, documents)
        skeptic_info["draft_decision"] = decision
        usage_in = 0
        usage_out = 0
        api_calls = 0
        retries = 0
        wait_seconds = 0.0
        failed_attempts = []
        if USE_SKEPTIC:
            parsed, usage, raw, stats = skeptic_call(SKEPTIC_PROMPT, skeptic_message(
                case, sheet, {}, decision, evidence))
            skeptic_info["raw"] = raw
            skeptic_info["parsed"] = parsed
            skeptic_info["flags"] = clean_flags(parsed, sheet, texts)
            usage_in = (usage or {}).get("input_tokens", 0) or 0
            usage_out = (usage or {}).get("output_tokens", 0) or 0
            api_calls = (stats or {}).get("calls", 0) or 0
            retries = (stats or {}).get("retries", 0) or 0
            wait_seconds = (stats or {}).get("wait_seconds", 0) or 0
            failed_attempts = list((stats or {}).get("failed") or [])
        return {
            "decision": decision,
            "evidence": evidence,
            "rule_rows": [],
            "investigators": {},
            "problems": problems,
            "mismatches": mismatches,
            "usage": {"input_tokens": usage_in, "output_tokens": usage_out},
            "seconds": time.time() - started,
            "api_calls": api_calls,
            "retries": retries,
            "wait_seconds": wait_seconds,
            "failed_attempts": failed_attempts,
            "skeptic": skeptic_info,
            "skeptic_usage": {"input_tokens": usage_in, "output_tokens": usage_out} if USE_SKEPTIC else {},
            "draft_decision": decision,
            "draft_evidence": evidence,
        }

    rules = [r for r in as_list(sheet.get("rules")) if isinstance(r, dict)]
    helpers = sheet.get("helpers") or []
    work = []
    used_rules = set()
    policy_index = 0
    for conflict in conflicts:
        if not isinstance(conflict, dict) or not is_policy_conflict(conflict):
            continue
        template = find_rule_for_conflict(conflict, rules)
        if template is not None:
            used_rules.add(id(template))
        values = [v for v in as_list(conflict.get("values")) if isinstance(v, dict)]
        for slot, item in enumerate(values):
            work.append(make_conflict_rule(template, conflict, item, policy_index, slot))
        policy_index += 1
    for rule in rules:
        if id(rule) not in used_rules:
            item = dict(rule)
            item["_call_key"] = str(rule.get("rule_id") or "")
            work.append(item)

    answers = {}
    totals = {
        "usage_in": 0,
        "usage_out": 0,
        "api_calls": 0,
        "retries": 0,
        "wait_seconds": 0.0,
        "failed_attempts": [],
    }
    if work:
        with ThreadPoolExecutor(max(1, len(work))) as pool:
            futs = [pool.submit(investigate_rule, case, sheet, rule, helpers) for rule in work]
            for fut in futs:
                rid, parsed, usage, raw, stats = fut.result()
                answers[str(rid)] = (parsed, usage, raw, stats)
                add_stats(totals, usage, stats)

    investigators, rule_rows, decided, decision, evidence = rows_from_answers(
        work, answers, sheet, texts, problems, mismatches)
    evidence = finalize_evidence(evidence, sheet, decision, decided, texts, documents)
    draft_decision = decision
    draft_evidence = list(evidence)
    skeptic_info["draft_decision"] = draft_decision
    skeptic_usage = {"input_tokens": 0, "output_tokens": 0}

    if USE_SKEPTIC:
        shown = {}
        for row in rule_rows:
            key = str(row["rule"].get("_call_key") or row["rule"].get("rule_id") or "")
            shown[key] = {"parsed": row["answer"]}
        parsed, usage, raw, stats = skeptic_call(SKEPTIC_PROMPT, skeptic_message(
            case, sheet, shown, draft_decision, draft_evidence))
        add_stats(totals, usage, stats)
        skeptic_usage = {
            "input_tokens": (usage or {}).get("input_tokens", 0) or 0,
            "output_tokens": (usage or {}).get("output_tokens", 0) or 0,
        }
        skeptic_info["raw"] = raw
        skeptic_info["parsed"] = parsed
        flags = clean_flags(parsed, sheet, texts)
        skeptic_info["flags"] = flags
        redo_rules = []
        seen_redo = set()
        flag_by_rule = {}
        for flag in flags:
            rid = flag["rule_id"]
            if rid not in flag_by_rule:
                flag_by_rule[rid] = flag
        for rule in work:
            rid = str(rule.get("rule_id") or "")
            key = str(rule.get("_call_key") or rid)
            if rid in flag_by_rule and key not in seen_redo:
                seen_redo.add(key)
                redo_rules.append(rule)
        if redo_rules:
            with ThreadPoolExecutor(max(1, len(redo_rules))) as pool:
                futs = []
                for rule in redo_rules:
                    flag = flag_by_rule[str(rule.get("rule_id") or "")]
                    extra = "A reviewer found this possible mistake: %s (see %s). Re-check carefully and answer again." % (
                        flag["problem"], ", ".join(flag["doc_ids"]) or "the documents")
                    futs.append(pool.submit(investigate_rule, case, sheet, rule, helpers, extra))
                for fut in futs:
                    rid, parsed, usage, raw, stats = fut.result()
                    answers[str(rid)] = (parsed, usage, raw, stats)
                    add_stats(totals, usage, stats)
            skeptic_info["redone"] = [str(rule.get("rule_id") or "") for rule in redo_rules]
            problems[:] = []
            mismatches[:] = []
            investigators, rule_rows, decided, decision, evidence = rows_from_answers(
                work, answers, sheet, texts, problems, mismatches)
            evidence = finalize_evidence(evidence, sheet, decision, decided, texts, documents)

    return {
        "decision": decision,
        "evidence": evidence,
        "rule_rows": rule_rows,
        "investigators": investigators,
        "problems": problems,
        "mismatches": mismatches,
        "usage": {"input_tokens": totals["usage_in"], "output_tokens": totals["usage_out"]},
        "seconds": time.time() - started,
        "api_calls": totals["api_calls"],
        "retries": totals["retries"],
        "wait_seconds": totals["wait_seconds"],
        "failed_attempts": totals["failed_attempts"],
        "skeptic": skeptic_info,
        "skeptic_usage": skeptic_usage,
        "draft_decision": draft_decision,
        "draft_evidence": draft_evidence,
    }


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
    result = decide_case(case, sheet)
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
