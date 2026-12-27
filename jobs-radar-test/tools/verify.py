"""Rules-only checker for the jobs radar test (no AI).

Usage: python3 verify.py energy|proc CANDIDATES.json OUT.json

Reads the crawler's candidate titles, opens every posting (respecting robots.txt),
and keeps the ones that, by fixed rules, look open, European and the right kind of
role. Writes the same {"updated", "jobs"} format the board reads.
"""
import json, re, sys, time, html
from datetime import date, datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse
from bs4 import BeautifulSoup
import radar_crawl as rc

TODAY = date.today()
WORKERS = 16

EUROPE = {
    "AL": "Albania", "AT": "Austria", "BA": "Bosnia and Herzegovina", "BE": "Belgium", "BG": "Bulgaria",
    "CH": "Switzerland", "CY": "Cyprus", "CZ": "Czech Republic", "DE": "Germany", "DK": "Denmark",
    "EE": "Estonia", "ES": "Spain", "FI": "Finland", "FR": "France", "GB": "United Kingdom", "UK": "United Kingdom",
    "GR": "Greece", "HR": "Croatia", "HU": "Hungary", "IE": "Ireland", "IS": "Iceland", "IT": "Italy",
    "LI": "Liechtenstein", "LT": "Lithuania", "LU": "Luxembourg", "LV": "Latvia", "ME": "Montenegro",
    "MK": "North Macedonia", "MT": "Malta", "NL": "Netherlands", "NO": "Norway", "PL": "Poland",
    "PT": "Portugal", "RO": "Romania", "RS": "Serbia", "SE": "Sweden", "SI": "Slovenia", "SK": "Slovakia",
    "XK": "Kosovo", "MD": "Moldova",
}
NAME2CC = {v.lower(): k for k, v in EUROPE.items()}
NAME2CC.update({"deutschland": "DE", "germany": "DE", "england": "GB", "scotland": "GB", "wales": "GB", "great britain": "GB",
                "united kingdom": "GB", "españa": "ES", "italia": "IT", "nederland": "NL", "the netherlands": "NL",
                "österreich": "AT", "schweiz": "CH", "suisse": "CH", "svizzera": "CH", "sverige": "SE", "norge": "NO",
                "danmark": "DK", "suomi": "FI", "polska": "PL", "czechia": "CZ", "belgique": "BE", "belgië": "BE"})
NON_EUROPE = re.compile(
    r"\b(united states|usa|u\.s\.a?\.?|canada|mexico|brazil|brasil|chile|peru|colombia|argentina|india|china|japan|korea|"
    r"singapore|malaysia|indonesia|vietnam|thailand|philippines|australia|new zealand|south africa|nigeria|egypt|morocco|"
    r"saudi|emirates|uae|dubai|abu dhabi|qatar|doha|oman|kuwait|bahrain|israel|turkey|türkiye|kazakhstan|"
    r"texas|california|houston|redmond|boston|new york|chicago|seattle|shanghai|beijing|mumbai|bangalore|bengaluru|pune|"
    r"chennai|hyderabad|sydney|melbourne|perth|toronto|montreal|calgary|são paulo|sao paulo|santiago|vallenar|riyadh|tokyo|"
    r"iowa|ohio|michigan|illinois|the u\.s\.|san francisco|los angeles|denver|atlanta|dallas|miami|pittsburgh|detroit|apac|asia|americas|latam|mena|north america|south america|africa|middle east)\b", re.I)
ROLE_WORD = re.compile(
    r"(engineer|ingenieur|ingénieur|ingegner|ingenier|inženýr|inżynier|manager|specialist|spezialist|spécialiste|"
    r"advisor|adviser|berater|consultant|coordinator|koordinator|officer|expert|experte|lead|leiter|head|director|"
    r"responsable|responsabile|fachkraft|referent|sachbearbeiter|supervisor|inspector|partner|analyst|scientist|"
    r"technolog|professional|praktik|intern|werkstudent|student|trainee|graduate|ph\.?d|doktorand|doctoral|"
    r"researcher|position|stage|tirocin|becari|prácticas|stagiaire|(m/w/d)|(w/m/d)|(f/m/d)|(m/f/d)|(h/f)|(f/h))", re.I)
