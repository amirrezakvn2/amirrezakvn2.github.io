#!/usr/bin/env python3
"""Broad crawler for the jobs radar.

discover: for every organisation in the directory, open its website and find
          its jobs / vacancies / PhD pages (cached in pages.json).
scan:     open every cached jobs page and list postings whose titles match
          the user's topics (candidates.json). Claude then checks each one.

Usage:
  python3 radar_crawl.py discover DIRECTORY.json PAGES.json [--only-new] [--limit N]
  python3 radar_crawl.py discover-more DIRECTORY.json PAGES.json [--no-browser]
      (organisations with no jobs page yet: tries the sitemap, common careers paths, then a real browser)
  python3 radar_crawl.py scan DIRECTORY.json PAGES.json CANDIDATES.json [--no-browser] [--limit N]
      (internships / graduate programmes / PhDs)
  python3 radar_crawl.py scanproc DIRECTORY.json PAGES.json CANDIDATES.json [--no-browser] [--limit N]
      (process engineering and HSE / safety roles, companies only)
scan and scanproc read applicant-tracking-system feeds (Workday, SmartRecruiters, Greenhouse, Lever,
Recruitee, Personio, Workable) for complete job lists, plain HTML otherwise, and open pages that build
their list with JavaScript in headless Chromium (needs Node with the playwright package).
DIRECTORY.json: {"universities": {CC: [{name, web, ...}]}, "companies": {CC: [{name, web, ...}]}}
"""
import json, os, re, sys, time, threading, urllib.robotparser, collections
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlparse
import requests
from bs4 import BeautifulSoup

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36 jobs-radar/1.0"
TIMEOUT = 15
BROWSER_BUDGET = int(os.environ.get("BROWSER_BUDGET", "1500"))  # seconds of headless-browser time per scan
WORKERS = 32

JOBWORDS = re.compile(r"\b(jobs?|careers?|vacanc\w*|work(ing)? (with|for|at) us|join (us|our team)|open positions|job openings|opportunities|"
    r"stellen\w*|karriere|jobs? (und|&) karriere|emploi\w*|recrutement|carri[eè]res?|offres d'emploi|vacatures?|werken (bij|aan)|"
    r"lediga (tjänster|jobb)|jobba (hos|på) oss|ledige stillinger|jobb|stillinger|työpaikat|rekrytointi|avoimet työpaikat|"
    r"lavora con noi|posizioni aperte|bandi|concorsi|offerte di lavoro|empleo|trabaja con nosotros|ofertas de empleo|"
    r"praca|kariera|oferty pracy|rekrutacja|emprego|carreiras|oferte de (muncă|munca)|posturi vacante|cariere|"
    r"állás\w*|karrier|pracovní (místa|příležitosti)|kariéra|zamestnanie|natje[čc]aji|zaposlenje|konkurs\w*|"
    r"θέσεις|καριέρα|töökohad|karjäär|darbo skelbimai|karjera|vakances|darba piedāvājumi|starf|laus störf)\b", re.I)
PHDWORDS = re.compile(r"\b(ph\.?\s?d|doctoral|doctorate|doktorand\w*|promotion\w*|promovend\w*|doctorat\w*|th[eè]se|dottorato|"
    r"dottorand\w*|doctorado|doctorando|doutoramento|doktorat\w*|doktorski|doktori|väitöskirja|tohtori\w*|forskarutbild\w*|"
    r"doktorgrad|ph\.d\.|early.stage researcher|msca|marie (sk[lł]odowska.)?curie)\b", re.I)
INTERNWORDS = re.compile(r"\b(intern\w*|trainee\w*|graduate|praktik\w*|praktikum|werkstudent\w*|working student|stage|stagiaire|"
    r"alternan\w*|tirocin\w*|stagist\w*|pr[aá]cticas|becari\w*|estágio|stagiu|staż\w*|praktykant\w*|gyakornok|stáž\w*|"
    r"sommarjobb|summer (job|intern)|student(job| job| assistant)|"
    r"early careers?|young professional|career starter|einstieg)\b", re.I)
TOPIC = re.compile(r"(energ|wind|solar|photovolt|\bpv\b|hydrogen|wasserstoff|hydrog|électroly|electroly|power|strom|électri|"
    r"elektr|electric|grid|netz|réseau|thermal|thermo|heat|wärme|chaleur|calore|calor|turbin|mechanic|mechanik|mécani|meccanic|"
    r"mecánic|maschinenbau|machine learning|deep learning|artificial intelligence|\bai\b|\bki\b|data scien|digital twin|"
    r"digitaler zwilling|jumeau numérique|predictive|condition monitoring|zustandsüberwach|anomal|reliab|zuverlässig|fault|"
    r"diagnos|prognos|forecast|prognose|battery|batter|storage|speicher|stockage|heat pump|wärmepumpe|district heat|fernwärme|"
    r"fluid|cfd|combust|verbrennung|nuclear|kernenergie|fusion|offshore|renewable|erneuerbar|renouvelable|rinnovabil|renovable|"
    r"sustainab|climate|klima|decarbon|carbon capture|ccs|emission|biomass|biogas|geotherm|hydropower|wasserkraft|hydro|"
    r"smart grid|microgrid|converter|inverter|power electronics|leistungselektronik|process engineering|verfahrenstechnik|"
    r"simulation|optimi[sz]|control|regelung|automation|robot|sensor|scada|vibration|structural|fatigue|materials? (science|eng))", re.I)
