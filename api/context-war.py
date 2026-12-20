import json
import os
import sys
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
        self._send(200, {"ok": True, "service": "context-war"})

    def do_POST(self):
        started = time.time()
        case_id = ""
        documents = []
        fallback = False
        decision = "insufficient_info"
        evidence = []
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                body = json.loads(raw.decode("utf-8") if raw else "")
            except Exception:
                self._send(400, {"error": "invalid JSON"})
                print("case_id=  decision=  evidence=0  seconds=%.2f  fallback=no" % (time.time() - started))
                return
            if not isinstance(body, dict):
                self._send(400, {"error": "invalid JSON"})
                print("case_id=  decision=  evidence=0  seconds=%.2f  fallback=no" % (time.time() - started))
                return

            case_id = body["case_id"] if "case_id" in body else ""
            question = "" if body.get("question") is None else str(body.get("question"))
            documents = clean_documents(body.get("documents"))
            show_steps = body.get("show_steps") is True
            sheet = None
            try:
                from agent.pipeline import run_case
                result = run_case({
                    "case_id": case_id,
                    "question": question,
                    "documents": documents,
                }, show_steps=show_steps, deadline_seconds=50)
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
            except Exception:
                fallback = True
                payload = fallback_payload(case_id, documents, sheet)
                decision = payload["decision"]
                evidence = payload["evidence"]
            self._send(200, payload)
        except Exception:
            fallback = True
            payload = fallback_payload(case_id, documents, None)
            decision = payload["decision"]
            evidence = payload["evidence"]
            try:
                self._send(200, payload)
            except Exception:
                pass
        print("case_id=%s  decision=%s  evidence=%d  seconds=%.2f  fallback=%s" % (
            case_id, decision, len(evidence), time.time() - started, "yes" if fallback else "no"))

    def log_message(self, format, *args):
        return
