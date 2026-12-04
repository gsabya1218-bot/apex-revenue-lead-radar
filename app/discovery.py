"""High-precision discovery queue for urgent commercial data-gap signals.

This script only discovers candidates. It does not claim a buyer requirement:
public evidence must be reviewed against RESEARCH_STANDARD.md before P1/P2 status.
"""
import os, re, sys, time, json, logging, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html import unescape
from contextlib import closing
from email.utils import parsedate_to_datetime
import psycopg2
from app.buyer_personas import BUYER_DISCOVERY_QUERIES, buyer_role_map, classify_buyer_signal

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("apex-discovery")

# Queries are intentionally centered on documented data/intelligence failure plus
# a commercial consequence, not generic expansion, hiring, or partnership news.
REGIONS = [
    ("United States", "US", "US:en"),
    ("Ireland", "IE", "IE:en"),
    ("Germany", "DE", "DE:en"),
    ("France", "FR", "FR:en"),
    ("Netherlands", "NL", "NL:en"),
    ("Belgium", "BE", "BE:en"),
    ("Switzerland", "CH", "CH:en"),
    ("Italy", "IT", "IT:en"),
    ("Spain", "ES", "ES:en"),
    ("Sweden", "SE", "SE:en"),
    ("Denmark", "DK", "DK:en"),
    ("Norway", "NO", "NO:en"),
    ("Finland", "FI", "FI:en"),
    ("Austria", "AT", "AT:en"),
]
QUERY_THEMES = [
    '"data quality" OR "data gaps" OR "incomplete data" company revenue margin',
    '"market intelligence" OR "competitive intelligence" data missing OR fragmented OR outdated',
    '"historical data" unavailable OR incomplete company customer product pricing',
    '"supplier visibility" OR "supply chain visibility" data gaps disruption manufacturer',
    '"pricing data" OR "customer data" fragmented OR unreliable company margin',
    '"missed deals" OR "missed acquisition targets" data M&A intelligence',
    '"manual data collection" OR "spreadsheet" data delays company decision',
    '"market data" unavailable OR unreliable launch expansion company',
]
ACTION = re.compile(r"\b(faces|facing|reports|reported|warns|warned|struggles|struggling|"
                    r"unable|cannot|can't|lacks|missing|delayed|delays|disrupted|"
                    r"disruption|shortfall|missed|fails|failure|failed|"
                    r"announces|announced|launches|launched|acquires|acquired|seeking|looking|hiring|requires|requiring|needs|searching|"
                    r"expands|expanded|cuts|cut|restructures|restructuring)\b", re.I)
DATA_GAP = re.compile(r"\b(data gap|data gaps|data quality|incomplete data|missing data|"
                      r"fragmented data|outdated data|stale data|unavailable data|"
                      r"historical data|market intelligence|competitive intelligence|"
                      r"customer data|pricing data|supplier visibility|manual data|"
                      r"data access|data reliability|inaccurate data|CAGR|market sizing|consumer insights|market data|external data|competitive benchmarking|research brief|consultant required|consulting project|market research)\b", re.I)
BUSINESS_PAIN = re.compile(r"\b(revenue|margin|profit|market share|customer churn|"
                           r"lost sales|missed deals|acquisition|launch|expansion|"
                           r"supplier|supply chain|capacity|pricing|regulatory deadline|"
                           r"competitive|customer demand|forecast|market entry|product launch|category growth|pricing pressure|portfolio strategy|new geography|commercial deadline|project timeline)\b", re.I)
GENERIC = {"company","business","group","manufacturer","industry","market","report",
           "study","research","analysis","sector","supplier","startup","firm","the",
           "a","an","us","europe","european","american","global","new","major","leading"}

def clean(s):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()

def parse_date(value):
    if not value: return None
    try: return parsedate_to_datetime(value).date()
    except Exception:
        try: return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
        except Exception: return None

def extract_company(title):
    match = ACTION.search(title)
    if not match: return None
    candidate = re.sub(r"^(breaking|exclusive|update)\s*:?\s*", "", title[:match.start()].strip(" -:|,.'\""), flags=re.I)
    words = candidate.split()
    if not 1 <= len(words) <= 6 or len(candidate) > 70: return None
    if any(w.lower().strip(".,:") in GENERIC for w in words[:2]): return None
    if not any(any(ch.isupper() for ch in w[1:]) or w.isupper() for w in words): return None
    return candidate