ATS = re.compile(r"(myworkdayjobs\.com|successfactors|jobs\.sap\.com|varbi\.com|jobbnorge\.no|personio\.|softgarden\.|smartrecruiters\.com|"
    r"teamtailor\.com|greenhouse\.io|lever\.co|recruitee\.com|workable\.com|taleo\.net|icims\.com|jobvite\.com|join\.com|"
    r"academictransfer\.com|jobs\.ac\.uk|academicpositions\.|euraxess|webcruiter|reachmee|jobylon|emply\.|hr-manager\.net|"
    r"umantis\.com|dvinci|onlyfy|b-ite\.|rexx-systems|concludis|milchundzucker|haufe|refline|oracle(cloud)?\.com/.+/(hcm|candidate))", re.I)

_local = threading.local()
_robots = {}
_robots_lock = threading.Lock()

def _fix_enc(r, *a, **k):
    # requests falls back to ISO-8859-1 when the server names no charset, which garbles UTF-8 titles
    if "charset" not in r.headers.get("content-type", "").lower():
        try: r.content.decode("utf-8"); r.encoding = "utf-8"
        except Exception: pass
    return r

def sess():
    s = getattr(_local, "s", None)
    if s is None:
        s = requests.Session(); s.headers["User-Agent"] = UA; s.headers["Accept-Language"] = "en,*;q=0.5"
        s.hooks["response"].append(_fix_enc)
        _local.s = s
    return s

def allowed(url):
    p = urlparse(url); root = f"{p.scheme}://{p.netloc}"
    with _robots_lock:
        rp = _robots.get(root)
    if rp is None:
        rp = urllib.robotparser.RobotFileParser()
        try:
            r = sess().get(root + "/robots.txt", timeout=10)
            if r.status_code == 200: rp.parse(r.text.splitlines())
            elif r.status_code == 429 or r.status_code >= 500: rp.parse(["User-agent: *", "Disallow: /"])  # can't read the rules now: stay away this run
            else: rp.parse([])
        except Exception:
            rp.parse([])
        with _robots_lock:
            _robots[root] = rp
    try:
        return rp.can_fetch(UA, url)
    except Exception:
        return True

def get(url):
    if not url.startswith("http"): url = "https://" + url
    if not allowed(url): return None, "robots"
    try:
        r = sess().get(url, timeout=TIMEOUT, allow_redirects=True)
        if r.status_code >= 400: return None, f"http {r.status_code}"
        if "html" not in r.headers.get("content-type", "html"): return None, "not html"
        return r, None
    except Exception as e:
        return None, type(e).__name__

def links(r):
    soup = BeautifulSoup(r.text[:3_000_000], "lxml")
    out = []
    for a in soup.find_all("a", href=True):
        t = " ".join(a.get_text(" ", strip=True).split())[:200]
        h = urljoin(r.url, a["href"].strip())
        if h.startswith("http"): out.append((t, h))
    return out, soup

def discover_one(org, kind):
    r, err = get(org["web"])
    if not r: return {"err": err}
    ls, soup = links(r)
    want = PHDWORDS if kind == "universities" else INTERNWORDS
    cands = {}
    for t, h in ls:
        s = 0
        hay = t + " " + urlparse(h).path.replace("-", " ").replace("_", " ").replace("/", " ")
        if JOBWORDS.search(hay): s += 2
        if want.search(hay): s += 2
        if ATS.search(h): s += 3
        if s: cands[h] = max(cands.get(h, 0), s)
    pages = [h for h, _ in sorted(cands.items(), key=lambda x: -x[1])[:4]]
    # second hop: the best careers page often links to the real job list / an ATS
    for h in pages[:2]:
        if ATS.search(h): continue
        r2, _ = get(h)
        if not r2: continue
        for t, h2 in links(r2)[0]:
            hay = t + " " + urlparse(h2).path.replace("-", " ").replace("/", " ")
            if ATS.search(h2) or (JOBWORDS.search(hay) and want.search(hay)) or re.search(r"(all|open|current|search|view) (jobs|positions|vacancies)|stellenangebote|offres|vacatures|lediga", hay, re.I):
                if h2 not in pages and len(pages) < 7: pages.append(h2)
    return {"pages": pages, "ats": sorted({urlparse(p).netloc for p in pages if ATS.search(p)}), "checked": time.strftime("%Y-%m-%d")}

def iter_orgs(directory):
    for kind in ("universities", "companies", "proc"):
        for cc, lst in directory.get(kind, {}).items():
            for o in lst:
                if o.get("web"): yield ("companies" if kind == "proc" else kind), cc, o

def key(o): return urlparse(o["web"] if o["web"].startswith("http") else "https://" + o["web"]).netloc.lower().removeprefix("www.")

