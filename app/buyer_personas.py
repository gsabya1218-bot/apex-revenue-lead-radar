"""Public executive and market-access buyer targeting for Apex discovery."""

# These are target roles, not claims that a named person is a buyer.
BUYER_ROLE_GROUPS = {
    "economic_buyer": [
        "CEO", "Chief Executive Officer", "COO", "Chief Operating Officer",
        "CFO", "Chief Financial Officer", "Chief Strategy Officer",
        "Chief Commercial Officer", "Chief Growth Officer", "Chief Revenue Officer",
    ],
    "market_access_owner": [
        "Chief Market Access Officer", "VP Market Access", "Vice President Market Access",
        "Head of Market Access", "Director of Market Access", "Market Access Strategy",
        "Pricing and Reimbursement", "Market Access & Pricing",
    ],
    "functional_buyer": [
        "Chief Marketing Officer", "Chief Data Officer", "Chief Digital Officer",
        "Chief Insights Officer", "Head of Consumer Insights", "VP Consumer Insights",
        "Head of Market Intelligence", "Director Market Intelligence", "Head of Strategy",
        "Corporate Development", "Head of Business Intelligence", "Head of Analytics",
        "Head of Commercial Excellence",
    ],
}

# Search only for publicly visible requests and published requirements.
BUYER_DISCOVERY_QUERIES = [
    ('site:linkedin.com/posts ("CEO" OR "Chief Strategy Officer" OR "Chief Commercial Officer" OR "Chief Growth Officer" OR "Chief Marketing Officer") ("looking for" OR "seeking" OR "recommend" OR "need a provider") ("market research" OR "market intelligence" OR "consumer insights" OR "pricing data" OR "external data")', "executive_direct_request", True),
    ('site:linkedin.com/posts ("Head of Market Access" OR "VP Market Access" OR "Director Market Access" OR "Pricing and Reimbursement") ("looking for" OR "seeking" OR "recommend" OR "need a provider") (data OR research OR analytics OR intelligence OR evidence)', "market_access_direct_request", True),
    ('("Head of Market Access" OR "VP Market Access" OR "Market Access Strategy") (RFP OR "vendor request" OR "external research" OR "data provider" OR "market access analytics")', "market_access_requirement", False),
    ('("Chief Strategy Officer" OR "Chief Commercial Officer" OR "Chief Growth Officer" OR "Chief Marketing Officer") ("market intelligence provider" OR "consumer insights agency" OR "data provider" OR "market research consultant") (seeking OR request OR RFP OR recommend)', "executive_provider_request", False),
]

def buyer_role_map(evidence_text):
    """Return relevant role families and any explicit role wording in the source."""
    text = (evidence_text or "").lower()
    result = []
    for family, roles in BUYER_ROLE_GROUPS.items():
        mentioned = [role for role in roles if role.lower() in text]
        result.append({
            "priority": family,
            "target_roles": roles,
            "role_mentioned_in_evidence": mentioned,
            "person_name": None,
            "person_verification": "Not identified by discovery",
            "contact_route": "Verify through company website, public professional profile, or published procurement route; never guess an email address.",
        })
    return result

def classify_buyer_signal(signal_type):
    if signal_type in ("executive_direct_request", "executive_provider_request"):
        return "C-suite direct request"
    if signal_type in ("market_access_direct_request", "market_access_requirement"):
        return "Market Access direct request or requirement"
    return "Other public signal"
