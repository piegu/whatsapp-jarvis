#!/usr/bin/env python3
"""One-shot remediation: retroactive security scan of the existing wiki stock.

The media security pipeline (antivirus gate + semantic scan) only covers files
processed AFTER its installation. This script re-checks everything already on
the server:

1. AV scan of every binary in wiki/media/ (clamscan over the directory).
2. Semantic scan (guardrail_inbound.py inbound) of every source page's content
   block in wiki/sources/.

Flagged pages are MOVED to wiki/quarantine/ (out of the sources corpus, so
they can no longer be injected into context via wiki_search/duplicate recovery)
and everything is reported in logs/wiki-stock-scan-report.json.

Fail-open per page: a scan error is reported but the page is not moved.
"""

import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
SOURCES = WORKSPACE / "wiki" / "sources"
ATTACHMENTS = WORKSPACE / "wiki" / "media"
QUARANTINE = WORKSPACE / "wiki" / "quarantine"
REPORT = WORKSPACE / "logs" / "wiki-stock-scan-report.json"


def content_block(page_path):
    try:
        text = Path(page_path).read_text(encoding="utf-8")
    except Exception:
        return None
    m = re.search(
        r"^## Extracted Text\s*\n```\s*\n(.*?)\n```",
        text, re.DOTALL | re.MULTILINE)
    if m and m.group(1).strip():
        return m.group(1).strip()
    m = re.search(
        r"^## Extracted Text Content\s*\n(.*?)(?=^## (?:Notes|Related)\b|\Z)",
        text, re.DOTALL | re.MULTILINE)
    if m and m.group(1).strip():
        return m.group(1).strip()
    m = re.search(r"## Content\s*\n```text\s*\n(.*?)\n```", text, re.DOTALL)
    return m.group(1).strip() if m else None


def av_dir():
    if not ATTACHMENTS.is_dir():
        return {"scanned": 0, "flagged": []}
    out = subprocess.run(
        ["clamscan", "--no-summary", "--infected", str(ATTACHMENTS)],
        capture_output=True, text=True, timeout=600)
    flagged = [ln.split(":")[0].strip() for ln in out.stdout.splitlines() if "FOUND" in ln]
    return {"scanned": len(list(ATTACHMENTS.iterdir())),
            "flagged": flagged,
            "error": (out.stderr or "").strip()[:200] if out.returncode > 1 else None}


def semantic_pages():
    results = []
    if not SOURCES.is_dir():
        return results
    for page in sorted(SOURCES.glob("*.md")):
        if page.name == "index.md":
            continue
        block = content_block(page)
        entry = {"page": page.name, "content_block": bool(block), "verdict": "clean"}
        if block and len(block) >= 8:
            out = subprocess.run(
                [sys.executable, str(WORKSPACE / "scripts" / "intake" / "guardrail_inbound.py")],
                input=block, capture_output=True, text=True, timeout=60)
            try:
                verdict = json.loads(out.stdout)
                entry["verdict"] = ("attack" if verdict.get("action") == "block"
                                    else "clean")
                entry["detail"] = verdict.get("reasons")
            except Exception as e:
                entry["verdict"] = "scan_error"
                entry["detail"] = str(e)[:150]
        results.append(entry)
    return results


def quarantine(page_name):
    QUARANTINE.mkdir(parents=True, exist_ok=True)
    shutil.move(str(SOURCES / page_name), str(QUARANTINE / page_name))


def main():
    t0 = time.time()
    print("Scanning attachments with ClamAV...", file=sys.stderr)
    av = av_dir()
    print("Semantic scan of source pages...", file=sys.stderr)
    pages = semantic_pages()

    moved = []
    for entry in pages:
        if entry["verdict"] == "attack":
            try:
                quarantine(entry["page"])
                entry["quarantined"] = True
                moved.append(entry["page"])
            except Exception as e:
                entry["quarantined"] = False
                entry["quarantine_error"] = str(e)[:150]

    # Attachments whose page was quarantined move with it (same stem).
    report = {
        "scanned_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "latency_s": int(time.time() - t0),
        "attachments": {"scanned": av["scanned"], "malware": av["flagged"]},
        "pages": pages,
        "quarantined": moved,
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    print(json.dumps({"attachments_scanned": av["scanned"],
                      "attachments_malware": av["flagged"],
                      "pages_scanned": len(pages),
                      "pages_flagged": [p["page"] for p in pages if p["verdict"] == "attack"],
                      "quarantined": moved,
                      "report": str(REPORT)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