JOB_URL = re.compile(r"(job|career|karriere|vacanc|vacature|stellen|position|opening|recruit|offre|emploi|empleo|lavora|"
                     r"ledige|stilling|tjanst|työpaik|praca|oferta|apply|bewerb|/o/|/j/|requisition|req)", re.I)
APPLY = re.compile(r"(apply|application|bewerb|postuler|candidat|candidatur|solicitar|inscr|ansök|søk|sollicit|aplikuj|"
                   r"hae |haku|submit your)", re.I)

CLOSED = re.compile(
    r"(no longer (available|accepting|active|open)|position (has been )?filled|(job|posting|vacancy|advert) (has )?(expired|closed)|"
    r"applications? (are |is )?(now )?closed|this (job|position|vacancy) is closed|nicht mehr (verfügbar|aktiv|besetzbar)|"
    r"stellenanzeige ist (leider )?nicht mehr|bereits besetzt|n'est plus (disponible|en ligne)|offre (expirée|pourvue)|"
    r"annuncio (scaduto|non più)|posizione chiusa|oferta (cerrada|caducada)|vacature is gesloten|tjänsten är tillsatt)", re.I)

DEADLINE_KW = re.compile(
    r"(application deadline|deadline|closing date|apply by|apply before|applications? close|last date|"
    r"bewerbungsfrist|einsendeschluss|bewerbungsschluss|date limite|scadenza|fecha l[ií]mite|plazo|"
    r"sista ansökningsdag|søknadsfrist|ansøgningsfrist|sluitingsdatum|reageren voor|hakuaika päättyy|termin)", re.I)
MONTHS = {m: i + 1 for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                         "september", "october", "november", "december"])}
MONTHS.update({m[:3]: i for m, i in list(MONTHS.items())})
MONTHS.update({"januar": 1, "februar": 2, "märz": 3, "mai": 5, "juni": 6, "juli": 7, "oktober": 10, "dezember": 12,
               "janvier": 1, "février": 2, "mars": 3, "avril": 4, "juin": 6, "juillet": 7, "août": 8, "septembre": 9,
               "octobre": 10, "novembre": 11, "décembre": 12, "gennaio": 1, "febbraio": 2, "marzo": 3, "aprile": 4,
               "maggio": 5, "giugno": 6, "luglio": 7, "agosto": 8, "settembre": 9, "ottobre": 10, "dicembre": 12,
               "enero": 1, "febrero": 2, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "septiembre": 9,
               "octubre": 10, "noviembre": 11, "diciembre": 12})
MON = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE_RES = [
    (re.compile(r"\b(20\d\d)-(\d{1,2})-(\d{1,2})\b"), lambda m: (int(m[1]), int(m[2]), int(m[3]))),
    (re.compile(r"\b(\d{1,2})[./](\d{1,2})[./](20\d\d)\b"), lambda m: (int(m[3]), int(m[2]), int(m[1]))),
    (re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th|\.)?\s+({MON})\.?,?\s+(20\d\d)\b", re.I), lambda m: (int(m[3]), MONTHS[m[2].lower()], int(m[1]))),
    (re.compile(rf"\b({MON})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d\d)\b", re.I), lambda m: (int(m[3]), MONTHS[m[1].lower()], int(m[2]))),
]

def find_date(s):
    best = None
    for rx, f in DATE_RES:
        for m in rx.finditer(s):
            try:
                d = date(*f(m))
            except Exception:
                continue
            if best is None or m.start() < best[0]:
                best = (m.start(), d)
    return best[1] if best else None

def deadline_from_text(text):
    for m in DEADLINE_KW.finditer(text):
        d = find_date(text[m.end(): m.end() + 80])
        if d:
            return d
    return None

# ---------------------------------------------------------------- role rules
ENERGY_EXCLUDE = re.compile(
    r"(thesis|masterarbeit|bachelorarbeit|abschlussarbeit|exjobb|examensarbete|tesi\b|mémoire|afstudeer|"
    r"post-?doc|ausbildung|apprentice|azubi|lehrling|duales? studium|dual stud|senior|"
    r"(bachelor|master)'?s? (programme|program|degree|course)|msc programme|admission|bandi|vernetzung|webinar|"
    r"\bevent\b|open day|summer school|scholarship(?! phd))", re.I)
