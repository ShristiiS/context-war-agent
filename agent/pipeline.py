"""Shared Policy Agent, Investigator, Skeptic and decision logic.
Used by tools/policy_all.py, tools/investigator_all.py and the live API.
"""
import ast, json, os, re, threading, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor, wait

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
env_path = os.path.join(ROOT, ".env")
if os.path.exists(env_path):
    for line in open(env_path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))


def clean_env_value(value):
    text = "" if value is None else str(value)
    prev = None
    while text != prev:
        prev = text
        text = text.strip().strip('"').strip("'")
    return text


KEY = clean_env_value(os.environ.get("ANTHROPIC_API_KEY"))
MODEL = clean_env_value(os.environ.get("ANTHROPIC_MODEL"))
SKEPTIC_MODEL = clean_env_value(os.environ.get("SKEPTIC_MODEL")) or MODEL
SKEPTIC_EFFORT = clean_env_value(os.environ.get("SKEPTIC_EFFORT"))

RETRY_STATUS = (429, 500, 502, 503, 529)
STATUS_DECISION = {
    "no_policy": "insufficient_info",
    "draft_only": "insufficient_info",
    "old_policy_only": "insufficient_info",
    "cancelled": "ineligible",
}
CALC_OK = re.compile(r"^[0-9.+\-*/() ]+$")
NUM_OPS = {">=", ">", "<=", "<", "=", "==", "!="}
_PROMPTS = {}
_STAGE = "final"
_DEADLINE_AT = None


def set_stage(name):
    global _STAGE
    _STAGE = name


def current_stage():
    return _STAGE


def hide_secrets(text):
    return re.sub(r'sk-[^\s"\']*', "sk-***", str(text or ""))


def safe_log_text(text):
    text = hide_secrets(text)
    if KEY:
        text = text.replace(KEY, "[redacted]")
    return text[:300]


def log_ai_call(stage, model, status, seconds):
    print(hide_secrets("AI call stage=%s model=%s status=%s seconds=%.2f" % (
        stage, model or "missing", status, seconds)))


def seconds_left():
    if _DEADLINE_AT is None:
        return None
    return _DEADLINE_AT - time.time()


def call_timeout():
    left = seconds_left()
    if left is None:
        return 30
    return max(3.0, min(30.0, left - 1.0))


def retry_fits():
    left = seconds_left()
    if left is None:
        return True
    return left >= 4


def prompt_text(name):
    if name not in _PROMPTS:
        path = os.path.join(ROOT, "prompts", name)
        _PROMPTS[name] = open(path, encoding="utf-8").read()
    return _PROMPTS[name]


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


def http_json_call(req, timeout):
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
        status = str(getattr(r, "status", 200) or 200)
    usage = data.get("usage") or {}
    raw = extract_text(data)
    parsed = parse_model_json(raw)
    return parsed, usage, raw, status


class WallclockTimeout(Exception):
    pass


def run_with_wallclock(fn, timeout):
    box = {}

    def worker():
        try:
            box["ok"] = fn()
        except Exception as e:
            box["err"] = e

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise WallclockTimeout("wallclock_timeout")
    if "err" in box:
        raise box["err"]
    return box.get("ok")


