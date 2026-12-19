import json
from http.server import BaseHTTPRequestHandler

ID_KEYS = ("id", "doc_id", "document_id", "docId", "documentId")
DOC_KEYS = ("documents", "docs", "records", "packet")


def get_doc_ids(body):
    """Find document IDs whatever the input shape. Never raises."""
    docs = None
    for key in DOC_KEYS:
        if isinstance(body, dict) and key in body:
            docs = body[key]
            break
    ids = []
    if isinstance(docs, list):
        for d in docs:
            if isinstance(d, dict):
                for k in ID_KEYS:
                    if k in d and d[k] is not None:
                        ids.append(str(d[k]))
                        break
    elif isinstance(docs, dict):
        ids = [str(k) for k in docs.keys()]
    seen, unique = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            unique.append(i)
    return unique


class handler(BaseHTTPRequestHandler):
    def _send(self, status, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(200, {"status": "ok", "endpoint": "POST /api/context-war"})

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            body = {}
        ids = get_doc_ids(body)
        # Placeholder: a safe, valid answer until the agent is built
        self._send(200, {
            "decision": "insufficient_info",
            "evidence": ids[:1],
        })