def discover(dir_path, pages_path, only_new=False, limit=None):
    directory = json.load(open(dir_path))
    try: cache = json.load(open(pages_path))
    except Exception: cache = {}
    todo = [(k, cc, o) for k, cc, o in iter_orgs(directory) if not (only_new and key(o) in cache)]
    if limit: todo = todo[:limit]
    t0 = time.time(); n = 0
    with ThreadPoolExecutor(WORKERS) as ex:
        fut = {ex.submit(discover_one, o, k): (k, cc, o) for k, cc, o in todo}
        for f in as_completed(fut):
            k, cc, o = fut[f]
            try: res = f.result()
            except Exception as e: res = {"err": type(e).__name__}
            cache[key(o)] = {"name": o["name"], "cc": cc, "kind": k, **res}
            n += 1
            if n % 200 == 0:
                json.dump(cache, open(pages_path, "w"), ensure_ascii=False)
                print(f"{n}/{len(todo)} {time.time()-t0:.0f}s", file=sys.stderr)
    json.dump(cache, open(pages_path, "w"), ensure_ascii=False)
    ok = sum(1 for v in cache.values() if v.get("pages"))
    print(f"discovered job pages for {ok}/{len(cache)} organisations in {time.time()-t0:.0f}s", file=sys.stderr)

def scan_one(entry):
    want = PHDWORDS if entry["kind"] == "universities" else INTERNWORDS
    found = []; seen = set(); js = 0
    for p in entry.get("pages", []):
        r, err = get(p)
        if not r: continue
        ls, soup = links(r)
        if len(ls) < 15: js += 1
        for t, h in ls:
            if not t or len(t) < 12 or h in seen: continue
            if want.search(t) and TOPIC.search(t):
                seen.add(h); found.append({"title": t, "url": h, "page": p})
        # postings shown as headings/list items without their own link text
        for el in soup.find_all(["h2", "h3", "h4", "li", "td"])[:2000]:
            t = " ".join(el.get_text(" ", strip=True).split())
            if 12 <= len(t) <= 220 and want.search(t) and TOPIC.search(t) and t not in seen:
                a = el.find("a", href=True)
                h = urljoin(r.url, a["href"]) if a else p
                if h in seen: continue
                seen.add(t); seen.add(h); found.append({"title": t, "url": h, "page": p})
    return found, js

def scan(dir_path, pages_path, out_path):
    cache = json.load(open(pages_path))
    todo = [(k, v) for k, v in cache.items() if v.get("pages")]
    out = []; jsorgs = []; t0 = time.time()
    with ThreadPoolExecutor(WORKERS) as ex:
        fut = {ex.submit(scan_one, v): (k, v) for k, v in todo}
        for f in as_completed(fut):
            k, v = fut[f]
            try: found, js = f.result()
            except Exception: continue
            if js and not found: jsorgs.append({"org": v["name"], "cc": v["cc"], "pages": v["pages"][:2]})
            for x in found[:15]:
                out.append({"org": v["name"], "cc": v["cc"], "kind": v["kind"], **x})
    json.dump({"scanned": len(todo), "candidates": out, "maybe_javascript": jsorgs}, open(out_path, "w"), ensure_ascii=False, indent=1)
    print(f"scanned {len(todo)} organisations in {time.time()-t0:.0f}s: {len(out)} candidate postings, "
          f"{len(jsorgs)} pages that may need a browser", file=sys.stderr)

PROCWORDS = re.compile(r"((?<!business )(?<!sales )process(es)?[ -]+(engineer|engineering|safety|technolog|design|ingenieur)|"
    r"process ?safety|technical safety|loss prevention|hazop|\bpsm\b|\bh\.?s\.?e\.?(q|s)?\b|\be\.?h\.?s\.?\b|\bq\.?h\.?s\.?e\.?\b|\bshe\b|\bsheq\b|"
    r"health,? (and|&) safety|safety (engineer|manager|lead|officer|specialist|advisor|adviser|expert|coordinator)|occupational (health|safety)|"
    r"environment(al)?,? health|fire (and|&) gas|functional safety|\bsil\b|atex|"
    r"verfahrensingenieur\w*|verfahrenstechni\w*|prozessingenieur\w*|prozesstechni\w*|prozesssicherheit|anlagensicherheit|sicherheitsingenieur\w*|"
    r"arbeitssicherheit|fachkraft f(ü|ue)r arbeitssicherheit|umweltschutz|"
    r"ing[ée]nieur\w* (des |en )?proc[ée]d[ée]s|ing[ée]nieur\w* (hse|qhse|s[ée]curit[ée])|responsable (hse|qhse|s[ée]curit[ée])|animateur hse|charg[ée] hse|pr[ée]venteur|"
    r"ingegnere di processo|ingegnere (di )?processo|tecnico (di )?processo|rspp|\baspp\b|responsabile (hse|sicurezza)|ingegnere (della )?sicurezza|"
    r"ingenier[oa] de procesos?|ingenier[oa] (de )?seguridad|t[ée]cnic[oa] (de )?(prl|prevenci[oó]n)|prevenci[oó]n de riesgos|"
    r"procesingenieur|procestechnolo\w*|veiligheidskundige|preventieadviseur|"
    r"procesingeni(ø|o)r|prosessingeni(ø|o)r|processingenj(ö|o)r|processtekni\w*|arbetsmilj(ö|o)ingenj(ö|o)r|hms[- ]?(ingeni(ø|o)r|r(å|a)dgiver|leder|koordinator)|"
    r"prosessi-?insin(ö|o)(ö|o)ri|ty(ö|o)turvallisuus|"
    r"in(ż|z)ynier\w* (ds\.? )?proces\w*|in(ż|z)ynier\w* (ds\.? )?bhp|specjalista ds\.? bhp|\bbhp\b|"
    r"engenheir[oa] de processos?|seguran(ç|c)a do trabalho|inginer (de )?proces|inginer ssm|\bssm\b|"
    r"procesn(í|i) in(ž|z)en(ý|y)r|technolog procesu|bozp|folyamatm(é|e)rn(ö|o)k|munkav(é|e)delm\w*|"
    r"μηχανικ(ός|ος) διεργασιών|ασφάλειας και υγείας)", re.I)