OFF_TOPIC = re.compile(
    r"\b(hr|human resources|personal\w*|marketing|sales|vertrieb|finance|finanz\w*|accounting|buchhaltung|legal|recht|jurist|"
    r"communications?|kommunikation|ux|ui|graphic|grafik|recruit\w*|procurement|einkauf|controlling|business control|"
    r"social media|customer service|kundenservice|tax|steuer|audit|compliance officer|office|büro|assistenz)\b", re.I)
TOPIC = re.compile(
    r"(energ|wind|solar|photovolt|\bpv\b|hydrogen|wasserstoff|batter|grid|netz|power|strom|electric|elektr|thermal|heat|wärme|"
    r"combustion|turbine|mechanic|maschinenbau|fluid|cfd|renewable|erneuerbar|sustainab|nachhaltig|carbon|ccs|nuclear|fusion|"
    r"machine learning|deep learning|\bml\b|\bai\b|artificial intelligence|digital twin|predictive maintenance|"
    r"condition monitoring|reliability|data-driven|data science|forecast|storage|speicher|district heating|fernwärme|"
    r"heat pump|wärmepumpe|bioenerg|biomass|hydro|engineering|ingenieur)", re.I)
ML = re.compile(r"(machine learning|deep learning|\bml\b|\bai\b|artificial intelligence|digital twin|predictive maintenance|"
                r"condition monitoring|anomaly|data-driven|data science|neural|forecast|surrogate|physics-informed|phm)", re.I)
ETYPES = [
    ("PhD", re.compile(r"(\bph\.?d|doctoral|doktorand|promotion|dottorato|doctorat|doctorado|doktor|early stage researcher|"
                       r"\besr\b|\bdc\d|doctoral candidate|promovend|doktorgrad|tohtorikoulutettava|stipendiat)", re.I)),
    ("Working student", re.compile(r"(werkstudent|working student|student assistant|studentische|student job|studentjob|"
                                   r"studentmedarbeider|studentmedarbejder|student worker)", re.I)),
    ("Graduate programme", re.compile(r"(graduate|trainee|young professional|einstiegsprogramm|absolvent|"
                                      r"jeune diplômé|neolaureat|recién titulad)", re.I)),
    ("Internship", re.compile(r"(intern\b|internship|praktik|\bstage\b|stagiaire|tirocin|prácticas|becari|praktyk|"
                              r"\binterns?hip|summer student|placement)", re.I)),
]

PROC_EXCLUDE = re.compile(
    r"(intern\b|internship|praktik|werkstudent|working student|student|trainee|graduate|apprentice|ausbildung|azubi|"
    r"thesis|masterarbeit|\bstage\b|stagiaire|tirocin|prácticas|becari|junior|technician|techniker|technicien|"
    r"operator|bediener|sales|vertrieb|software|\bit\b|business process|food safety|data protection|cyber|"
    r"product safety|it security|informationssicherheit|duales|bachelor|counsel|lawyer|jurist)", re.I)
STORY = re.compile(r"(^[A-ZÀ-Ý][\w'-]+( [A-ZÀ-Ý][\w'-]+)?( \(\d+\))?\s*,\s)|meeting with|\bmeet \w+|interview with|"
                   r"\bstory\b|\bhopes\b|^department:", re.I)
PTYPES = [
    ("Process safety", re.compile(r"(process safety|prozesssicherheit|anlagensicherheit|sécurité des procédés|seguridad de procesos|"
                                  r"\bpsm\b|hazop|\bsil\b|functional safety|funktionale sicherheit|technical safety|loss prevention|"
                                  r"fire (&|and) gas|\batex\b|seveso|comah|explosionsschutz)", re.I)),
    ("HSE / safety", re.compile(r"(\bhse|\behs|\bshe\b|qhse|hseq|sheq|ehsq|health,? (and|&) safety|\bh&s\b|safety|"
                                r"arbeitssicherheit|sicherheitsingenieur|sicherheitsfachkraft|fachkraft für arbeitssicherheit|"
                                r"arbeitsschutz|prevenci[oó]n|\brspp|\baspp|\bbhp\b|arbetsmiljö|veiligheid|sécurité|sicurezza|"
                                r"seguridad|umweltschutz|environment(al)? health)", re.I)),
    ("Process engineering", re.compile(r"(process|prozess|verfahren|procédé|procesos|processo|proces|procestechnolog)", re.I)),
]
SENIORITY = [("Head", r"\b(head|leiter\w*|director|direktor|responsable|responsabile|jefe)\b"),
             ("Principal", r"\bprincipal\b"), ("Lead", r"\b(lead|teamlead|team lead|lider)\b"),
             ("Manager", r"\b(manager|managerin)\b"), ("Senior", r"\b(senior|sr\.?)\b"),
             ("Experienced", r"\b(expert|specialist|spezialist|consultant|berater|advisor|experienced)\b")]