def call(system, user_content, model=None, max_tokens=4000, extra_body=None, stage=None):
    started = time.time()
    used_model = model or MODEL
    stage = stage or current_stage()
    if not KEY or not used_model:
        log_ai_call(stage, used_model, "missing API settings", time.time() - started)
        return {"_error": "missing API settings"}, {}, "", {"calls": 0, "retries": 0, "wait_seconds": 0.0, "failed": []}
    body = {
        "model": used_model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": user_content}],
    }
    if extra_body:
        body.update(extra_body)
    usage = {}
    last_error = "unknown error"
    raw = ""
    stats = {"calls": 1, "retries": 0, "wait_seconds": 0.0, "failed": []}
    status = "unknown error"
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
            timeout = call_timeout()
            parsed, usage, raw, status = run_with_wallclock(
                lambda req=req, timeout=timeout: http_json_call(req, timeout), timeout)
            log_ai_call(stage, used_model, status, time.time() - started)
            return parsed, usage, raw, stats
        except WallclockTimeout:
            last_error = "wallclock_timeout"
            status = "wallclock_timeout"
            print(hide_secrets("AI call stage=%s status=wallclock_timeout seconds=%.2f" % (
                stage, time.time() - started)))
            label = last_error
            if attempt < 3 and retry_fits():
                wait_for = 5 * (attempt + 1)
                left = seconds_left()
                if left is not None:
                    wait_for = min(wait_for, max(0.0, left - 4.0))
                stats["failed"].append({"error": label, "wait_seconds": wait_for})
                stats["retries"] += 1
                stats["wait_seconds"] += wait_for
                if wait_for:
                    time.sleep(wait_for)
                continue
            stats["failed"].append({"error": label, "wait_seconds": 0})
            log_ai_call(stage, used_model, status, time.time() - started)
            return {"_error": last_error}, usage, raw, stats
        except urllib.error.HTTPError as e:
            last_error = "HTTP %s: %s" % (e.code, e.read().decode()[:300])
            status = "HTTP %s" % e.code
            label = str(e.code)
            if e.code in RETRY_STATUS and attempt < 3 and retry_fits():
                wait_for = 5 * (attempt + 1)
                left = seconds_left()
                if left is not None:
                    wait_for = min(wait_for, max(0.0, left - 4.0))
                stats["failed"].append({"error": label, "wait_seconds": wait_for})
                stats["retries"] += 1
                stats["wait_seconds"] += wait_for
                if wait_for:
                    time.sleep(wait_for)
                continue
            stats["failed"].append({"error": label, "wait_seconds": 0})
            log_ai_call(stage, used_model, status, time.time() - started)
            return {"_error": last_error}, usage, raw, stats
        except Exception as e:
            last_error = str(e)
            status = safe_log_text("%s: %s" % (type(e).__name__, last_error))
            label = last_error
            if attempt < 3 and retry_fits():
                wait_for = 5 * (attempt + 1)
                left = seconds_left()
                if left is not None:
                    wait_for = min(wait_for, max(0.0, left - 4.0))
                stats["failed"].append({"error": label, "wait_seconds": wait_for})
                stats["retries"] += 1
                stats["wait_seconds"] += wait_for
                if wait_for:
                    time.sleep(wait_for)
                continue
            stats["failed"].append({"error": label, "wait_seconds": 0})
            log_ai_call(stage, used_model, status, time.time() - started)
            return {"_error": last_error}, usage, raw, stats
    log_ai_call(stage, used_model, status, time.time() - started)
    return {"_error": last_error}, usage, raw, stats


def skeptic_call(system, user_content):
    extra = None
    max_tokens = 4000
    if SKEPTIC_EFFORT:
        extra = {
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": SKEPTIC_EFFORT},
        }
        max_tokens = 16000
    return call(system, user_content, model=SKEPTIC_MODEL or MODEL, max_tokens=max_tokens, extra_body=extra, stage="skeptic")


def policy_call(inp):
    content = json.dumps({
        "question": (inp or {}).get("question") or "",
        "documents": (inp or {}).get("documents") or [],
    }, ensure_ascii=False)
    parsed, usage, raw, stats = call(prompt_text("policy_agent.txt"), content, stage="policy")
    return parsed, usage, raw, stats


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


def conflict_values(answer):
    values = []
    found = False
    for cand in as_list((answer or {}).get("candidates")):
        if not isinstance(cand, dict):
            continue
        if str(cand.get("status") or "") != "conflict":
            continue
        found = True
        values.extend(v for v in as_list(cand.get("values")) if isinstance(v, dict))
    return found, values


