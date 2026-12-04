import hmac
import logging
import os
import socket
from urllib.parse import urlparse
from contextlib import closing
from datetime import date
from typing import Optional

import psycopg2
from psycopg2.extras import RealDictCursor
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("apex-radar")

app = FastAPI(title="Apex Revenue Lead Radar", version="0.2.4")


def db_connection():
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not configured")
    return psycopg2.connect(url, sslmode="require", connect_timeout=8)


def require_api_key(value: Optional[str]):
    expected = os.getenv("API_KEY")
    if not expected:
        raise HTTPException(status_code=503, detail="API key is not configured")
    if not value or not hmac.compare_digest(value, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


class LeadInput(BaseModel):
    company_name: str = Field(min_length=1, max_length=300)
    website: Optional[str] = None
    country: Optional[str] = None
    sector: Optional[str] = None
    commercial_trigger: Optional[str] = None
    evidence_summary: Optional[str] = None
    evidence_url: Optional[str] = None
    evidence_date: Optional[date] = None
    source_name: Optional[str] = None
    buyer_role: Optional[str] = None
    buyer_name: Optional[str] = None
    fit_score: Optional[int] = Field(default=None, ge=0, le=100)


@app.get("/")
def home():
    return {"status": "running", "service": "Apex Revenue Lead Radar", "version": "0.2.4"}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/db-health")
def db_health():
    try:
        url = os.getenv("DATABASE_URL")
        if not url:
            raise HTTPException(status_code=503, detail={
                "database": "disconnected", "diagnostic": "missing_database_url"
            })

        try:
            parsed = urlparse(url)
            host = parsed.hostname
        except ValueError as exc:
            message = str(exc).lower()
            category = "malformed_url_authority" if "bracket" in message or "ipv6" in message else "database_url_parse_failed"
            logger.error("Database URL authority parsing failed: exception_type=%s category=%s",
                         type(exc).__name__, category)
            raise HTTPException(status_code=503, detail={
                "database": "disconnected", "diagnostic": category,
                "exception_type": type(exc).__name__
            })

        try:
            port = parsed.port or 5432
        except ValueError as exc:
            logger.error("Database URL port parsing failed: exception_type=%s", type(exc).__name__)
            raise HTTPException(status_code=503, detail={
                "database": "disconnected", "diagnostic": "invalid_database_url_port",
                "exception_type": type(exc).__name__
            })

        if not host:
            raise HTTPException(status_code=503, detail={
                "database": "disconnected", "diagnostic": "invalid_database_url"
            })

        try:
            socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except Exception as exc:
            logger.error("Database DNS probe failed: exception_type=%s", type(exc).__name__)
            raise HTTPException(status_code=503, detail={
                "database": "disconnected", "diagnostic": "dns_lookup_failed",
                "exception_type": type(exc).__name__
            })

        try:
            with closing(socket.create_connection((host, port), timeout=6)):
                pass
        except Exception as exc:
            logger.error("Database TCP probe failed: exception_type=%s", type(exc).__name__)
            raise HTTPException(status_code=503, detail={
                "database": "disconnected", "diagnostic": "tcp_connection_failed",
                "exception_type": type(exc).__name__
            })

        try:
            with closing(db_connection()) as conn:
                with conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1")
                        cur.fetchone()
            return {"database": "connected", "dns": "ok", "tcp": "ok", "postgres": "ok"}
        except Exception as exc:
            message = str(exc).lower()
            if "password authentication failed" in message or "authentication failed" in message or "tenant or user not found" in message:
                category = "credentials_or_pooler_username"
            elif "ssl" in message or "certificate" in message:
                category = "ssl_configuration"
            elif "does not exist" in message and "database" in message:
                category = "database_name"
            else:
                category = "postgres_handshake_or_configuration"
            logger.error("Database PostgreSQL probe failed: exception_type=%s category=%s",
                         type(exc).__name__, category)
            raise HTTPException(status_code=503, detail={
                "database": "disconnected", "dns": "ok", "tcp": "ok",
                "diagnostic": category, "exception_type": type(exc).__name__
            })
    except HTTPException:
        raise
    except Exception as exc:
        # Never expose connection strings, passwords, or raw driver errors.
        logger.error("Unexpected database health error: exception_type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail={
            "database": "disconnected", "diagnostic": "unexpected_health_check_error",
            "exception_type": type(exc).__name__
        })

@app.get("/agents")
def agents():
    return {
        "configured_agents": 30,
        "active_agents": 0,
        "status": "configuration_pending",
        "note": "The 30-agent workflows are not active yet."
    }



