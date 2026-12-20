import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

LABELS = ("self", "other", "general")
QUESTIONS = ("self", "other")


def hide_secrets(text):
    try:
        from agent.pipeline import hide_secrets as pipeline_hide
        return pipeline_hide(text)
    except Exception:
        import re
        return re.sub(r'sk-[^\s"\']*', "sk-***", str(text or ""))


def log_line(text):
    print(hide_secrets(text))


def log_error(exc):
    try:
        from agent.pipeline import safe_log_text
        message = safe_log_text(exc)
    except Exception:
        message = hide_secrets(str(exc))[:300]
        key = os.environ.get("ANTHROPIC_API_KEY") or ""
        if key:
            message = message.replace(key, "[redacted]")
    log_line("privacy error  %s: %s" % (type(exc).__name__, message[:300]))


def clean_student(raw):
    src = raw if isinstance(raw, dict) else {}
    return {
        "first": "" if src.get("first") is None else str(src.get("first")),
        "middle": "" if src.get("middle") is None else str(src.get("middle")),
        "last": "" if src.get("last") is None else str(src.get("last")),
        "roll": "" if src.get("roll") is None else str(src.get("roll")),
    }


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
        docs.append({"id": key, "text": "" if text is None else str(text)})
    return docs


def clean_payload(parsed, documents):
    if not isinstance(parsed, dict) or "_error" in parsed:
        raise ValueError("privacy model failed")
    question = str(parsed.get("question") or "").strip().lower()
    if question not in QUESTIONS:
        raise ValueError("privacy question missing")
    reason = "" if parsed.get("reason") is None else str(parsed.get("reason"))
    labels = {}
    for item in parsed.get("documents") or []:
        if not isinstance(item, dict):
            continue
        did = item.get("id")
        if did in (None, ""):
            continue
        key = str(did)
        label = str(item.get("label") or "").strip().lower()
        if label not in LABELS:
            label = "other"
        labels[key] = label
    out_docs = []
    for doc in documents:
        did = str(doc.get("id"))
        out_docs.append({"id": did, "label": labels.get(did, "other")})
    return {"question": question, "reason": reason, "documents": out_docs}


def run_privacy(body):
    from agent.pipeline import MODEL, call, prompt_text
    student = clean_student(body.get("student"))
    question = "" if body.get("question") is None else str(body.get("question"))
    documents = clean_documents(body.get("documents"))
    payload = {"student": student, "question": question, "documents": documents}
    parsed, usage, raw, stats = call(
        prompt_text("privacy.txt"),
        json.dumps(payload, ensure_ascii=False),
        model=MODEL,
        max_tokens=1000,
        stage="privacy",
    )
    return clean_payload(parsed, documents)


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

    def do_POST(self):
        started = time.time()
        question = ""
        docs = 0
        failed = False
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                body = json.loads(raw.decode("utf-8") if raw else "")
            except Exception:
                self._send(400, {"error": "invalid JSON"})
                log_line("privacy  question=  documents=0  seconds=%.2f  error=invalid JSON" % (time.time() - started))
                return
            if not isinstance(body, dict):
                self._send(400, {"error": "invalid JSON"})
                log_line("privacy  question=  documents=0  seconds=%.2f  error=invalid JSON" % (time.time() - started))
                return
            try:
                payload = run_privacy(body)
                question = payload.get("question") or ""
                docs = len(payload.get("documents") or [])
                self._send(200, payload)
            except Exception as e:
                failed = True
                log_error(e)
                self._send(200, {"error": "privacy_check_failed"})
        except Exception as e:
            failed = True
            log_error(e)
            try:
                self._send(200, {"error": "privacy_check_failed"})
            except Exception:
                pass
        log_line("privacy  question=%s  documents=%d  seconds=%.2f  error=%s" % (
            question, docs, time.time() - started, "yes" if failed else "no"))

    def log_message(self, format, *args):
        return