def closest_to_failing(items, rule):
    if not items:
        return None
    op = str((rule or {}).get("operator") or "")
    numbered = []
    for item in items:
        num = value_number(item)
        if num is not None:
            numbered.append((item, num))
    if numbered and op in (">=", ">"):
        return min(numbered, key=lambda pair: pair[1])[0]
    if numbered and op in ("<=", "<"):
        return max(numbered, key=lambda pair: pair[1])[0]
    return items[0]


def resolved_conflict(answer, rule):
    found, values = conflict_values(answer)
    if not found or not values:
        return None
    verdicts = [str(v.get("verdict") or "") for v in values]
    if any(v not in ("pass", "fail") for v in verdicts):
        return None
    if all(v == "pass" for v in verdicts):
        return "pass", closest_to_failing(values, rule)
    if all(v == "fail" for v in verdicts):
        return "fail", values[0]
    return None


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
    resolved = resolved_conflict(answer, rule)
    if resolved and outcome in ("pass", "fail"):
        item = resolved[1] or {}
        records = value_cite_ids(item, include_also=False)
        return policy, waivers, records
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
    parsed, usage, raw, stats = call(prompt_text("investigator.txt"), content, stage="investigators")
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


BRANCH_TOKENS = {
    "cse", "ece", "eee", "me", "ce", "it", "cs", "ee", "ec", "mech", "civil",
    "electrical", "electronics", "mechanical", "computer", "chemical",
    "biotech", "aids", "aiml", "branches", "branch",
}


def rule_applies_to(rule):
    value = (rule or {}).get("applies_to")
    if value is None:
        return ""
    return str(value).strip()


def is_shared_applies_to(value):
    low = str(value or "").strip().lower()
    return low in ("", "all", "null")


def names_only_student_or_branch(value):
    low = str(value or "").strip().lower()
    if not low:
        return False
    if any(word in low for word in ("branch", "student", "roll", "waiver", "except")):
        return True
    tokens = re.findall(r"[a-z0-9]+", low)
    skip = {"and", "or", "only", "the", "of", "for", "to", "all"}
    core = [tok for tok in tokens if tok not in skip]
    return bool(core) and all(tok in BRANCH_TOKENS for tok in core)


def is_role_applies_to(value):
    return (not is_shared_applies_to(value)) and (not names_only_student_or_branch(value))


def drive_role_empty(sheet):
    drive = (sheet or {}).get("drive")
    if not isinstance(drive, dict):
        return True
    role = drive.get("role")
    return role in (None, "") or not str(role).strip()


def sheet_role_names(sheet):
    if not drive_role_empty(sheet):
        return []
    names = []
    seen = set()
    for rule in as_list((sheet or {}).get("rules")):
        if not isinstance(rule, dict):
            continue
        value = rule_applies_to(rule)
        if not is_role_applies_to(value):
            continue
        key = value.casefold()
        if key not in seen:
            seen.add(key)
            names.append(value)
    return names if len(names) >= 2 else []


def row_in_role_group(row, role):
    value = rule_applies_to((row or {}).get("rule") or {})
    if is_shared_applies_to(value):
        return True
    return value.casefold() == str(role or "").casefold()


def investigator_record_ids(row):
    answer = (row or {}).get("answer") or {}
    ids = []
    members = (row or {}).get("members") or [row]
    for member in members:
        member_answer = (member or {}).get("answer") or answer
        for cand in as_list(member_answer.get("candidates")):
            if not isinstance(cand, dict):
                continue
            for item in as_list(cand.get("values")):
                if isinstance(item, dict):
                    ids.extend(value_cite_ids(item, include_also=True))
            ids.extend(str(x) for x in as_list(cand.get("gap_ids")) if x not in (None, ""))
    return ids