def fetch(region, gl, ceid, query):
    params = {"q": f"({query}) when:7d -UK -'United Kingdom' -India",
              "hl":"en-US","gl":gl,"ceid":ceid}
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent":"ApexMetricsRevenueRadar/2.0"})
    with urllib.request.urlopen(req, timeout=25) as response: root = ET.fromstring(response.read())
    rows=[]
    for item in root.findall("./channel/item"):
        title=clean(item.findtext("title")); link=(item.findtext("link") or "").strip()
        desc=clean(item.findtext("description")); pub=item.findtext("pubDate") or ""
        src=item.find("source")
        if title and link: rows.append((title,link,desc,pub,clean(src.text if src is not None else "Google News"),region))
    return rows


LINKEDIN_THEMES = [
    ('site:linkedin.com/posts ("seeking" OR "looking for" OR "need a consultant" OR "consultant required") ("market research" OR "consumer insights" OR "CAGR" OR "market sizing" OR "market data")', "linkedin_project"),
    ('site:linkedin.com/posts ("consulting project" OR "project brief" OR "scope of work" OR "freelance research") ("consumer" OR "market intelligence" OR "competitive intelligence" OR analytics)', "linkedin_project"),
    ('site:linkedin.com/posts ("RFP" OR "vendor search" OR "agency search") ("market research" OR "consumer insights" OR "CAGR" OR "external data")', "linkedin_project"),
    ('site:linkedin.com/jobs ("Head of Insights" OR "Director Consumer Insights" OR "Market Intelligence Lead" OR "Head of Data") ("CAGR" OR "market data" OR "consumer" OR "market research")', "linkedin_role"),
    ('site:linkedin.com/jobs ("Market Research" OR "Consumer Insights" OR "Data Analytics" OR "Competitive Intelligence") ("market sizing" OR "external data" OR "CAGR" OR "pricing data")', "linkedin_role"),
    ('site:linkedin.com/in ("Head of Insights" OR "Head of Data" OR "Market Intelligence Lead" OR "Consumer Insights Director") ("looking for" OR seeking OR "market data" OR CAGR OR "consumer data")', "linkedin_profile_intent"),
    ('site:linkedin.com/in ("Insights Lead" OR "Market Research Director" OR "Data Strategy") ("external data" OR "market sizing" OR "consumer research" OR "competitive intelligence")', "linkedin_profile_intent"),
]

def fetch_linkedin(region, gl, ceid, query, signal_type):
    """Search two public RSS indexes for LinkedIn URLs; never access private/login-only content."""
    rows = []
    # Google News RSS index
    params = {"q": f"({query}) when:7d -UK -'United Kingdom' -India",
              "hl": "en-US", "gl": gl, "ceid": ceid}
    google_url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(google_url, headers={"User-Agent": "ApexMetricsRevenueRadar/2.2"})
    with urllib.request.urlopen(req, timeout=25) as response:
        root = ET.fromstring(response.read())
    for item in root.findall("./channel/item"):
        title = clean(item.findtext("title"))
        link = (item.findtext("link") or "").strip()
        desc = clean(item.findtext("description"))
        pub = item.findtext("pubDate") or ""
        src = item.find("source")
        source_url = (src.attrib.get("url", "") if src is not None else "").lower()
        if title and link and ("linkedin.com" in link.lower() or "linkedin.com" in source_url):
            rows.append((title, link, desc, pub, "Publicly indexed LinkedIn — Google News", region, signal_type))
    # Bing public RSS index; returned links are checked for LinkedIn host before inclusion.
    bing_params = urllib.parse.urlencode({"q": f"({query})"})
    bing_url = "https://www.bing.com/search?format=rss&" + bing_params
    req = urllib.request.Request(bing_url, headers={"User-Agent": "ApexMetricsRevenueRadar/2.2"})
    with urllib.request.urlopen(req, timeout=25) as response:
        root = ET.fromstring(response.read())
    for item in root.findall("./channel/item"):
        title = clean(item.findtext("title"))
        link = (item.findtext("link") or "").strip()
        desc = clean(item.findtext("description"))
        pub = item.findtext("pubDate") or ""
        if title and link and "linkedin.com" in link.lower():
            rows.append((title, link, desc, pub, "Publicly indexed LinkedIn — Bing", region, signal_type))
    return rows


