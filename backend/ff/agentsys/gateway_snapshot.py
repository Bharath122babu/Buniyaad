"""Read local FreeLLMAPI catalogue and aggregate counters only. No key or prompt access."""
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from html import escape
from pathlib import Path


def snapshot(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("BEGIN")
        rows = db.execute("""SELECT platform,model_id,context_window,supports_tools,
            supports_vision,rpm_limit,rpd_limit,tpm_limit,tpd_limit,monthly_token_budget
            FROM models WHERE enabled=1 AND platform IN
            (SELECT platform FROM api_keys WHERE enabled=1 AND status='healthy')
            ORDER BY platform,model_id""").fetchall()
        usage = db.execute("""SELECT platform,status,count(*),sum(input_tokens),sum(output_tokens)
            FROM requests GROUP BY platform,status ORDER BY platform,status""").fetchall()
    return rows, usage


def monthly_high(label):
    # Only recognize the simple approximate million-token ranges in this catalogue.
    match = re.fullmatch(r"~(?:[0-9.]+-)?([0-9]+(?:[.][0-9]+)?)M", label or "")
    return int(float(match[1]) * 1_000_000) if match else 0


def panel():
    base = Path(os.getenv("LOCALAPPDATA", ".")) / "Packages"
    paths = list(base.glob("TashAhmed.FreeLLMAPI_*/LocalCache/Roaming/FreeLLMAPI/freeapi.db"))
    if len(paths) != 1:
        return "<p>FreeLLMAPI local database unavailable.</p>"
    try:
        rows, usage = snapshot(paths[0])
    except (sqlite3.Error, OSError):
        return "<p>Gateway data unavailable. No balance inferred.</p>"
    totals = {}
    for provider, *_, label in rows:
        totals[provider] = totals.get(provider, 0) + monthly_high(label)
    def table(headers, data):
        return "<table><tr>" + "".join(f"<th>{h}</th>" for h in headers) + "</tr>" + "".join(
            "<tr>" + "".join(f"<td>{escape(str(v)) if v is not None else '—'}</td>" for v in row) + "</tr>"
            for row in data) + "</table>"
    return f"""<h2>FreeLLMAPI · all clients</h2>
    <p>Local records as of {datetime.now().astimezone().isoformat(timespec='seconds')}.
    Canceled calls may have unreported usage. Attribution to Forge Voice Drive is unknown.</p>
    {table(['Provider','Status','Requests','Input','Output'],usage)}
    <h2>Provider balance unknown</h2>
    <p>Adding the high ends of approximate monthly model labels gives {sum(totals.values()):,}.
    Shared quotas can appear multiple times. This estimate cannot guarantee a 290 million reserve.</p>
    {table(['Provider','Sum of upper estimates'],[(p,f'{n:,}') for p,n in totals.items() if n])}
    <details><summary>{len(rows)} enabled catalogue entries with healthy keys · untested</summary>
    {table(['Provider','Model','Context','Tools','Vision','RPM','RPD','TPM','TPD','Catalogue label'],rows)}
    </details>"""