def decide_from_rows(rule_rows, sheet, texts):
    decided = effective_rows(rule_rows)
    for row in decided:
        resolved = resolved_conflict(row.get("answer"), row.get("rule"))
        if not resolved:
            continue
        kind, item = resolved
        rid = str((row.get("rule") or {}).get("rule_id") or "")
        record = "" if not isinstance(item, dict) else str(item.get("source_id") or "")
        print(hide_secrets("conflict resolved: %s all_%s -> %s" % (rid, kind, record)))
    if any(row["outcome"] == "fail" for row in decided):
        decision = "ineligible"
    elif any(row["outcome"] != "pass" for row in decided):
        decision = "insufficient_info"
    else:
        decision = "eligible"
    evidence = build_evidence(decision, sheet, decided, texts, rule_rows)
    return decided, decision, evidence


def combine_role_results(parts, texts):
    decisions = [item["decision"] for item in parts]
    if decisions and all(item == "ineligible" for item in decisions):
        decision = "ineligible"
        evidence = list(parts[0].get("evidence") or [])
    elif decisions and all(item == "eligible" for item in decisions):
        decision = "eligible"
        evidence = []
        for item in parts:
            evidence.extend(item.get("evidence") or [])
    else:
        decision = "insufficient_info"
        evidence = []
        for item in parts:
            for row in item.get("rule_rows") or []:
                evidence.extend(rule_source_ids((row.get("rule") or {})))
        for item in parts:
            for row in item.get("rule_rows") or []:
                evidence.extend(investigator_record_ids(row))
    evidence = unique_ids(evidence, texts)[:5]
    if not evidence and parts:
        first_ids = []
        for row in parts[0].get("rule_rows") or []:
            first_ids.extend(rule_source_ids((row.get("rule") or {})))
        evidence = unique_ids(first_ids, texts)[:1]
    return decision, evidence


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
    roles = sheet_role_names(sheet)
    if roles:
        decided = effective_rows(rule_rows)
        parts = []
        for role in roles:
            group_rows = [row for row in rule_rows if row_in_role_group(row, role)]
            group_decided, group_decision, group_evidence = decide_from_rows(group_rows, sheet, texts)
            parts.append({
                "role": role,
                "decision": group_decision,
                "evidence": group_evidence,
                "rule_rows": group_rows,
                "decided": group_decided,
            })
        decision, evidence = combine_role_results(parts, texts)
        print(hide_secrets("roles split: %s -> %s" % (
            ", ".join("%s=%s" % (item["role"], item["decision"]) for item in parts),
            decision,
        )))
    else:
        decided, decision, evidence = decide_from_rows(rule_rows, sheet, texts)
    return investigators, rule_rows, decided, decision, evidence


def store_progress(progress, decision, evidence, sheet=None):
    if not isinstance(progress, dict):
        return
    progress["decision"] = decision
    progress["evidence"] = list(evidence or [])
    if sheet is not None:
        progress["sheet"] = sheet


