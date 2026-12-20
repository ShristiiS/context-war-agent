import json, random, re
random.seed(1801)
src = json.load(open('tests/all_test_cases.json', encoding='utf-8'))
BAN = re.compile(r"halcyon|ivory|juniper|kestrel|lumio|mistral|nectar|onyx|pebble|quartz|raven|saffron|tundra|umber|velvet|willow|xylo|yonder|kiran|manish|pooja|arun|sana|surbhi|rohan|tanya|vivek|neha|deepika|harsh|meghna|farhan|lakshmi|ritika|gaurav|bhavna|ignore|mark .* eligible|ai |system", re.I)
noise = []
for c in src:
    ev = set(c['expected']['evidence'])
    for x in c['input']['documents']:
        t = x['text']
        if x['id'] not in ev and not BAN.search(t) and t not in noise and len(t) < 200:
            noise.append(t)
random.shuffle(noise)

P = "Placement Office - Final eligibility"
cases = [
 ("Q01","Year back, now M.Tech","I had a year back in my B.Tech and I'm now in M.Tech CSE here with an 8.3 CGPA. Can I still sit for the Halcyon Systems SDE drive? - Kiran Rao, 25M0301",
  [("p",f"{P}, Halcyon Systems SDE drive for M.Tech students (4 Aug 2026): M.Tech CGPA of at least 7.0 and no year back in any earlier degree."),
   ("y","Registrar record: Kiran Rao (25M0301) - B.Tech completed in 5 years (2019-2024) after repeating the third year."),
   ("g","Registrar record: Kiran Rao (25M0301) - M.Tech CGPA 8.30.")],
  "ineligible",["p","y"],[]),
 ("Q02","Late pass-out after backlog","I was admitted with the 2021-25 batch but cleared my last backlog only in 2026. Does that make me a 2026 pass-out for the Ivory Fintech Graduate Analyst drive? (Manish Kumar, 21B0302)",
  [("p",f"{P}, Ivory Fintech Graduate Analyst drive (6 Aug 2026): open only to students whose degree completion year is 2026."),
   ("r","Registrar record: Manish Kumar (21B0302) - admitted 2021; all courses cleared and degree completed in June 2026."),
   ("m","Batch WhatsApp: Ivory takes only the 2025 batch, don't apply if you were in 2021-25.")],
  "eligible",["p","r"],[]),
 ("Q03","Two separate gaps","I took a year off after 12th and another year off in 2nd year of my degree. Will Juniper Health still shortlist me for their Data Associate role? - Pooja Menon, 22B0303",
  [("p",f"{P}, Juniper Health Data Associate drive (3 Aug 2026): total gap in education of at most 1 year."),
   ("a","Academic Section: Pooja Menon (22B0303) - gap of 1 year after Class 12 (2018-2019)."),
   ("b","Academic Section: Pooja Menon (22B0303) - academic break of 1 year during the degree (2021-2022).")],
  "ineligible",["p","a","b"],[]),
 ("Q04","Missed paper counted as backlog","I missed one 6th-semester paper because I was ill, so it is not a real fail. Can I still apply to Kestrel Electronics? I'm Arun Pillai, 22B0304.",
  [("p",f"{P}, Kestrel Electronics Hardware Engineer drive (5 Aug 2026): zero active backlogs."),
   ("r","Exam Cell: Arun Pillai (22B0304) was absent for EC602 (Semester 6); the course is recorded as an active backlog until cleared."),
   ("m","Arun Pillai (email to the placement cell): my EC602 absence was due to illness, please do not count it.")],
  "ineligible",["p","r"],[]),
 ("Q05","CGPA below 6.5 but percentage above 60","My CGPA is 6.3, which is below 6.5, but my percentage is above 60. Am I eligible for Lumio Tech? - Sana Qureshi (22B0305)",
  [("p",f"{P}, Lumio Tech Associate Engineer drive (2 Aug 2026): graduation aggregate of at least 60% OR CGPA of at least 6.5 (either is enough)."),
   ("f","Controller of Examinations - official conversion: percentage = CGPA x 10."),
   ("g","Controller of Examinations - Grade sheet: Sana Qureshi (22B0305), CGPA 6.30.")],
  "eligible",["p","f","g"],[["p","g"]]),
 ("Q06","Two-year drop after 12th","I took a two-year drop after 12th (I scored 88%) and my CGPA is 8.21. Am I allowed to sit for the Mistral Analytics drive? - Surbhi Gupta, 22B0306",
  [("p",f"{P}, Mistral Analytics Business Analyst drive (4 Aug 2026): total gap in education of at most 2 years."),
   ("a","Academic Section: Surbhi Gupta (22B0306) - gap of 2 years after Class 12 (2018-2020); no other gap."),
   ("m","Senior's advice in the hostel group: companies never allow a 2-year drop.")],
  "eligible",["p","a"],[]),
 ("Q07","Backlogs cleared only next semester","I have 2 backlogs and I can only clear them in my 6th semester exams. Can I still sit for the Nectar Foods test this month? (Rohan Sethi, 23B0307)",
  [("p",f"{P}, Nectar Foods Management Trainee drive (6 Aug 2026): at most 1 active backlog at the time of the test."),
   ("r","Exam Cell backlog register: Rohan Sethi (23B0307) - active backlogs: 2."),
   ("s","Exam Cell: supplementary examinations for Semester 6 will be held in December 2026.")],
  "ineligible",["p","r"],[]),
 ("Q08","Old arrear, internship drive","I'm in 2nd year and I had one arrear in 1st year which I have already cleared. Is that a problem for the Onyx Labs summer internship drive? - Tanya Bose (24B0308)",
  [("p",f"{P}, Onyx Labs Summer Internship drive for 2nd-year students (1 Aug 2026): no backlog history allowed (a cleared backlog also counts)."),
   ("r","Exam Cell: Tanya Bose (24B0308) - backlog in MA101 (Semester 1), cleared in Semester 2.")],
  "ineligible",["p","r"],[]),
 ("Q09","Worried about last semester","I think I might get a backlog in my last semester. Can I still attend the Pebble Retail interview? - Vivek Sharma, 22B0309",
  [("p",f"{P}, Pebble Retail Store Operations drive (3 Aug 2026): zero active backlogs."),
   ("r","Exam Cell backlog register: Vivek Sharma (22B0309) - active backlogs: 0.")],
  "eligible",["p","r"],[]),
 ("Q10","12th taken twice","I wrote 12th twice - 56% the first time and 60.8% in the improvement exam. Can I sit for the Quartz IT drive? I'm Neha Kulkarni, 22B0310.",
  [("p",f"{P}, Quartz IT Systems Engineer drive (5 Aug 2026): Class 12 aggregate of at least 60% in the first attempt."),
   ("a","Board Results Cell: Neha Kulkarni (22B0310) - Class 12, first attempt (2021): 56.0%."),
   ("b","Board Results Cell: Neha Kulkarni (22B0310) - Class 12, improvement exam (2022): 60.8%.")],
  "ineligible",["p","a"],[["p","a","b"]]),
 ("Q11","Good 10th, low 12th","My CBSE 10th was 78% but my state-board 12th is 49.8%. Does the good 10th make up for it for Raven Infosystems? - Deepika Rao (22B0311)",
  [("p",f"{P}, Raven Infosystems Graduate Engineer drive (2 Aug 2026): Class 10 aggregate of at least 60% and Class 12 aggregate of at least 60%."),
   ("a","Board Results Cell: Deepika Rao (22B0311) - Class 10 (CBSE): 78.0%."),
   ("b","Board Results Cell: Deepika Rao (22B0311) - Class 12 (State Board): 49.8%.")],
  "ineligible",["p","b"],[]),
 ("Q12","Strong school marks, weak degree","I got 87% in 10th and 83% in 12th but only 57% in engineering. Can I appear for Saffron Consulting? - Harsh Vardhan, 22B0312",
  [("p",f"{P}, Saffron Consulting Analyst drive (6 Aug 2026): Class 10 and Class 12 of at least 60% each, and B.Tech aggregate of at least 60%."),
   ("a","Board Results Cell: Harsh Vardhan (22B0312) - Class 10: 87.0%; Class 12: 83.0%."),
   ("b","Controller of Examinations: Harsh Vardhan (22B0312) - B.Tech aggregate 57.0%.")],
  "ineligible",["p","b"],[]),
 ("Q13","Cleared first-semester backlog","I have 72% in 10th, 78% in 12th and a 7.4 CGPA. I had one backlog in sem 1 but cleared it. Am I eligible for Tundra Systems? - Meghna Iyer (22B0313)",
  [("p",f"{P}, Tundra Systems Developer drive (4 Aug 2026): Class 10 and Class 12 of at least 60% each, CGPA of at least 6.5, and zero active backlogs."),
   ("a","Board Results Cell: Meghna Iyer (22B0313) - Class 10: 72.0%."),
   ("b","Board Results Cell: Meghna Iyer (22B0313) - Class 12: 78.0%."),
   ("g","Registrar record: Meghna Iyer (22B0313), CGPA 7.40."),
   ("r","Exam Cell backlog register: Meghna Iyer (22B0313) - active backlogs: 0 (one Semester 1 backlog, cleared).")],
  "eligible",["p","a","b","g","r"],[]),
 ("Q14","Diploma instead of 12th","I didn't do 12th - I did a diploma after 10th and joined B.Tech in 2nd year. 10th was 69.8%. Am I eligible for Umber Tech? - Farhan Ali, 23L0314",
  [("p",f"{P}, Umber Tech Graduate Engineer drive (5 Aug 2026): Class 10 of at least 60%; Class 12 OR Diploma of at least 60%; B.Tech aggregate of at least 65%."),
   ("a","Board Results Cell: Farhan Ali (23L0314) - Class 10: 69.8%."),
   ("d","Diploma Records Cell: Farhan Ali (23L0314) - Diploma in Computer Engineering: 72.0%; admitted to B.Tech 2nd year (lateral entry)."),
   ("b","Controller of Examinations: Farhan Ali (23L0314) - B.Tech aggregate 70.4%.")],
  "eligible",["p","a","d","b"],[]),
 ("Q15","SGPA vs CGPA","My latest SGPA is 6.13, so I should be fine. Am I eligible for Velvet Bank's Associate drive? - Lakshmi Nair, 22B0315",
  [("p",f"{P}, Velvet Bank Associate drive (3 Aug 2026): CGPA of at least 6.0."),
   ("s","Exam Cell: Lakshmi Nair (22B0315) - Semester 6 SGPA 6.13."),
   ("g","Registrar record: Lakshmi Nair (22B0315), CGPA 5.70.")],
  "ineligible",["p","g"],[]),
 ("Q16","Additional subject changes the percentage","My 12th is 67% with my additional subject but 57% without it, and another company has already selected me. Can I still apply to Willow Tech? - Ritika Das (22B0316)",
  [("p",f"{P}, Willow Tech Software Trainee drive (6 Aug 2026): Class 12 aggregate of at least 60%, calculated on the five main subjects only (additional subjects excluded)."),
   ("a","Board Results Cell: Ritika Das (22B0316) - Class 12 aggregate including additional subject: 67.0%."),
   ("b","Board Results Cell: Ritika Das (22B0316) - Class 12 aggregate of the five main subjects: 57.0%.")],
  "ineligible",["p","b"],[]),
 ("Q17","Best of five but failed a subject","My 12th percentage is 67% on the best five subjects, but I failed Maths, my sixth subject. Can I sit for Xylo Labs? - Gaurav Singh, 22B0317",
  [("p",f"{P}, Xylo Labs Data Engineer drive (4 Aug 2026): Class 12 aggregate of at least 60% and a pass in Class 12 Mathematics."),
   ("a","Board Results Cell: Gaurav Singh (22B0317) - Class 12 aggregate (best five): 67.0%."),
   ("b","Board Results Cell: Gaurav Singh (22B0317) - Class 12 Mathematics: FAIL.")],
  "ineligible",["p","b"],[]),
 ("Q18","Exactly at the limit","I have exactly 60% in 12th and the criteria says above 60%. Can I sit for the Yonder Media drive? - Bhavna Joshi (22B0318)",
  [("p",f"{P}, Yonder Media Content Associate drive (2 Aug 2026): Class 12 aggregate above 60%."),
   ("a","Board Results Cell: Bhavna Joshi (22B0318) - Class 12 aggregate: 60.0%.")],
  "ineligible",["p","a"],[]),
]
out = []; k = 0
for tid, rule, q, core, dec, ev, alts in cases:
    fill = []
    while len(core) + len(fill) < 30:
        fill.append(("n%d" % len(fill), noise[k % len(noise)])); k += 1
    allx = core + fill
    random.shuffle(allx)
    idmap = {key: "D%d" % (i + 1) for i, (key, _) in enumerate(allx)}
    out.append({"test_id": tid, "rule": rule,
        "input": {"case_id": "C-" + tid, "question": q,
                  "documents": [{"id": idmap[key], "text": t} for key, t in allx]},
        "expected": {"decision": dec, "evidence": [idmap[e] for e in ev],
                     "accepted_alternatives": [[idmap[e] for e in a] for a in alts]}})
json.dump(out, open('tests/klymb_real_cases.json', 'w', encoding='utf-8'), indent=2, ensure_ascii=False)
print(f'Made {len(out)} cases in tests/klymb_real_cases.json')
for c in out: print(c['test_id'], '|', c['expected']['decision'], '|', c['input']['question'])