JUNIOR = re.compile(r"\b(intern\w*|internship|trainee\w*|praktik\w*|praktikum|werkstudent\w*|working student|student\w*|stage|stagiaire|"
    r"alternan\w*|apprentice\w*|ausbildung|azubi|tirocin\w*|stagist\w*|pr[aá]cticas|becari\w*|est[aá]gio|stagiu|sta(ż|z)\w*|"
    r"graduate|thesis|masterarbeit|bachelorarbeit|abschlussarbeit|th[eè]se|tesi|tfm|tfg|exjobb|ph\.?d|doktorand\w*|summer job)\b", re.I)
SENIOR = re.compile(r"\b(senior|sr\.?|lead|principal|head|manager|staff|expert|chief|leiter\w*|responsable|responsabile|jefe|"
    r"kierownik|starszy|vanhempi|ervaren|erfahren\w*|confirm[ée]|specialist|spezialist\w*)\b", re.I)

def scan_one_proc(entry):
    found = []; seen = set(); js = 0
    for p in entry.get("pages", []):
        r, err = get(p)
        if not r: continue
        ls, soup = links(r)
        if len(ls) < 15: js += 1
        cand = [(t, h) for t, h in ls]
        for el in soup.find_all(["h2", "h3", "h4", "li", "td"])[:2000]:
            t = " ".join(el.get_text(" ", strip=True).split())
            a = el.find("a", href=True)
            cand.append((t, urljoin(r.url, a["href"]) if a else p))
        for t, h in cand:
            if not t or not (10 <= len(t) <= 200) or h in seen or t in seen: continue
            if PROCWORDS.search(t) and not JUNIOR.search(t):
                seen.add(h); seen.add(t)
                found.append({"title": t, "url": h, "page": p, "senior": bool(SENIOR.search(t))})
    return found, js

def scanproc(dir_path, pages_path, out_path):
    cache = json.load(open(pages_path))
    todo = [(k, v) for k, v in cache.items() if v.get("pages") and v.get("kind") == "companies"]
    out = []; jsorgs = []; t0 = time.time()
    with ThreadPoolExecutor(WORKERS) as ex:
        fut = {ex.submit(scan_one_proc, v): (k, v) for k, v in todo}
        for f in as_completed(fut):
            k, v = fut[f]
            try: found, js = f.result()
            except Exception: continue
            if js and not found: jsorgs.append({"org": v["name"], "cc": v["cc"], "pages": v["pages"][:2]})
            for x in found[:20]:
                out.append({"org": v["name"], "cc": v["cc"], **x})
    out.sort(key=lambda x: not x["senior"])
    json.dump({"scanned": len(todo), "candidates": out, "maybe_javascript": jsorgs}, open(out_path, "w"), ensure_ascii=False, indent=1)
    print(f"scanned {len(todo)} companies in {time.time()-t0:.0f}s: {len(out)} process/HSE postings "
          f"({sum(x['senior'] for x in out)} marked senior), {len(jsorgs)} pages that may need a browser", file=sys.stderr)

# ---------------------------------------------------------------- job-system feeds
# Many employers host their job list on an applicant-tracking system that builds the page with
# JavaScript. These systems publish the same list as JSON/XML for their careers widgets; reading
# that gives every posting, not just the first screen.
import subprocess, tempfile, os, random
from urllib.parse import parse_qs
TERMS = {
    "energy": ["intern", "student", "praktikum", "trainee", "graduate", "phd", "stage"],
    "proc": ["process", "HSE", "EHS", "safety", "Verfahrens", "Prozess", "Arbeitssicherheit", "procédés"],
}
_wd_locks = {}; _wd_last = {}; _wd_g = threading.Lock()
def _wd_post(api, body):
    host = urlparse(api).netloc
    with _wd_g:
        lk = _wd_locks.setdefault(host, threading.Lock())
    for attempt in range(5):
        with lk:
            wait = _wd_last.get(host, 0) + 1.0 - time.time()
            if wait > 0: time.sleep(wait)
            _wd_last[host] = time.time()
        try:
            r = sess().post(api, json=body, timeout=TIMEOUT, headers={"Accept": "application/json", "Content-Type": "application/json"})
        except Exception:
            time.sleep(2 * (attempt + 1)); continue
        if r.status_code == 429:
            if attempt >= 2: return None
            time.sleep(3 * (attempt + 1)); continue
        if r.status_code != 200: return None
        try: return r.json()
        except Exception: return None
    return None