def extract_linkedin_company(title, description):
    text = f"{title} {description}"
    patterns = [
        r"\b(?:at|with|for)\s+([A-Z][A-Za-z0-9&.,'() -]{2,65})",
        r"\bcompany\s*[:=-]\s*([A-Z][A-Za-z0-9&.,'() -]{2,65})",
        r"\b(?:we are|we're)\s+([A-Z][A-Za-z0-9&.,'() -]{2,55})",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            candidate = match.group(1).strip(" .,:;|-")
            candidate = re.split(r"\b(?:is|are|seeking|looking|hiring|needs|requires|for)\b", candidate, maxsplit=1, flags=re.I)[0].strip()
            if 2 <= len(candidate) <= 65 and len(candidate.split()) <= 7:
                return candidate
    return None


def fetch_tavily(query, region, signal_type, linkedin_only=False):
    """Use Tavily Search API with the secret supplied through TAVILY_API_KEY."""
    api_key = os.getenv("TAVILY_API_KEY", "").strip()
    if not api_key:
        return []
    payload = {
        "api_key": api_key,
        "query": query,
        "search_depth": "basic",
        "topic": "general",
        "time_range": "week",
        "max_results": 8,
        "include_answer": False,
        "include_raw_content": False
    }
    if linkedin_only:
        payload["include_domains"] = ["linkedin.com"]
    req = urllib.request.Request(
        "https://api.tavily.com/search",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST"
    )
    with urllib.request.urlopen(req, timeout=35) as response:
        data = json.loads(response.read().decode("utf-8"))
    rows = []
    for item in data.get("results", []):
        title = clean(item.get("title", ""))
        url = (item.get("url") or "").strip()
        desc = clean(item.get("content", ""))
        published = item.get("published_date") or ""
        if not title or not url:
            continue
        if linkedin_only and "linkedin.com" not in url.lower():
            continue
        rows.append((title, url, desc, published,
                     "Tavily Search — LinkedIn public index" if linkedin_only else "Tavily Search",
                     region, signal_type))
    return rows

def tavily_queries(region):
    return [
        (f'LinkedIn public posts in {region}: companies or executives seeking consultants, agencies or project support for CAGR, market sizing, consumer insights, market research, market data, syndicated data or competitive intelligence. Posted in the last 7 days.', "linkedin_project", True),
        (f'LinkedIn public job posts in {region}: Head or Director of Data, Insights, Consumer Insights, Market Intelligence, Market Research or Analytics; job description requires external market data, consumer data, CAGR, market sizing, pricing intelligence or competitor research. Last 7 days.', "linkedin_role", True),
        (f'In {region}, recent companies with a specific commercial decision or deadline involving market entry, product launch, category growth, pricing, market share or customer demand and a stated need for external market data, consumer insights, CAGR, market sizing or competitive intelligence. Last 7 days.', "market_data_intent", False),
    ]


def main():
    dsn=os.getenv("DATABASE_URL")
    found={}
    for region,gl,ceid in REGIONS:
        for query in QUERY_THEMES:
            try:
                for row in fetch(region,gl,ceid,query): found[row[1]]=row
            except Exception as exc:
                log.warning("News feed failed region=%s error_type=%s",region,type(exc).__name__)
            time.sleep(0.15)
        for query,signal_type in LINKEDIN_THEMES:
            try:
                for row in fetch_linkedin(region,gl,ceid,query,signal_type): found[row[1]]=row
            except Exception as exc:
                log.warning("LinkedIn public-index search failed region=%s type=%s error_type=%s",region,signal_type,type(exc).__name__)
            time.sleep(0.15)
        # Buyer-role direct requests run on public RSS indexes even without a paid search key.
        for query,signal_type,linkedin_only in BUYER_DISCOVERY_QUERIES:
            try:
                if linkedin_only:
                    for row in fetch_linkedin(region,gl,ceid,query,signal_type): found[row[1]]=row
                else:
                    for row in fetch(region,gl,ceid,query): found[row[1]]=row + (signal_type,)
            except Exception as exc:
                log.warning("Buyer-intent search failed region=%s type=%s error_type=%s",region,signal_type,type(exc).__name__)
            time.sleep(0.15)

        if os.getenv("TAVILY_API_KEY"):
            for query,signal_type,linkedin_only in tavily_queries(region):
                try:
                    for row in fetch_tavily(query,region,signal_type,linkedin_only): found[row[1]]=row
                except Exception as exc:
                    log.warning("Tavily search failed region=%s type=%s error_type=%s",region,signal_type,type(exc).__name__)
                time.sleep(0.15)
        log.info("Completed public discovery region=%s",region)

    inserted=0; rejected=0; duplicates=0; weak=0; exported=[]
    conn=psycopg2.connect(dsn,sslmode="require",connect_timeout=15) if dsn else None
    try:
        cur=conn.cursor() if conn else None
        for row in found.values():
            title,url,desc,pub,source,country,*meta=row
            signal_type=meta[0] if meta else "external_trigger"
            company=extract_company(title) or extract_linkedin_company(title,desc)
            body=f"{title}. {desc}"
            has_data_intent=bool(DATA_GAP.search(body))
            has_business_pain=bool(BUSINESS_PAIN.search(body))
            explicit_project=signal_type=="linkedin_project" and has_data_intent
            relevant_role=signal_type=="linkedin_role" and has_data_intent and has_business_pain
            relevant_profile=signal_type=="linkedin_profile_intent" and has_data_intent and has_business_pain
            if not company or not ((has_data_intent and has_business_pain) or explicit_project or relevant_role or relevant_profile):
                rejected += 1
                continue
            dt=parse_date(pub)
            if not dt or (datetime.now(timezone.utc).date()-dt).days > 7:
                weak += 1
                continue
            deadline_match=re.search(r"(?:by|before|deadline|due|closing date|submit by)\s+([^.;,]{3,50})",body,re.I)
            decision_deadline=deadline_match.group(1).strip() if deadline_match else "Not stated publicly — confirm with buyer"
            record={"company":company,"country":country,"signal_class":signal_type,
                "fact":title,"decision_deadline":decision_deadline,
                "unknown_gap":"External-data coverage, country/category/customer granularity, budget and accountable decision owner are not verified.",
                "source_url":url,"source_date":dt.isoformat(),
                "buyer_signal_label":classify_buyer_signal(signal_type),
                "buyer_targets":buyer_role_map(body),
                "buyer_contact_policy":"No guessed names or email addresses; verify current role and use a published business/procurement contact route.",
                "qualification":"Candidate only — not a confirmed buyer"}
            if cur:
                cur.execute("SELECT 1 FROM leads WHERE evidence_url=%s LIMIT 1",(url,))
                if cur.fetchone():
                    duplicates += 1
                    continue
                summary=("DISCOVERY CANDIDATE — NOT YET QUALIFIED. "
                         f"Signal class: {signal_type}. Specific public fact: {title}. "
                         f"Decision/deadline: {decision_deadline}. "
                         "Unknown: actual external-data coverage, country/category/customer granularity, "
                         "budget, and accountable decision owner. Verify original post, buyer and timeline "
                         "before assigning P1/P2 or sending an offer. "
                         f"Source detail: {desc}")[:2000]
                buyer_role = ("Market Access leadership — verify current owner" if "market_access" in signal_type
                               else "C-suite / functional buyer — verify current owner" if "executive" in signal_type
                               else None)
                cur.execute("""INSERT INTO leads
                    (company_name,country,commercial_trigger,evidence_summary,evidence_url,
                     evidence_date,source_name,buyer_role,fit_score)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,NULL)""",
                    (company,country,title[:1000],summary,url,dt,source or "Public web search",buyer_role))
                inserted += 1
            exported.append(record)
        if conn: conn.commit()
    finally:
        if conn: conn.close()

    os.makedirs("output",exist_ok=True)
    import json, csv
    with open("output/discovery_candidates.json","w",encoding="utf-8") as f:
        json.dump({"generated_at":datetime.now(timezone.utc).isoformat(),"rolling_window_days":7,
                   "search_provider":"Tavily + public RSS" if os.getenv("TAVILY_API_KEY") else "public RSS only (TAVILY_API_KEY missing)",
                   "candidates":exported,"raw_results":len(found),"database_writes":inserted,
                   "rejected":rejected,"undated_or_stale":weak,"duplicates":duplicates,
                   "database_mode":"postgres" if dsn else "artifact_only"},f,indent=2)
    with open("output/discovery_candidates.csv","w",newline="",encoding="utf-8") as f:
        fields=["company","country","signal_class","fact","decision_deadline","unknown_gap","source_url","source_date","qualification"]
        writer=csv.DictWriter(f,fieldnames=fields); writer.writeheader(); writer.writerows(exported)
    log.info("Discovery complete: raw_items=%d candidates=%d database_writes=%d rejected=%d stale_or_undated=%d duplicates=%d",
             len(found),len(exported),inserted,rejected,weak,duplicates)
    return 0

if __name__=="__main__": sys.exit(main())