@app.get("/dashboard", response_class=HTMLResponse)
def dashboard():
    """Private browser dashboard; lead data is fetched only after API-key entry."""
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Apex Metrics Lead Radar</title>
<style>
body{font:15px Arial,sans-serif;background:#f5f7fa;color:#172033;margin:0;padding:24px}
main{max-width:1180px;margin:auto}h1{margin-bottom:4px}.muted{color:#64748b}
.panel{background:white;border:1px solid #e2e8f0;border-radius:12px;padding:18px;margin:16px 0}
input,button{padding:11px;border:1px solid #cbd5e1;border-radius:7px}
button{background:#123b56;color:white;cursor:pointer}
table{width:100%;border-collapse:collapse;background:white}
th,td{text-align:left;padding:11px;border-bottom:1px solid #e2e8f0;vertical-align:top}
th{background:#edf2f7}a{color:#087c68}.stats{display:flex;gap:12px;flex-wrap:wrap}
.stat{background:white;border:1px solid #e2e8f0;border-radius:10px;padding:14px;min-width:130px}
.stat b{display:block;font-size:24px}
</style></head><body><main>
<h1>APEX METRICS</h1><div class="muted">Executive and Direct-Buyer Lead Radar</div>
<section class="panel"><strong>Private dashboard access</strong>
<p class="muted">Enter the existing Radar API key. It remains in this browser page and is not stored by the server.</p>
<input id="key" type="password" placeholder="Radar API key" autocomplete="off">
<button onclick="loadLeads()">Load leads</button> <span id="status" class="muted"></span></section>
<section class="stats">
<div class="stat"><b id="total">—</b><small>Records returned</small></div>
<div class="stat"><b id="direct">—</b><small>Possible direct signals</small></div>
<div class="stat"><b id="buyers">—</b><small>Buyer details recorded</small></div>
</section>
<section class="panel"><h2>Lead register</h2><div style="overflow:auto">
<table><thead><tr><th>Company / Country</th><th>Signal / evidence</th><th>Buyer</th><th>Evidence date</th><th>Source</th></tr></thead>
<tbody id="rows"><tr><td colspan="5">Enter your API key to load records.</td></tr></tbody></table>
</div></section>
<script>
function esc(v){return String(v==null?"":v).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");}
async function loadLeads(){
 const key=document.getElementById("key").value;
 const status=document.getElementById("status");status.textContent="Loading...";
 try{
  const response=await fetch("/leads?limit=200",{headers:{"X-API-Key":key}});
  if(!response.ok)throw new Error("Access failed ("+response.status+"). Check the API key and database.");
  const data=await response.json();const leads=data.leads||[];
  document.getElementById("total").textContent=leads.length;
  document.getElementById("direct").textContent=leads.filter(x=>/seeking|looking for|RFP|vendor request|provider/i.test(x.commercial_trigger||"")).length;
  document.getElementById("buyers").textContent=leads.filter(x=>x.buyer_role||x.buyer_name).length;
  document.getElementById("rows").innerHTML=leads.map(x=>"<tr><td><b>"+esc(x.company_name)+"</b><br>"+esc(x.country||"Country unverified")+"</td><td>"+esc(x.qualification_status||"Candidate")+"<br>"+esc(x.commercial_trigger||x.evidence_summary||"")+"</td><td>"+esc(x.buyer_name||"Name not verified")+"<br>"+esc(x.buyer_role||"Role not verified")+"</td><td>"+esc(x.evidence_date||"Undated")+"</td><td>"+(x.evidence_url?"<a target='_blank' rel='noopener' href='"+esc(x.evidence_url)+"'>Open evidence</a>":"No source URL")+"</td></tr>").join("")||"<tr><td colspan='5'>No records yet.</td></tr>";
  status.textContent="Updated "+new Date().toLocaleString();
 }catch(error){status.textContent=error.message;}
}
</script></main></body></html>"""

@app.get("/leads")
def list_leads(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    x_api_key: Optional[str] = Header(default=None)
):
    require_api_key(x_api_key)
    try:
        with closing(db_connection()) as conn:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        """SELECT id, company_name, website, country, sector,
                                  commercial_trigger, evidence_summary, evidence_url,
                                  evidence_date, source_name, buyer_role, buyer_name,
                                  fit_score, qualification_status, created_at, updated_at
                           FROM leads
                           ORDER BY created_at DESC
                           LIMIT %s OFFSET %s""",
                        (limit, offset)
                    )
                    rows = cur.fetchall()
        return {"leads": [dict(row) for row in rows], "count": len(rows)}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Lead retrieval failed")
        raise HTTPException(status_code=503, detail="Could not retrieve leads; verify the database setup")


@app.post("/leads")
def create_lead(lead: LeadInput, x_api_key: Optional[str] = Header(default=None)):
    require_api_key(x_api_key)
    try:
        values = lead.dict()
        with closing(db_connection()) as conn:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        """INSERT INTO leads
                           (company_name, website, country, sector, commercial_trigger,
                            evidence_summary, evidence_url, evidence_date, source_name,
                            buyer_role, buyer_name, fit_score)
                           VALUES
                           (%(company_name)s, %(website)s, %(country)s, %(sector)s,
                            %(commercial_trigger)s, %(evidence_summary)s, %(evidence_url)s,
                            %(evidence_date)s, %(source_name)s, %(buyer_role)s,
                            %(buyer_name)s, %(fit_score)s)
                           ON CONFLICT (LOWER(company_name), COALESCE(evidence_url, ''))
                           DO UPDATE SET updated_at = NOW()
                           RETURNING id, company_name, qualification_status, created_at""",
                        values
                    )
                    saved = cur.fetchone()
        return {"saved": True, "lead": dict(saved)}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Lead save failed")
        raise HTTPException(status_code=503, detail="Could not save lead; verify the SQL schema was applied")
