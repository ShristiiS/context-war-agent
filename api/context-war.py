import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

DECISIONS = ("eligible", "ineligible", "insufficient_info")


def clean_documents(raw):
    docs = []
    seen = set()
    if not isinstance(raw, list):
        return docs
    for item in raw:
        if not isinstance(item, dict):
            continue
        did = item.get("id")
        if did in (None, ""):
            continue
        key = str(did)
        if key in seen:
            continue
        seen.add(key)
        text = item.get("text")
        docs.append({"id": did if isinstance(did, str) else key, "text": "" if text is None else str(text)})
    return docs


def request_ids(documents):
    ids = []
    for doc in documents:
        did = doc.get("id")
        if did in (None, ""):
            continue
        text = str(did)
        if text not in ids:
            ids.append(text)
    return ids


def guard_evidence(evidence, documents, sheet):
    allowed = request_ids(documents)
    allowed_set = set(allowed)
    cleaned = []
    for item in evidence or []:
        text = str(item)
        if text in allowed_set and text not in cleaned:
            cleaned.append(text)
        if len(cleaned) >= 5:
            break
    if cleaned:
        return cleaned
    rules = []
    if isinstance(sheet, dict):
        rules = [r for r in (sheet.get("rules") or []) if isinstance(r, dict)]
    if rules:
        for sid in rules[0].get("source_ids") or []:
            text = str(sid)
            if text in allowed_set and text not in cleaned:
                cleaned.append(text)
            if len(cleaned) >= 5:
                break
    if cleaned:
        return cleaned
    if allowed:
        return [allowed[0]]
    return []


def hide_secrets(text):
    try:
        from agent.pipeline import hide_secrets as pipeline_hide
        return pipeline_hide(text)
    except Exception:
        import re
        return re.sub(r'sk-[^\s"\']*', "sk-***", str(text or ""))


def log_line(text):
    print(hide_secrets(text))


def log_fallback(exc):
    stage = "final"
    try:
        from agent.pipeline import current_stage, safe_log_text
        stage = current_stage() or "final"
        message = safe_log_text(exc)
    except Exception:
        message = hide_secrets(str(exc))[:300]
        key = os.environ.get("ANTHROPIC_API_KEY") or ""
        if key:
            message = message.replace(key, "[redacted]")
    if stage not in ("policy", "investigators", "skeptic", "final"):
        stage = "final"
    log_line("fallback stage=%s  %s: %s" % (stage, type(exc).__name__, message[:300]))


def fallback_payload(case_id, documents, sheet=None):
    return {
        "case_id": case_id,
        "decision": "insufficient_info",
        "evidence": guard_evidence([], documents, sheet),
    }


class handler(BaseHTTPRequestHandler):
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self._cors()
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        key_present = False
        model = "missing"
        key = ""
        try:
            from agent.pipeline import KEY, MODEL
            key = KEY or ""
            key_present = bool(key)
            model = MODEL or "missing"
        except Exception:
            def _clean(value):
                text = "" if value is None else str(value)
                prev = None
                while text != prev:
                    prev = text
                    text = text.strip().strip('"').strip("'")
                return text
            key = _clean(os.environ.get("ANTHROPIC_API_KEY"))
            key_present = bool(key)
            model = _clean(os.environ.get("ANTHROPIC_MODEL")) or "missing"
        key_has_bad_chars = any(ch in " \t\r\n" or ord(ch) > 127 for ch in key)
        self._send(200, {
            "ok": True,
            "service": "context-war",
            "key_present": key_present,
            "model": model,
            "key_length": len(key),
            "key_start": key[:7],
            "key_has_bad_chars": key_has_bad_chars,
        })

    def do_POST(self):
        started = time.time()
        case_id = ""
        documents = []
        fallback = False
        hard_stop = False
        decision = "insufficient_info"
        evidence = []
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                body = json.loads(raw.decode("utf-8") if raw else "")
            except Exception:
                self._send(400, {"error": "invalid JSON"})
                log_line("case_id=  decision=  evidence=0  seconds=%.2f  fallback=no" % (time.time() - started))
                return
            if not isinstance(body, dict):
                self._send(400, {"error": "invalid JSON"})
                log_line("case_id=  decision=  evidence=0  seconds=%.2f  fallback=no" % (time.time() - started))
                return

            case_id = body["case_id"] if "case_id" in body else ""
            question = "" if body.get("question") is None else str(body.get("question"))
            documents = clean_documents(body.get("documents"))
            show_steps = body.get("show_steps") is True
            sheet = None
            try:
                from agent.pipeline import run_case
                progress = {}
                box = {}

                def worker():
                    try:
                        box["result"] = run_case({
                            "case_id": case_id,
                            "question": question,
                            "documents": documents,
                        }, show_steps=show_steps, deadline_seconds=24, progress=progress)
                    except Exception as e:
                        box["error"] = e

                thread = threading.Thread(target=worker, daemon=True)
                thread.start()
                thread.join(max(0.0, 26.0 - (time.time() - started)))
                if thread.is_alive():
                    hard_stop = True
                    sheet = progress.get("sheet")
                    if progress.get("decision") in DECISIONS:
                        decision = progress.get("decision")
                        evidence = progress.get("evidence")
                        evidence = guard_evidence(evidence, documents, sheet)
                        if documents and not evidence:
                            evidence = guard_evidence([], documents, sheet)
                        payload = {
                            "case_id": case_id,
                            "decision": decision,
                            "evidence": evidence,
                        }
                    else:
                        fallback = True
                        payload = fallback_payload(case_id, documents, sheet)
                        decision = payload["decision"]
                        evidence = payload["evidence"]
                elif "error" in box:
                    raise box["error"]
                else:
                    result = box.get("result") or {}
                    sheet = result.get("sheet")
                    decision = result.get("decision")
                    evidence = result.get("evidence")
                    if decision not in DECISIONS:
                        decision = "insufficient_info"
                    evidence = guard_evidence(evidence, documents, sheet)
                    if documents and not evidence:
                        evidence = guard_evidence([], documents, sheet)
                    payload = {
                        "case_id": case_id,
                        "decision": decision,
                        "evidence": evidence,
                    }
                    if show_steps and isinstance(result.get("steps"), dict):
                        payload["steps"] = result["steps"]
            except Exception as e:
                fallback = True
                payload = fallback_payload(case_id, documents, sheet)
                decision = payload["decision"]
                evidence = payload["evidence"]
                log_fallback(e)
            self._send(200, payload)
        except Exception as e:
            fallback = True
            payload = fallback_payload(case_id, documents, None)
            decision = payload["decision"]
            evidence = payload["evidence"]
            log_fallback(e)
            try:
                self._send(200, payload)
            except Exception:
                pass
        log_line("case_id=%s  decision=%s  evidence=%d  seconds=%.2f  fallback=%s  hard_stop=%s" % (
            case_id, decision, len(evidence), time.time() - started,
            "yes" if fallback else "no", "yes" if hard_stop else "no"))

    def log_message(self, format, *args):
        return