# ---------------------------------------------------------------- page reading
def text_of(x):
    return " ".join(BeautifulSoup(html.unescape(x or ""), "lxml").get_text(" ").split()) if x else ""

def jobposting(soup):
    for s in soup.find_all("script", type=re.compile("ld\\+json", re.I)):
        try:
            d = json.loads(s.string or s.get_text())
        except Exception:
            continue
        stack = [d]
        while stack:
            x = stack.pop()
            if isinstance(x, list):
                stack += x
            elif isinstance(x, dict):
                t = x.get("@type")
                if t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t):
                    return x
                stack += [v for v in x.values() if isinstance(v, (list, dict))]
    return None

def ld_location(jp):
    locs = jp.get("jobLocation") or []
    if isinstance(locs, dict):
        locs = [locs]
    for l in locs:
        a = (l or {}).get("address") or {}
        if isinstance(a, str):
            return a, None
        c = a.get("addressCountry")
        if isinstance(c, dict):
            c = c.get("name") or c.get("identifier")
        return a.get("addressLocality") or "", (c or "").strip()
    return "", None

def to_cc(c):
    if not c:
        return None
    c = c.strip()
    if len(c) == 2:
        return c.upper()
    if len(c) == 3 and c.upper() in ("DEU", "FRA", "ITA", "ESP", "NLD", "BEL", "AUT", "CHE", "GBR", "SWE", "NOR", "DNK",
                                     "FIN", "POL", "PRT", "IRL", "CZE", "USA", "IND", "CHN", "CAN", "BRA"):
        return {"DEU": "DE", "FRA": "FR", "ITA": "IT", "ESP": "ES", "NLD": "NL", "BEL": "BE", "AUT": "AT", "CHE": "CH",
                "GBR": "GB", "SWE": "SE", "NOR": "NO", "DNK": "DK", "FIN": "FI", "POL": "PL", "PRT": "PT", "IRL": "IE",
                "CZE": "CZ"}.get(c.upper(), "XX")
    return NAME2CC.get(c.lower(), "XX")

def iso(d):
    return d.isoformat() if d else "not stated"

LANG = {"en": "English", "de": "German", "fr": "French", "it": "Italian", "es": "Spanish", "nl": "Dutch", "sv": "Swedish",
        "no": "Norwegian", "nb": "Norwegian", "da": "Danish", "fi": "Finnish", "pl": "Polish", "pt": "Portuguese",
        "cs": "Czech", "sk": "Slovak", "hu": "Hungarian", "ro": "Romanian", "el": "Greek", "et": "Estonian",
        "lv": "Latvian", "lt": "Lithuanian", "sl": "Slovenian", "hr": "Croatian"}
EMP = {"FULL_TIME": "full-time", "PART_TIME": "part-time", "INTERN": "internship", "TEMPORARY": "fixed-term",
       "CONTRACTOR": "contract", "PER_DIEM": "contract", "OTHER": "not stated"}

