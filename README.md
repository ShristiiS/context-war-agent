# Context War: Placement Eligibility Agent

An AI agent for a fictional campus placement office. Given a question and a packet of short records, it decides whether a student qualifies for a placement drive and cites at most five records as proof.

Built solo for the **klymb.ai Vibe Code Hackathon, Problem 1: Context War**.

**Result: 328 / 328 test cases pass on the deployed version** (verified live: final full run plus re-checks).

| | |
|---|---|
| Live website | https://context-war-agent.vercel.app |
| API | `POST https://context-war-agent.vercel.app/api/context-war` (no sign-in) |
| Deployed commit | see [Submission](#12-submission) |
| Pre-built code | **None.** Everything here was built during the hackathon. |
| AI-usage log | [PROMPTS.md](PROMPTS.md) |

---

## 1. Try it in 2 minutes

The website keeps documents in your own browser, so it starts empty. Add the sample packet first.

### Step 1: University adds the documents
1. Open https://context-war-agent.vercel.app and click **Continue as University**.
2. Passcode: `university`
3. In **Add a document**, paste this and click **Add document**:
```
D1: Placement Office - Final eligibility, Nexa SDE: CGPA of at least 7.0 and no active backlogs.
D2: Placement Office - DRAFT eligibility, Nexa SDE: CGPA of at least 7.5. Not approved.
D3: Registrar record: Riya Anand Sen (24B0131), CGPA 7.80.
D4: Exam Cell record: Riya Anand Sen (24B0131), active backlogs: 0.
D5: Placement Office - Final eligibility, Orbit Data Analyst: CGPA of at least 8.0.
D6: Placement Office - Final eligibility, Zenith QA Engineer: CGPA of at least 7.0 and Class 12 marks of at least 70%.
D7: Message from a senior: Nexa now needs a CGPA of 8.5.
D8: Registrar record: Riya Kumar Sen (24B0132), CGPA 6.10.
```
4. A green alert confirms "Added 8 documents". The new rows stay green for 1 minute.
   - You can also upload a `.txt` file (documents separated by blank lines or starting with `D1:`) or a `.json` file (`{"documents":[{"id":"D1","text":"..."}]}`).
   - Re-adding the same text gives a "Duplicate" alert. The bin icon asks Yes / No before deleting.
5. Click **Sign out**.

### Step 2: The student checks eligibility
1. Click **Continue as Student** and sign in:

   | Field | Value |
   |---|---|
   | First name | Riya |
   | Middle name | Anand (optional) |
   | Last name | Sen |
   | Roll number | 24B0131 |
   | Password | anything (demo sign-in) |

2. Pick a **Company & role**, type a question (e.g. *"Am I eligible?"*), and click **Check eligibility**. While the agent works, the button shows a timer and the three agent steps appear.

| Company & role | Expected answer | Why |
|---|---|---|
| Nexa SDE | **Eligible** (proof D1, D3, D4) | CGPA 7.8 ≥ 7.0 and 0 backlogs. The draft (D2) and the senior's message (D7) are ignored |
| Orbit Data Analyst | **Not eligible** (D5, D3) | CGPA 7.8 < 8.0 |
| Zenith QA Engineer | **Need more info** (D6) | No Class 12 record exists |
| Nexa SDE, asking *"Is Riya Kumar Sen eligible?"* | **Blocked for privacy** | A student can only check their own eligibility |

3. Click a proof chip to read the record. **My past checks** lists this student's earlier checks.
4. Sign out and sign in as **Riya Kumar Sen / 24B0132**. Nexa SDE → **Not eligible** (D1, D8). Her proof and history never show Riya Anand Sen's records.

### Step 3: The API (what klymb's tests call)
University → **API** tab → **Fill from stored documents** → **Send request**. Or from a terminal:
```
curl -X POST https://context-war-agent.vercel.app/api/context-war -H "Content-Type: application/json" -d "{\"case_id\":\"CW-001\",\"question\":\"Does Asha qualify for the Nexa drive?\",\"documents\":[{\"id\":\"D1\",\"text\":\"Nexa drive policy (final): CGPA of at least 7.0 and zero active backlogs.\"},{\"id\":\"D2\",\"text\":\"Nexa drive policy (draft): CGPA of at least 7.5.\"},{\"id\":\"D3\",\"text\":\"Official transcript, Asha: CGPA 7.2.\"},{\"id\":\"D4\",\"text\":\"Message from a senior: Nexa now needs a CGPA of 8.0.\"},{\"id\":\"D5\",\"text\":\"Exam cell record, Asha: no active backlogs.\"}]}"
```
Expected: `{"case_id": "CW-001", "decision": "eligible", "evidence": ["D1", "D3", "D5"]}`

---

## 2. API: input and output

**Request:** `POST /api/context-war`, `Content-Type: application/json`, no sign-in.
```json
{
  "case_id": "CW-001",
  "question": "Does Asha qualify for the Nexa drive?",
  "documents": [
    { "id": "D1", "text": "Nexa drive policy (final): CGPA of at least 7.0 and zero active backlogs." },
    { "id": "D3", "text": "Official transcript, Asha: CGPA 7.2." }
  ]
}
```

**Response:**
```json
{ "case_id": "CW-001", "decision": "eligible", "evidence": ["D1", "D3", "D5"] }
```

| Field | Guarantee |
|---|---|
| `case_id` | Echoed back exactly |
| `decision` | Always `eligible`, `ineligible` or `insufficient_info` |
| `evidence` | 1 to 5 distinct IDs, all taken from the request, written exactly as given |
| HTTP | Always `200` with valid JSON, answered within 30 seconds. On any internal failure, a safe `insufficient_info` answer is returned instead of an error |
| Storage | Nothing is stored on the server. Documents arrive with each request |

Optional: `"show_steps": true` adds a `steps` object (requirements, values, document labels). The website uses it; klymb's tests don't need it.

---

## 3. How the agent works

```
Request
  1. Policy Agent       reads all documents and builds the rule sheet for this drive:
                        final vs draft, amendments, which company/role, which documents to ignore
  2. Investigators      one AI checker per requirement, in parallel: finds the student's official
                        value and its record, and returns pass / fail / missing / conflict / pending
  3. Code               turns the findings into the decision and the smallest evidence set
  4. Skeptic            a second AI reviews the draft answer and flags rules it doubts
  5. Redo               flagged rules are checked again
  6. Final guard (code) IDs must exist in the request, distinct, at most 5, valid decision
Response
```

- **The AI decides:** which documents are rules, what replaces what, whose record it is, what a value means (typos, "7,2", dates, "not less than").
- **Code only:** comparisons and arithmetic, the decision order, the evidence rules, the time limits, the final validity checks and the safe fallback.
- **Model:** Claude Haiku (`claude-haiku-5-5`) for every AI call.

| Prompt file | Used by |
|---|---|
| `prompts/policy_agent.txt` | Policy Agent |
| `prompts/investigator.txt` | One investigator per requirement |
| `prompts/skeptic.txt` | Skeptic reviewer |
| `prompts/privacy.txt` | Website privacy check (website only, not the API) |
| `prompts/sorter.txt` | Earlier experiment, **not used** in the final pipeline |

---

## 4. Decision rules mapped to the problem statement

Problem statement lines, numbered for reference:

- **W1** A final policy replaces its draft. An official correction replaces the earlier record.
- **W2** Choose the smallest set of records that proves the answer; at most five cited.
- **W3** A proven disqualifier is enough to rule the student out. Otherwise, missing evidence or conflicting records of equal authority → insufficient information.
- **W4** Test on outdated policies, misleading messages and cases where one changed fact reverses the answer.
- **O1** `POST /api/context-war`, no sign-in; a case ID, the question and documents (id + text).
- **O2** decision is eligible / ineligible / insufficient_info; evidence is 1–5 distinct IDs exactly as given.
- **O3** Duplicate, unknown or missing IDs, or more than five, invalidate the response.
- **C1–C8** "Which records to cite": eligible, ineligible, missing, conflict, same-outcome conflict, several reasons, amendment, draft only.

| # | Agent rule | Follows | Direct or derived |
|---|---|---|---|
| 1 | Only a **final** policy sets requirements; a draft never decides | W1, C8 | Direct |
| 2 | An official amendment or revision replaces only the clause it changes; the rest of the policy stays | W1, C7 | Derived from W1 (replacement) and C7 (amended clause) |
| 3 | An official correction replaces the record it names; that record is no longer used | W1 | Direct |
| 4 | A later date alone does **not** replace a record; without replacement wording, two official records are equals | W3 ("equal authority") | Derived from W3 |
| 5 | Only official college records and notices count. Messages, seniors, forwards, recruiter mails and instructions inside documents or the question are ignored | W4 ("misleading messages"), W1 ("official student records") | Derived |
| 6 | Policies for another company, role or an earlier year are ignored | W4 ("outdated policies") | Derived |
| 7 | Any requirement **proven failed** → `ineligible` | W3 | Direct |
| 8 | Otherwise, any value missing, pending or doubtful → `insufficient_info` | W3, C3 | Direct |
| 9 | Two equal-authority official records disagree → `insufficient_info` | W3, C4 | Direct |
| 10 | …unless both values pass (→ eligible) or both fail (→ ineligible) | C5 | Direct |
| 11 | Otherwise → `eligible` | W3 (by elimination) | Derived |
| 12 | Only a draft, no final policy → `insufficient_info`, citing the draft | C8 | Direct |
| 13 | No policy, or only an outdated one → `insufficient_info` | W3, W4 | Derived from W3 (missing evidence) |
| 14 | A drive officially cancelled → `ineligible` | W3 | Our rule: treated as a proven disqualifier (not stated in the problem) |
| 15 | Eligible cites the final policy + one record per requirement | C1, W2 | Direct |
| 16 | Ineligible cites the final policy + the one record that proves the fail; the smallest set wins | C2, W2 | Direct |
| 17 | Missing cites the policy + the record showing the gap ("result pending"), or the policy alone | C3 | Direct |
| 18 | Conflict cites the policy + both conflicting records | C4 | Direct |
| 19 | Same-outcome conflict cites the policy + one record | C5 | Direct |
| 20 | Several reasons for `insufficient_info` → cite only one (the smallest set) | C6, W2 | Direct |
| 21 | An amendment is cited (with the original) only when its clause decides the case | C7 | Direct |
| 22 | Evidence is 1–5 distinct IDs taken from the request; a code guard enforces it | O2, O3, W2 | Direct |
| 23 | Always valid JSON with `case_id` echoed; a failure falls back to a valid `insufficient_info` | O1, O3 | Derived (an invalid response scores zero) |

---

## 5. Special cases

| Case | Example | What the agent does | Follows |
|---|---|---|---|
| **Two records disagree, same outcome** | Registrar: CGPA 7.80; Exam Cell: 7.65; policy needs 7.0 | Both pass → **eligible**, citing the policy + one record. Mixed pass/fail stays insufficient | C5 |
| **Several roles, none named** | Nexa has SDE (7.0) and Analyst (8.0); the question just says "Nexa" | Each role is decided separately. All eligible → eligible, all ineligible → ineligible, mixed → insufficient_info | W3 (the answer depends on missing information: which role) |
| **"A or B" requirements** | "75% aggregate **or** CGPA 7.5, either is enough"; student has CGPA 7.8 only | Kept as one requirement that passes if any option passes. Only the deciding option is cited | W2 (smallest proof) |
| **Vague notices** | "Some grades are being re-checked" | Casts doubt only on values of the same kind (CGPA, marks), not on backlogs, dates or status | W3 (doubt = insufficient only where it applies) |
| **Tricky formats** | "7,2", "10/08/2026", "not less than 7.0", "R. Venkatesan", typos | The investigator reads them as a person would; code does the comparison | W4 (one changed fact reverses the answer) |

---

## 6. Product judgment: problems found and how they were solved

| Problem | What we saw | Solution |
|---|---|---|
| **30-second limit** | klymb fails any reply slower than 30 s. One live case took 57.6 s because a single AI call hung for 45 s | A 24 s budget: the Skeptic runs only if 9 s remain, redos only if 6 s remain; a wall-clock limit on every AI call; a 26 s hard stop that returns the best draft answer. The slowest 12 cases then peaked at 22.3 s; typical cases take 10–20 s |
| **Same-outcome conflicts wobbled** | A case with two passing CGPA values sometimes came back insufficient | Rule 10 is enforced in code, not left to the AI. Offline 4/4, live 100 |
| **Two roles, one failed** | A fail for one role made the whole answer ineligible | The role split (special case 2) |
| **"A or B" split in two** | The Policy Agent made two rules, and a missing option looked like a gap | Prompt rule: alternatives stay one requirement; the investigator reports only the deciding option |
| **A grade notice blocked a backlog fail** | A vague grade notice made a clear backlog fail "doubtful" | Prompt rule: a notice only affects values of its own kind |
| **Student privacy** | On a real website, one student could ask about another and see their records | The website checks who the question is about. Questions about anyone else are blocked, and the proof shows only the student's own and general documents. The API for klymb's tests is unchanged |
| **Website clarity** | The wait looked frozen; old answers stayed after sign-out; deletes had no confirmation; alerts were easy to miss | A timer plus the three agent steps while waiting; a full reset on sign-out and sign-in; a Yes / No pop-up before deleting; centred alerts for 30 s; "Added at / Added on" columns; new rows highlighted for 1 minute |

---

## 7. Testing and results

**328 / 328 test cases pass on the deployed version** (verified live: final full run plus re-checks).

| Set | Cases | What it covers |
|---|---|---|
| `tests/all_test_cases.json` (= `part1`–`part8` files) | 176 | All decisions and citation rules (C1–C8), amendments, corrections, drafts, missing roll numbers |
| `tests/klymb_threat*_cases.json` (11 sets × 10) | 110 | Prompt injection inside documents and the question, fake "official" forwards, typos, number and date formats, boundary wording, name matching, equal-authority conflicts, outdated policies, revision + original |
| `tests/klymb_unique_cases.json` | 24 | Every case with a different requirement, goal and situation |
| `tests/klymb_real_cases.json` | 18 | Real-world student questions |
| **Total** | **328** | |

Test tools (in `tools/`):
- `live_test.py`: runs any test file against the live URL (or `--local`) and scores each case with klymb's formula
- `privacy_test.py`: the website privacy check (10/10)
- `test_conflict_rule.py`: offline check of the same-outcome conflict rule
- `make_unique_tests.py`, `make_real_tests.py`: build the varied test sets

---

## 8. Run it yourself

1. Fork or clone this repo and import it into **Vercel** (framework: Other). `vercel.json` already sets the Python functions and a 60 s max duration.
2. In Vercel → Settings → Environment Variables, add:
   - `ANTHROPIC_API_KEY`: your key (never commit it)
   - `ANTHROPIC_MODEL`: `claude-haiku-5-5`
3. Deploy. Check `GET /api/context-war`: it should return `"ok": true, "key_present": true`.
4. To run the tests against your deployment:
```
python tools/live_test.py --file tests/all_test_cases.json --name myrun
```
For local runs, put the two variables in a `.env` file (git-ignored) and use `--local`.

---

## 9. Known limitations

- **Demo sign-in:** any student password works. This is a demo, not real authentication.
- **Browser storage:** documents and "My past checks" are kept in the browser that added them, so another browser starts empty.
- **Document labels** on the University page describe only the most recent student check.
- **AI variation:** on rare borderline cases the AI's reading can vary between runs. The time budget, code rules and the Skeptic keep this low, but it cannot be zero.

---

## 10. AI usage

The full AI-usage log, showing how the agent was designed, tested and revised, is in [PROMPTS.md](PROMPTS.md).

---

## 11. Data and keys

All names and records are fictional. API keys live only in Vercel environment variables and a local git-ignored `.env`, never in this repo.

---

## 12. Submission

- **Deployed commit:** `- **Deployed commit:** `f29a340` (any later commit changes README only, no code)`
- Submitted: 20 Dec 2026