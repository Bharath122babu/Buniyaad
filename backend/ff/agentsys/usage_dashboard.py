"""Render a private local snapshot without sending usage data to a server."""
from html import escape
from ff.agentsys.gateway_snapshot import panel
from ff.agentsys.ledger import Ledger


def render(report):
    groups = report["groups"]
    columns = list(groups[0]) if groups else []
    header = "".join(f"<th>{escape(c)}</th>" for c in columns)
    rows = "".join("<tr>" + "".join(
        f"<td>{escape(str(row[c])) if row[c] is not None else '—'}</td>" for c in columns
    ) + "</tr>" for row in groups)
    used = report["limit"] - report["remaining"]
    held = sum(row["held"] for row in groups)
    return f"""<!doctype html><meta charset=utf-8><title>Forge Voice Drive | Inference</title>
    <style>body{{background:#101927;color:#edf6fc;font:16px system-ui;margin:5%}}
    h1,th{{color:#73ebd0}}td,th{{padding:10px;border-bottom:1px solid #314155}}
    progress{{width:100%;accent-color:#73ebd0}}</style>
    <h1>Forge Voice Drive / Local inference snapshot</h1>
    <h2>{used:,} tokens counted against the {report['limit']:,} project cap</h2>
    <progress value="{used}" max="{report['limit']}"></progress>
    <p>{used-held:,} confirmed · {held:,} held · Provider charges unknown</p>
    <p>Thresholds crossed {' '.join(str(p)+'%' for p in report['warnings']) or 'none'}</p>
    <table><tr>{header}</tr>{rows}</table>
    {'' if groups else 'No recorded local requests.'}"""


if __name__ == "__main__":
    ledger = Ledger()
    output = ledger.path.with_suffix(".html")
    output.write_text(render(ledger.report()) + panel(), encoding="utf8")
    print(output)