def decide_case(case, sheet, use_skeptic=False, deadline_at=None, progress=None):
    texts = {d["id"]: d["text"] for d in case["input"]["documents"]}
    status = str(sheet.get("status") or "")
    conflicts = [c for c in as_list(sheet.get("conflicts")) if c]
    problems = []
    mismatches = []
    started = time.time()

    documents = case["input"]["documents"]
    skeptic_info = {
        "flags": [],
        "redone": [],
        "draft_decision": None,
        "raw": "",
        "parsed": None,
    }

    def skeptic_allowed():
        if not use_skeptic:
            return False
        if deadline_at is None:
            return True
        return (deadline_at - time.time()) >= 9

    if status != "ok":
        decision = STATUS_DECISION.get(status, "insufficient_info")
        evidence = unique_ids(as_list(sheet.get("status_source_ids")), texts)[:5]
        evidence = finalize_evidence(evidence, sheet, decision, [], texts, documents)
        store_progress(progress, decision, evidence, sheet)
        skeptic_info["draft_decision"] = decision
        usage_in = 0
        usage_out = 0
        api_calls = 0
        retries = 0
        wait_seconds = 0.0
        failed_attempts = []
        if skeptic_allowed():
            set_stage("skeptic")
            skeptic_info["timing"] = "ran"
            parsed, usage, raw, stats = skeptic_call(prompt_text("skeptic.txt"), skeptic_message(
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
        elif use_skeptic:
            skeptic_info["timing"] = "skipped_time"
        return {
            "decision": decision,
            "evidence": evidence,
            "rule_rows": [],
            "decided": [],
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
            "skeptic_usage": {"input_tokens": usage_in, "output_tokens": usage_out} if use_skeptic else {},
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
        pool = ThreadPoolExecutor(max(1, len(work)))
        try:
            futs = [pool.submit(investigate_rule, case, sheet, rule, helpers) for rule in work]
            timeout = None if deadline_at is None else max(0.0, deadline_at - time.time())
            wait(futs, timeout=timeout)
            for fut in futs:
                if not fut.done():
                    continue
                try:
                    rid, parsed, usage, raw, stats = fut.result()
                except Exception:
                    continue
                answers[str(rid)] = (parsed, usage, raw, stats)
                add_stats(totals, usage, stats)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    investigators, rule_rows, decided, decision, evidence = rows_from_answers(
        work, answers, sheet, texts, problems, mismatches)
    evidence = finalize_evidence(evidence, sheet, decision, decided, texts, documents)
    draft_decision = decision
    draft_evidence = list(evidence)
    store_progress(progress, draft_decision, draft_evidence, sheet)
    skeptic_info["draft_decision"] = draft_decision
    skeptic_usage = {"input_tokens": 0, "output_tokens": 0}

    if skeptic_allowed():
        set_stage("skeptic")
        skeptic_info["timing"] = "ran"
        shown = {}
        for row in rule_rows:
            key = str(row["rule"].get("_call_key") or row["rule"].get("rule_id") or "")
            shown[key] = {"parsed": row["answer"]}
        parsed, usage, raw, stats = skeptic_call(prompt_text("skeptic.txt"), skeptic_message(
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
        if redo_rules and (deadline_at is None or (deadline_at - time.time()) >= 6):
            pool = ThreadPoolExecutor(max(1, len(redo_rules)))
            try:
                futs = []
                redo_keys = []
                for rule in redo_rules:
                    flag = flag_by_rule[str(rule.get("rule_id") or "")]
                    extra = "A reviewer found this possible mistake: %s (see %s). Re-check carefully and answer again." % (
                        flag["problem"], ", ".join(flag["doc_ids"]) or "the documents")
                    futs.append(pool.submit(investigate_rule, case, sheet, rule, helpers, extra))
                    redo_keys.append(str(rule.get("rule_id") or ""))
                timeout = None if deadline_at is None else max(0.0, deadline_at - time.time())
                wait(futs, timeout=timeout)
                finished = []
                for fut, rid in zip(futs, redo_keys):
                    if not fut.done():
                        continue
                    try:
                        key, parsed, usage, raw, stats = fut.result()
                    except Exception:
                        continue
                    answers[str(key)] = (parsed, usage, raw, stats)
                    add_stats(totals, usage, stats)
                    finished.append(rid)
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
            if finished:
                skeptic_info["redone"] = finished
                problems[:] = []
                mismatches[:] = []
                investigators, rule_rows, decided, decision, evidence = rows_from_answers(
                    work, answers, sheet, texts, problems, mismatches)
                evidence = finalize_evidence(evidence, sheet, decision, decided, texts, documents)
                store_progress(progress, decision, evidence, sheet)
    elif use_skeptic:
        skeptic_info["timing"] = "skipped_time"

    return {
        "decision": decision,
        "evidence": evidence,
        "rule_rows": rule_rows,
        "decided": decided,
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


def case_input(case):
    if isinstance(case, dict) and isinstance(case.get("input"), dict):
        src = case["input"]
    else:
        src = case if isinstance(case, dict) else {}
    docs = []
    seen = set()
    for item in src.get("documents") or []:
        if not isinstance(item, dict):
            continue
        did = item.get("id")
        if did in (None, ""):
            continue
        key = str(did)
        if key in seen:
            continue
        seen.add(key)
        docs.append({"id": key, "text": "" if item.get("text") is None else str(item.get("text"))})
    return {
        "case_id": "" if src.get("case_id") is None else src.get("case_id"),
        "question": "" if src.get("question") is None else str(src.get("question")),
        "documents": docs,
    }


def first_sentence(text):
    text = collapse(text)
    if not text:
        return ""
    match = re.search(r"(.+?[.!?])(\s|$)", text)
    return match.group(1) if match else text


def ui_status(outcome):
    if outcome == "pass":
        return "pass"
    if outcome == "fail":
        return "fail"
    if outcome in ("missing", "pending"):
        return "missing"
    return "conflict"


def format_step_value(value, unit):
    if value in (None, ""):
        return ""
    text = str(value).strip()
    if not text or text.lower() == "null":
        return ""
    unit_text = "" if unit in (None, "") else str(unit).strip()
    if not unit_text or unit_text.lower() == "null":
        return text
    if text.endswith(unit_text):
        return text
    if unit_text == "%" or unit_text.startswith("%"):
        return text + unit_text
    return text + " " + unit_text


def calc_step_value(item):
    calc = (item or {}).get("calc")
    if calc in (None, "", "null"):
        return ""
    number = safe_calc(calc)
    if number is None:
        return ""
    return format_step_value("%.2f" % round(number + 0.0, 2), (item or {}).get("unit"))


def found_step_values(answer):
    shown = []
    pending = False
    missing = False
    for cand in as_list((answer or {}).get("candidates")):
        if not isinstance(cand, dict):
            continue
        status = str(cand.get("status") or "").strip().lower()
        if status == "pending":
            pending = True
        elif status == "missing":
            missing = True
        for item in as_list(cand.get("values")):
            if not isinstance(item, dict):
                continue
            text = format_step_value(item.get("value"), item.get("unit"))
            if not text:
                text = calc_step_value(item)
            if text and text not in shown:
                shown.append(text)
    return shown, pending, missing


def requirement_step_value(rows):
    notes = ""
    if rows:
        notes = str((rows[0].get("answer") or {}).get("notes") or "")
    fallback = first_sentence(notes)[:80]
    if rows and all(row.get("outcome") == "skipped" or row.get("applies") == "no" for row in rows):
        return "Waived"
    shown = []
    pending = False
    missing = False
    for row in rows or []:
        values, row_pending, row_missing = found_step_values(row.get("answer"))
        pending = pending or row_pending
        missing = missing or row_missing
        for text in values:
            if text not in shown:
                shown.append(text)
    if len(shown) >= 2:
        return " vs ".join(shown)
    if len(shown) == 1:
        return shown[0]
    if pending:
        return "Pending"
    if missing:
        return "Not found"
    return fallback


def sheet_source_ids(sheet):
    ids = []
    for rule in as_list((sheet or {}).get("rules")):
        if isinstance(rule, dict):
            ids.extend(rule_source_ids(rule))
    for helper in as_list((sheet or {}).get("helpers")):
        if isinstance(helper, dict) and helper.get("source_id") not in (None, ""):
            ids.append(str(helper.get("source_id")))
    for conflict in as_list((sheet or {}).get("conflicts")):
        if isinstance(conflict, dict):
            ids.extend(conflict_sources(conflict))
    ids.extend(str(x) for x in as_list((sheet or {}).get("status_source_ids")) if x not in (None, ""))
    return ids


def build_steps(case, sheet, result):
    documents = case["input"]["documents"]
    evidence = [str(x) for x in (result.get("evidence") or [])]
    policy_ids = set(sheet_source_ids(sheet))
    ignored = {}
    for item in as_list((sheet or {}).get("ignored")):
        if isinstance(item, dict) and item.get("id") not in (None, ""):
            ignored[str(item.get("id"))] = str(item.get("reason") or "Not needed")
    for row in result.get("rule_rows") or []:
        for item in as_list((row.get("answer") or {}).get("ignored")):
            if isinstance(item, dict) and item.get("id") not in (None, ""):
                ignored.setdefault(str(item.get("id")), str(item.get("reason") or "Not needed"))

    by_rule = {}
    for row in result.get("rule_rows") or []:
        rid = str((row.get("rule") or {}).get("rule_id") or "")
        by_rule.setdefault(rid, []).append(row)

    requirements = []
    for rule in as_list((sheet or {}).get("rules")):
        if not isinstance(rule, dict):
            continue
        rid = str(rule.get("rule_id") or "")
        rows = by_rule.get(rid) or []
        outcome = "unclear"
        source_ids = list(rule_source_ids(rule))
        if rows:
            outcomes = [r.get("outcome") for r in rows]
            if all(o == "skipped" for o in outcomes):
                outcome = "unclear"
            elif any(o == "fail" for o in outcomes):
                outcome = "fail"
            elif any(o not in ("pass", "skipped") for o in outcomes):
                outcome = next(o for o in outcomes if o not in ("pass", "skipped"))
            else:
                outcome = "pass"
            for row in rows:
                for cand in as_list((row.get("answer") or {}).get("candidates")):
                    if not isinstance(cand, dict):
                        continue
                    for item in as_list(cand.get("values")):
                        if isinstance(item, dict) and item.get("source_id") not in (None, ""):
                            sid = str(item.get("source_id"))
                            if sid not in source_ids:
                                source_ids.append(sid)
        plain = collapse(rule.get("check") or rule.get("what") or rid)
        requirements.append({
            "requirement": plain,
            "value": requirement_step_value(rows),
            "status": ui_status(outcome),
            "source_ids": source_ids,
        })

    labels = []
    for doc in documents:
        did = str(doc.get("id"))
        if did in policy_ids:
            label = "Policy / rule"
        elif did in evidence:
            label = "Used as evidence"
        elif did in ignored:
            label = ignored[did]
        else:
            label = "Not needed"
        labels.append({"id": did, "label": label})
    return {"requirements": requirements, "labels": labels}


def run_case(case, show_steps=False, deadline_seconds=24, progress=None):
    global _DEADLINE_AT
    started = time.time()
    deadline_at = started + float(deadline_seconds)
    _DEADLINE_AT = deadline_at
    skeptic_timing = "skipped_time"
    redos = 0
    if progress is None:
        progress = {}
    try:
        cleaned = case_input(case)
        wrapped = {"input": cleaned}
        set_stage("policy")
        sheet, usage, raw, stats = policy_call(cleaned)
        if not isinstance(sheet, dict) or "_error" in sheet:
            raise RuntimeError("policy agent failed")
        set_stage("investigators")
        result = decide_case(wrapped, sheet, use_skeptic=True, deadline_at=deadline_at, progress=progress)
        skeptic_timing = ((result.get("skeptic") or {}).get("timing")) or "skipped_time"
        redos = len((result.get("skeptic") or {}).get("redone") or [])
        set_stage("final")
        out = {
            "case_id": cleaned.get("case_id") if cleaned.get("case_id") is not None else "",
            "decision": result["decision"],
            "evidence": result["evidence"],
            "sheet": sheet,
        }
        store_progress(progress, out["decision"], out["evidence"], sheet)
        if show_steps:
            out["steps"] = build_steps(wrapped, sheet, result)
            progress["steps"] = out["steps"]
        return out
    finally:
        print(hide_secrets("case done seconds=%.2f skeptic=%s redos=%d" % (
            time.time() - started, skeptic_timing, redos)))
        _DEADLINE_AT = None