def _json(url, **kw):
    try:
        r = sess().get(url, timeout=TIMEOUT, headers={"Accept": "application/json"}, **kw)
        return r.json() if r.status_code == 200 else None
    except Exception:
        return None

def ats_kind(url):
    h = urlparse(url).netloc.lower()
    for k in ("myworkdayjobs.com", "greenhouse.io", "lever.co", "recruitee.com", "jobs.personio.", "workable.com", "teamtailor.com"):
        if k in h and not (k == "teamtailor.com" and (h == "teamtailor.com" or h.split(".")[0] in ("www", "app", "tt", "career"))): return k
    return None

def ats_jobs(url, mode):
    """All postings behind an applicant-tracking-system URL as [(title, url, location)], or None if unsupported."""
    k = ats_kind(url); u = urlparse(url); seg = [x for x in u.path.split("/") if x]; out = []
    try:
        if k == "myworkdayjobs.com":
            m = re.match(r"([^.]+)\.(wd\d+)\.myworkdayjobs\.com", u.netloc)
            seg = [x for x in seg if not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", x)]
            if not m or not seg: return None
            tenant, wd = m.groups(); site = seg[0]
            base = f"https://{tenant}.{wd}.myworkdayjobs.com"
            api = f"{base}/wday/cxs/{tenant}/{site}/jobs"
            if not allowed(api): return None
            seen = set()
            for term in TERMS[mode]:
                off = 0
                while off < 100:
                    d = _wd_post(api, {"appliedFacets": {}, "limit": 20, "offset": off, "searchText": term})
                    if not d: break
                    jp = d.get("jobPostings") or []
                    for j in jp:
                        path = j.get("externalPath", "")
                        if path in seen: continue
                        seen.add(path); out.append((j.get("title", ""), f"{base}/{site}{path}", j.get("locationsText", "")))
                    off += 20
                    if off >= (d.get("total") or 0) or not jp: break
            return out
        if k == "smartrecruiters.com":
            cid = parse_qs(u.query).get("company", [None])[0] or (seg[0] if seg else None)
            if not cid: return None
            for term in TERMS[mode]:
                d = _json(f"https://api.smartrecruiters.com/v1/companies/{cid}/postings", params={"q": term, "limit": 100})
                for j in (d or {}).get("content", []):
                    loc = j.get("location") or {}
                    out.append((j.get("name", ""), f"https://jobs.smartrecruiters.com/{cid}/{j.get('id')}", ", ".join(x for x in [loc.get("city"), loc.get("country")] if x)))
            return list(dict.fromkeys(out))
        if k == "greenhouse.io":
            if not seg: return None
            tok = seg[0] if seg[0] != "embed" else parse_qs(u.query).get("for", [None])[0]
            if not tok: return None
            for host in ("boards-api.greenhouse.io", "boards-api.eu.greenhouse.io"):
                if not allowed(f"https://{host}/v1/boards/{tok}/jobs"): continue
                d = _json(f"https://{host}/v1/boards/{tok}/jobs")
                if d and d.get("jobs") is not None:
                    return [(j.get("title", ""), j.get("absolute_url", ""), (j.get("location") or {}).get("name", "")) for j in d["jobs"]]
            return None
        if k == "lever.co":
            if not seg: return None
            api = ("https://api.eu.lever.co" if ".eu." in u.netloc else "https://api.lever.co") + f"/v0/postings/{seg[0]}?mode=json"
            if not allowed(api): return None
            time.sleep(1)  # Lever asks for one request per second
            d = _json(api)
            if not isinstance(d, list): return None
            return [(j.get("text", ""), j.get("hostedUrl", ""), (j.get("categories") or {}).get("location", "")) for j in d]
        if k == "recruitee.com":
            if not allowed(f"https://{u.netloc}/api/offers/"): return None
            d = _json(f"https://{u.netloc}/api/offers/")
            if not d: return None
            return [(j.get("title", ""), j.get("careers_url", ""), j.get("location", "")) for j in d.get("offers", [])]
        if k == "jobs.personio.":
            if not allowed(f"https://{u.netloc}/xml"): return None
            r = sess().get(f"https://{u.netloc}/xml", timeout=TIMEOUT)
            if r.status_code != 200: return None
            soup = BeautifulSoup(r.text, "xml")
            tx = lambda x, n: (x.find(n).get_text(strip=True) if x.find(n) else "")
            return [(tx(x, "name"), f"https://{u.netloc}/job/{tx(x, 'id')}", tx(x, "office")) for x in soup.find_all("position")]
        if k == "teamtailor.com":
            rss = f"https://{u.netloc}/jobs.rss"
            if not allowed(rss): return None
            r = sess().get(rss, timeout=TIMEOUT)
            if r.status_code != 200: return None
            soup = BeautifulSoup(r.content, "xml"); out = []
            for it in soup.find_all("item"):
                t = it.find("title"); l = it.find("link")
                locs = [x.get_text(" ", strip=True) for x in it.find_all(re.compile(r"(^|:)(city|location)$"))]
                out.append((t.get_text(strip=True) if t else "", l.get_text(strip=True) if l else "", ", ".join(dict.fromkeys(x for x in locs if x))))
            return out
        if k == "workable.com":
            if "apply.workable.com" not in u.netloc or not seg: return None
            if not allowed(f"https://apply.workable.com/api/v1/widget/accounts/{seg[0]}"): return None
            d = _json(f"https://apply.workable.com/api/v1/widget/accounts/{seg[0]}")
            if not d: return None
            return [(j.get("title", ""), j.get("url", ""), ", ".join(x for x in [j.get("city"), j.get("country")] if x)) for j in d.get("jobs", [])]
    except Exception:
        return None
    return None

# ---------------------------------------------------------------- browser rendering
RENDER_JS = r"""
const {chromium}=require('playwright');const fs=require('fs');
const [inp,out,conc]=process.argv.slice(2);const urls=JSON.parse(fs.readFileSync(inp,'utf8'));const res={};
(async()=>{const b=await chromium.launch();const ctx=await b.newContext({userAgent:'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36 jobs-radar/1.0',locale:'en-GB'});
 await ctx.route('**/*',r=>['image','media','font'].includes(r.request().resourceType())?r.abort():r.continue());
 let i=0;const work=async()=>{while(i<urls.length){const u=urls[i++];const p=await ctx.newPage();
  try{await p.goto(u,{timeout:25000,waitUntil:'domcontentloaded'});await p.waitForLoadState('networkidle',{timeout:8000}).catch(()=>{});
   for(const t of ['Accept all','Accept All','Alle akzeptieren','Tout accepter','Accetta tutti','Aceptar todo','Accept'])
     {const bt=p.getByRole('button',{name:t,exact:false}).first();if(await bt.isVisible().catch(()=>false)){await bt.click({timeout:1500}).catch(()=>{});break}}
   await p.waitForTimeout(1500);
   for(let k=0;k<3;k++){await p.mouse.wheel(0,4000);await p.waitForTimeout(500)}
   res[u]=await p.evaluate(()=>{const A=[...document.querySelectorAll('a[href]')].map(a=>[(a.innerText||a.textContent||'').replace(/\s+/g,' ').trim().slice(0,200),(typeof a.href==='string'?a.href:'')]);
     const H=[...document.querySelectorAll('h2,h3,h4,li,td,[class*=title],[class*=job]')].slice(0,3000).map(e=>{const a=e.querySelector('a[href]');return[(e.innerText||'').replace(/\s+/g,' ').trim().slice(0,220),(a&&typeof a.href==='string')?a.href:'']});
     return {url:location.href,a:A,h:H}});
  }catch(e){res[u]={err:String(e).slice(0,80)}}finally{await p.close().catch(()=>{})}}};
 await Promise.all(Array.from({length:+conc||6},work));await b.close();fs.writeFileSync(out,JSON.stringify(res));})();
"""
def render(urls, conc=6, timeout=1800):
    """Open pages in headless Chromium (Node Playwright) and return {url: {url, a:[[text,href]], h:[[text,href]]}}."""
    urls = [u for u in dict.fromkeys(urls) if allowed(u)]
    if not urls: return {}
    d = tempfile.mkdtemp(); js = os.path.join(d, "render.js"); i = os.path.join(d, "in.json"); o = os.path.join(d, "out.json")
    open(js, "w").write(RENDER_JS); json.dump(urls, open(i, "w"))
    try:
        subprocess.run(["node", js, i, o, str(conc)], timeout=timeout, cwd=d, capture_output=True)
        return json.load(open(o))
    except Exception as e:
        print("render failed:", type(e).__name__, file=sys.stderr); return {}

# ---------------------------------------------------------------- matching
def matcher(mode, kind):
    if mode == "proc":
        return lambda t: bool(PROCWORDS.search(t)) and not JUNIOR.search(t)
    want = PHDWORDS if kind == "universities" else INTERNWORDS
    return lambda t: bool(want.search(t)) and bool(TOPIC.search(t))

def pick(pairs, ok, page, found, seen):
    for t, h in pairs:
        t = " ".join(str(t).split())
        if not (10 <= len(t) <= 220): continue
        h = h if isinstance(h, str) and h else page
        if t in seen or (h != page and h in seen): continue
        if ok(t):
            seen.add(t); seen.add(h); found.append({"title": t, "url": h, "page": page})

def scan_entry(entry, mode):
    """Read one organisation's jobs pages: job-system feeds first, plain HTML otherwise.
    Returns (found, pages that need a browser)."""
    kind = entry.get("kind", "companies")
    ok = matcher(mode, kind); found = []; seen = set(); need = []
    done = set()
    for p in entry.get("pages", []):
        if ats_kind(p):
            u = urlparse(p); sk = (u.netloc, ([x for x in u.path.split("/") if x and not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", x)] or [""])[0])
            if sk in done: continue
            done.add(sk)
        jobs = ats_jobs(p, mode) if ats_kind(p) else None
        if jobs is not None:
            for t, h, loc in jobs:
                tt = " ".join(str(t).split())
                if tt and ok(tt) and h not in seen:
                    seen.add(h); found.append({"title": tt, "url": h, "page": p, "location": loc, "via": "feed"})
            continue
        r, err = get(p)
        if not r:
            if err and err.startswith("http 403"): need.append(p)
            continue
        ls, soup = links(r)
        n0 = len(found)
        pick(ls, ok, p, found, seen)
        pick([(" ".join(el.get_text(" ", strip=True).split()), (urljoin(r.url, el.find("a", href=True)["href"]) if el.find("a", href=True) else p))
              for el in soup.find_all(["h2", "h3", "h4", "li", "td"])[:2000]], ok, p, found, seen)
        if len(ls) < 25 or ATS.search(p) or (len(found) == n0 and re.search(r"(iframe|data-reactroot|__NEXT_DATA__|ng-app|vue|window\.__)", r.text[:200000], re.I)):
            need.append(p)
    return found, need

def scan2(dir_path, pages_path, out_path, mode, render_on=True, limit=None):
    cache = json.load(open(pages_path))
    todo = [(k, v) for k, v in cache.items() if v.get("pages") and (mode != "proc" or v.get("kind") == "companies")]
    if limit: todo = todo[:limit]
    out = []; needs = {}; t0 = time.time(); per = {}
    random.shuffle(todo)
    with ThreadPoolExecutor(WORKERS) as ex:
        fut = {ex.submit(scan_entry, v, mode): (k, v) for k, v in todo}
        for n, f in enumerate(as_completed(fut), 1):
            k, v = fut[f]
            try: found, need = f.result()
            except Exception: continue
            per[k] = found
            for p in need: needs[p] = k
            if n % 500 == 0: print(f"{n}/{len(todo)} read, {sum(map(len, per.values()))} matches so far, {time.time()-t0:.0f}s", file=sys.stderr)
    print(f"feeds+html done: {sum(map(len, per.values()))} matches; {len(needs)} pages to open in a browser", file=sys.stderr)
    if render_on and needs:
        # open pages in chunks so a slow batch never loses the others; stop at the time budget
        order = sorted(needs, key=lambda u: (0 if ATS.search(u) else 1 if JOBWORDS.search(urlparse(u).path.replace("-", " ").replace("/", " ")) else 2))
        R = {}; tb = time.time()
        for i in range(0, len(order), 96):
            left = BROWSER_BUDGET - (time.time() - tb)
            if left < 120: print(f"browser budget used: opened {i}/{len(order)} pages", file=sys.stderr); break
            R.update(render(order[i:i+96], conc=10, timeout=min(600, left)))
            print(f"browser: {min(i+96, len(order))}/{len(order)} pages opened, {time.time()-tb:.0f}s", file=sys.stderr, flush=True)
        for p, d in R.items():
            if not isinstance(d, dict) or "a" not in d: continue
            k = needs[p]; v = cache[k]; ok = matcher(mode, v.get("kind", "companies"))
            found = per.setdefault(k, []); seen = {x["url"] for x in found} | {x["title"] for x in found}
            n0 = len(found)
            pick(d["a"], ok, p, found, seen); pick(d["h"], ok, p, found, seen)
            for x in found[n0:]: x["via"] = "browser"
    jsorgs = []
    for k, v in todo:
        f = per.get(k, [])
        for x in f[:40]:
            out.append({"org": v["name"], "cc": v["cc"], "kind": v.get("kind"), **x})
    if mode == "proc":
        for x in out: x["senior"] = bool(SENIOR.search(x["title"]))
        out.sort(key=lambda x: not x["senior"])
    json.dump({"scanned": len(todo), "mode": mode, "candidates": out, "maybe_javascript": jsorgs}, open(out_path, "w"), ensure_ascii=False, indent=1)
    vias = collections.Counter(x.get("via", "html") for x in out)
    print(f"scanned {len(todo)} organisations in {time.time()-t0:.0f}s: {len(out)} candidate postings from {sum(1 for f in per.values() if f)} organisations ({dict(vias)})", file=sys.stderr)

# ---------------------------------------------------------------- better discovery
COMMON = ["careers", "career", "jobs", "en/careers", "en/jobs", "karriere", "de/karriere", "jobs-karriere", "stellenangebote", "karriere/stellenangebote",
          "carrieres", "fr/carrieres", "rejoignez-nous", "emplois", "lavora-con-noi", "it/lavora-con-noi", "careers/jobs", "en/career",
          "trabaja-con-nosotros", "empleo", "vacatures", "werken-bij", "jobb", "karriar", "lediga-jobb", "ledige-stillinger", "rekrytointi",
          "kariera", "praca", "carreiras", "en/about-us/careers", "about/careers", "company/careers", "join-us", "work-with-us"]
def discover_more_one(org, kind):
    web = org["web"] if org["web"].startswith("http") else "https://" + org["web"]
    root = "{0.scheme}://{0.netloc}/".format(urlparse(web)); pages = []
    # sitemap
    try:
        r = sess().get(root + "sitemap.xml", timeout=10)
        if r.status_code == 200:
            locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r.text[:3_000_000])
            sub = [l for l in locs if l.endswith(".xml")][:5]
            for sm in sub:
                try:
                    r2 = sess().get(sm, timeout=10)
                    if r2.status_code == 200: locs += re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r2.text[:3_000_000])
                except Exception: pass
            jl = [l for l in locs if JOBWORDS.search(urlparse(l).path.replace("-", " ").replace("/", " ").replace("_", " "))]
            jl.sort(key=lambda l: (l.count("/"), len(l)))
            pages += jl[:3]
    except Exception: pass
    if len(pages) < 2:
        for c in COMMON:
            u = root + c
            if not allowed(u): continue
            try: r = sess().get(u, timeout=8, allow_redirects=True)
            except Exception: continue
            if r.status_code == 200 and "html" in r.headers.get("content-type", "html") and urlparse(r.url).path.strip("/") != "":
                pages.append(r.url)
                if len(pages) >= 2: break
    return list(dict.fromkeys(pages))

def discover_more(dir_path, pages_path, render_on=True):
    directory = json.load(open(dir_path)); cache = json.load(open(pages_path))
    todo = [(k, cc, o) for k, cc, o in iter_orgs(directory) if not cache.get(key(o), {}).get("pages") and cache.get(key(o), {}).get("err") in (None, "http 403", "http 404")]
    t0 = time.time(); got = 0; missing = []
    with ThreadPoolExecutor(WORKERS) as ex:
        fut = {ex.submit(discover_more_one, o, k): (k, cc, o) for k, cc, o in todo}
        for f in as_completed(fut):
            k, cc, o = fut[f]
            try: pages = f.result()
            except Exception: pages = []
            if pages:
                cache[key(o)] = {"name": o["name"], "cc": cc, "kind": k, "pages": pages, "how": "sitemap/common path", "checked": time.strftime("%Y-%m-%d")}; got += 1
            else: missing.append((k, cc, o))
    print(f"sitemap/common paths: jobs pages for {got}/{len(todo)} in {time.time()-t0:.0f}s", file=sys.stderr)
    json.dump(cache, open(pages_path, "w"), ensure_ascii=False)
    if render_on and missing:
        homes = {(o["web"] if o["web"].startswith("http") else "https://" + o["web"]): (k, cc, o) for k, cc, o in missing}
        R = {}; got2 = 0; hl = list(homes)
        for i in range(0, len(hl), 160):
          R = render(hl[i:i+160], conc=8, timeout=900)
          for u, d in R.items():
              if not isinstance(d, dict) or "a" not in d: continue
              k, cc, o = homes[u]
              want = PHDWORDS if k == "universities" else INTERNWORDS
              c = {}
              for t, h in d["a"]:
                  if not isinstance(h, str) or not h.startswith("http"): continue
                  hay = t + " " + urlparse(h).path.replace("-", " ").replace("_", " ").replace("/", " ")
                  sc = (2 if JOBWORDS.search(hay) else 0) + (2 if want.search(hay) else 0) + (3 if ATS.search(h) else 0)
                  if sc: c[h] = max(c.get(h, 0), sc)
              pages = [h for h, _ in sorted(c.items(), key=lambda x: -x[1])[:4]]
              if pages:
                  cache[key(o)] = {"name": o["name"], "cc": cc, "kind": k, "pages": pages, "how": "browser", "checked": time.strftime("%Y-%m-%d")}; got2 += 1
          json.dump(cache, open(pages_path, "w"), ensure_ascii=False)
          print(f"browser: {min(i+160,len(hl))}/{len(hl)} homepages, {got2} jobs pages so far", file=sys.stderr, flush=True)
        print(f"browser: jobs pages for {got2}/{len(homes)} more", file=sys.stderr)
    json.dump(cache, open(pages_path, "w"), ensure_ascii=False)
    print(f"now {sum(1 for v in cache.values() if v.get('pages'))}/{len(cache)} organisations have a jobs page", file=sys.stderr)

if __name__ == "__main__":
    a = sys.argv[1:]
    if a[0] == "discover":
        lim = int(a[a.index("--limit") + 1]) if "--limit" in a else None
        discover(a[1], a[2], "--only-new" in a, lim)
    elif a[0] == "discover-more":
        discover_more(a[1], a[2], "--no-browser" not in a)
    elif a[0] in ("scan", "scanproc"):
        lim = int(a[a.index("--limit") + 1]) if "--limit" in a else None
        scan2(a[1], a[2], a[3], "proc" if a[0] == "scanproc" else "energy", "--no-browser" not in a, lim)