def check(c):
    """Open one candidate and return (record, reason) — record None when dropped."""
    url = c["url"]
    r, err = rc.get(url)
    if err == "robots":
        return None, "robots.txt disallows"
    if r is None:
        return None, f"page did not load ({err})"
    soup = BeautifulSoup(r.content[:3_000_000], "lxml")
    jp = jobposting(soup)
    for t in soup(["script", "style", "noscript", "svg"]):
        t.decompose()
    body = " ".join(soup.get_text(" ").split())
    if CLOSED.search(body[:20000]):
        return None, "page says closed"
    title = c["title"]
    loc_city, loc_c, desc, deadline, emp, salary = c.get("location", ""), None, "", None, "", ""
    if jp:
        title = text_of(jp.get("title")) or title
        city, cty = ld_location(jp)
        loc_city = city or loc_city
        loc_c = cty
        desc = text_of(jp.get("description"))
        vt = str(jp.get("validThrough") or "")[:10]
        try:
            deadline = date.fromisoformat(vt) if vt else None
        except ValueError:
            deadline = None
        e = jp.get("employmentType")
        emp = ", ".join(EMP.get(x, str(x).lower()) for x in (e if isinstance(e, list) else [e])) if e else ""
        bs = jp.get("baseSalary")
        if isinstance(bs, dict):
            v = bs.get("value")
            if isinstance(v, dict):
                lo, hi, unit = v.get("minValue"), v.get("maxValue"), v.get("unitText", "")
                amt = f"{lo}–{hi}" if lo and hi and lo != hi else (lo or hi or v.get("value") or "")
                if amt:
                    salary = f"{bs.get('currency', '')} {amt} {str(unit).lower()}".strip()
    if not desc:
        m = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
        desc = (m.get("content") or "").strip() if m else ""
        if len(desc) < 60:
            desc = body[:1500]
    if deadline is None:
        deadline = deadline_from_text(body[:30000])
    if deadline and deadline < TODAY:
        return None, "deadline passed"
    if len(body) < 300 and not jp:
        return None, "page needs a browser to read (left out in the rules-only test)"
    if not jp:
        if len(title) > 120 or not ROLE_WORD.search(title) or STORY.search(title):
            return None, "not a job ad (menu or article text)"
        if not (JOB_URL.search(urlparse(url).path + "?" + urlparse(url).query) or rc.ats_kind(url)) or not APPLY.search(body):
            return None, "not a job ad (no job address or apply option)"
    # where
    hay_loc = " ".join([loc_city or "", loc_c or "", title])
    if NON_EUROPE.search(hay_loc):
        return None, "outside Europe"
    cc = to_cc(loc_c) if loc_c else None
    if cc and cc not in EUROPE:
        return None, "outside Europe"
    cc = cc or c.get("cc")
    country = EUROPE.get(cc, cc or "")
    city = re.sub(r"^[A-Z]{2}\s*-\s*", "", (loc_city or "").split(",")[0].strip())
    location = f"{city}, {country}" if city and country and city.lower() != country.lower() else (country or city or "not stated")
    lang = LANG.get(((soup.html or {}).get("lang") or "en")[:2].lower(), "not stated") if soup.html else "not stated"
    details = re.sub(r"\s+", " ", desc).strip()
    details = (details[:280].rsplit(" ", 1)[0] + "…") if len(details) > 280 else details
    host = urlparse(r.url).netloc.removeprefix("www.")
    rec = {"title": title.strip()[:200], "org": c["org"], "location": location, "deadline": iso(deadline),
           "paid": salary or "not stated", "duration": emp or "not stated", "contract": emp or "not stated",
           "language": lang, "details": details or "not stated", "requirements": "see posting",
           "source": f"Rules-only test → {host}", "url": r.url if r.url.startswith("https") else url,
           "found": datetime.now(timezone.utc).isoformat(timespec="seconds"), "status": "open",
           "statusNote": f"Auto-checked {TODAY}: page loads" + (f", closes {deadline}" if deadline else "")
                         + (" (structured job data)" if jp else " (page text only)")}
    return (rec, body[:4000]), None

