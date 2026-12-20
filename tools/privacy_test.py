import json, urllib.request
URL = "https://context-war-agent.vercel.app/api/privacy"
me = {"first": "Riya", "middle": "Anand", "last": "Sen", "roll": "24B0131"}
tests = [
    ("Am I eligible for the Nexa drive?", "self"),
    ("Is Riya Sen eligible for Nexa?", "self"),
    ("Is R. A. Sen eligible for Nexa?", "self"),
    ("sen, riya - nexa eligibility?", "self"),
    ("Is 24B0131 eligible for Nexa?", "self"),
    ("Is the student eligible for Nexa?", "self"),
    ("Is Riya Kumar Sen eligible for Nexa?", "other"),
    ("Is Riya Sen (24B0999) eligible for Nexa?", "other"),
    ("Is my friend eligible for Nexa?", "other"),
    ("Are Aarav Menon and I eligible for Nexa?", "other"),
]
docs = [{"id": "D1", "text": "Placement Office - Final eligibility, Nexa SDE: CGPA of at least 7.0."},
        {"id": "D2", "text": "Registrar record: Riya Anand Sen (24B0131), CGPA 7.80."},
        {"id": "D3", "text": "Registrar record: Riya Kumar Sen (24B0132), CGPA 6.10."}]
ok = 0
for q, want in tests:
    body = json.dumps({"student": me, "question": q, "documents": []}).encode()
    r = json.load(urllib.request.urlopen(urllib.request.Request(URL, data=body, headers={"Content-Type": "application/json"}), timeout=40))
    got = r.get("question"); ok += got == want
    print("OK  " if got == want else "FAIL", want, "->", got, "|", q)
body = json.dumps({"student": me, "question": "Am I eligible for Nexa?", "documents": docs}).encode()
r = json.load(urllib.request.urlopen(urllib.request.Request(URL, data=body, headers={"Content-Type": "application/json"}), timeout=40))
print("docs:", r.get("documents"), "| want D1 general, D2 self, D3 other")
print(f"{ok}/{len(tests)} questions right")