def classify_energy(c, rec, body):
    t = rec["title"]
    if ENERGY_EXCLUDE.search(t):
        return None, "thesis/postdoc/apprenticeship/senior/not a job"
    typ = next((n for n, rx in ETYPES if rx.search(t)), None)
    if not typ:
        return None, "not an internship, working-student, graduate or PhD title"
    hay = t + " " + rec["details"] + " " + body[:1500]
    if c.get("kind") == "universities":
        if not TOPIC.search(t + " " + rec["details"]):
            return None, "PhD/position outside energy, mechanical or ML topics"
    elif OFF_TOPIC.search(t):
        return None, "off-topic department (HR, sales, finance…)"
    ml = bool(ML.search(t + " " + rec["details"]))
    cats = {"PhD": ["phd"], "Working student": ["intern"], "Internship": ["intern"], "Graduate programme": ["grad"]}[typ][:]
    if ml: cats.append("ml")
    if re.search(r"mechanic|maschinenbau|turbine|fluid|cfd|thermal", hay, re.I): cats.append("mech")
    if re.search(r"wind|solar|photovolt|hydrogen|renewable|erneuerbar|biomass|hydro", hay, re.I): cats.append("renew")
    if re.search(r"energ|power|grid|strom|heat|wärme|batter|storage", hay, re.I): cats.append("energy")
    tags = list(dict.fromkeys(m.group(0).lower() for m in TOPIC.finditer(t + " " + rec["details"])))[:4]
    rec.update({"type": typ, "cats": cats, "mlFit": ml, "role": typ, "tags": tags or [typ.lower()]})
    return rec, None

def classify_proc(c, rec, body):
    t = rec["title"]
    if PROC_EXCLUDE.search(t):
        return None, "intern/junior/technician/IT/sales or other non-fit"
    typ = next((n for n, rx in PTYPES if rx.search(t)), None)
    if not typ:
        return None, "not a process, HSE or process-safety title"
    if typ == "Process engineering" and not re.search(r"engineer|ingenieur|ingénieur|ingegner|ingenier|technolog|manager|"
                                                       r"lead|specialist|spezialist|expert|leiter|engineering", t, re.I):
        return None, "process title but not an engineering role"
    sen = next((n for n, rx in SENIORITY if re.search(rx, t, re.I)), None)
    yrs = re.search(r"(\d{1,2})\s*\+?\s*(years|jahre|ans|anni|años|jaar|år)", body[:6000], re.I)
    sen = sen or ("Experienced" if yrs and int(yrs.group(1)) >= 3 else "not stated")
    req = f"{yrs.group(1)}+ years (from posting)" if yrs else "see posting"
    tags = [x for x in ["refinery", "pharma", "chemical", "hydrogen", "HAZOP", "SIL", "ATEX", "EPC", "LNG", "cement",
                        "steel", "water", "food", "battery"] if re.search(re.escape(x), t + " " + rec["details"], re.I)][:4]
    rec.update({"type": typ, "seniority": sen, "requirements": req, "role": typ,
                "topFit": sen in ("Senior", "Lead", "Principal", "Manager", "Head") and rec["language"] == "English",
                "tags": tags or [typ.split(" ")[0].lower()]})
    return rec, None

def slug(*xs):
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", " ".join(xs).lower())).strip("-")[:90]

def main():
    mode, src, out = sys.argv[1], sys.argv[2], sys.argv[3]
    cands = json.load(open(src))["candidates"]
    seen, uniq = set(), []
    for c in cands:
        k = (c["url"], c["title"].lower())
        if c["url"] in seen or k in seen:
            continue
        seen |= {c["url"], k}
        uniq.append(c)
    t0 = time.time()
    with ThreadPoolExecutor(WORKERS) as ex:
        res = list(ex.map(lambda c: (c, *safe(c)), uniq))
    jobs, reasons, keys = [], {}, set()
    for c, got, why in res:
        if got:
            rec, body = got
            rec, why = (classify_energy if mode == "energy" else classify_proc)(c, rec, body)
            if rec:
                k = (rec["title"].lower(), rec["org"].lower(), rec["location"].lower())
                if k in keys:
                    why = "duplicate"
                else:
                    keys.add(k)
                    rec["id"] = slug(rec["org"], rec["title"], rec["location"].split(",")[0])
                    jobs.append(rec)
                    continue
        reasons[why] = reasons.get(why, 0) + 1
    stats = {"candidates": len(cands), "checked": len(uniq), "kept": len(jobs), "dropped": reasons,
             "seconds": round(time.time() - t0)}
    json.dump({"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "jobs": jobs, "stats": stats},
              open(out, "w"), ensure_ascii=False, indent=1)
    print(json.dumps(stats, ensure_ascii=False, indent=1))

def safe(c):
    try:
        return check(c)
    except Exception as e:
        return None, f"error: {type(e).__name__}"

if __name__ == "__main__":
    main()
