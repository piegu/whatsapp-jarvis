#!/usr/bin/env python3
"""
prefix_monitor.py — Weekly audit of Jarvis's static prompt prefix size.

Measures the char/token size of every bootstrap file injected into the
system prompt (AGENTS.md, SOUL.md, USER.md, IDENTITY.md, MEMORY.md, DREAMS.md)
and estimates the total static prefix cost at current GLM 5.3 Flash prices.

Alerts (WhatsApp via system_check --alert mechanism) if the total grows
more than 20% above the last recorded baseline, or if any single file
exceeds its OpenClaw native bootstrap limit.

Stores a baseline in system/digest/prefix_baseline.json.
Designed to run weekly via a systemd user timer.
"""
import json, os, sys, datetime
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
BASELINE = WORKSPACE / "system" / "digest" / "prefix_baseline.json"

# Bootstrap files injected into the system prompt
FILES = ["AGENTS.md", "SOUL.md", "USER.md", "IDENTITY.md", "MEMORY.md", "DREAMS.md"]

# OpenClaw native limits (chars)
NATIVE_LIMITS = {
    "AGENTS.md": 20000,
    "SOUL.md": 20000,
    "IDENTITY.md": 20000,
    "USER.md": 4000,
    "MEMORY.md": 20000,
}
TOTAL_LIMIT = 60000

# GLM 5.3 Flash prices (per 1M tokens)
PRICE_INPUT = 0.0457
PRICE_CACHE = 0.03

# Alert threshold: growth above this fraction triggers a warning
GROWTH_ALERT = 0.20


def measure():
    """Measure each file and return a report dict."""
    report = {"date": datetime.datetime.now().isoformat(), "files": {}, "total_chars": 0, "total_tokens_est": 0}
    for f in FILES:
        p = WORKSPACE / f
        if p.exists():
            chars = p.stat().st_size
            tokens = int(chars / 3.5)  # rough estimate for mixed en/fr
            report["files"][f] = {"chars": chars, "tokens_est": tokens}
            report["total_chars"] += chars
            report["total_tokens_est"] += tokens
    # Tool schemas estimate (~300 tokens per tool, ~11 tools)
    report["tool_schemas_est"] = 3500
    # OpenClaw preamble estimate
    report["preamble_est"] = 750
    report["prefix_total_est"] = report["total_tokens_est"] + report["tool_schemas_est"] + report["preamble_est"]
    # Cost estimates
    report["cost_cold_turn"] = report["prefix_total_est"] * PRICE_INPUT / 1e6
    report["cost_warm_turn"] = report["prefix_total_est"] * PRICE_CACHE / 1e6
    return report


def load_baseline():
    if BASELINE.exists():
        return json.loads(BASELINE.read_text())
    return None


def save_baseline(report):
    BASELINE.parent.mkdir(parents=True, exist_ok=True)
    BASELINE.write_text(json.dumps(report, indent=2))


def check_alerts(report, baseline):
    """Return a list of alert strings (empty = OK)."""
    alerts = []
    for f, info in report["files"].items():
        limit = NATIVE_LIMITS.get(f, 20000)
        if info["chars"] > limit:
            alerts.append(f"{f}: {info['chars']} chars exceeds OpenClaw limit {limit} — will be truncated!")
    if report["total_chars"] > TOTAL_LIMIT:
        alerts.append(f"Total bootstrap: {report['total_chars']} chars exceeds OpenClaw total limit {TOTAL_LIMIT}!")
    if baseline:
        prev = baseline.get("prefix_total_est", 0)
        if prev > 0:
            growth = (report["prefix_total_est"] - prev) / prev
            if growth > GROWTH_ALERT:
                alerts.append(f"Prefix grew {growth*100:.0f}% since last check ({prev} → {report['prefix_total_est']} tokens)!")
    return alerts


def main():
    report = measure()
    baseline = load_baseline()
    alerts = check_alerts(report, baseline)
    save_baseline(report)

    print(f"=== PREFIX MONITOR {report['date'][:10]} ===")
    for f, info in report["files"].items():
        print(f"  {f}: {info['chars']} chars ~{info['tokens_est']} tok")
    print(f"  Markdown total: {report['total_chars']} chars ~{report['total_tokens_est']} tok")
    print(f"  Tool schemas (est): ~{report['tool_schemas_est']} tok")
    print(f"  Preamble (est): ~{report['preamble_est']} tok")
    print(f"  STATIC PREFIX TOTAL: ~{report['prefix_total_est']} tok")
    print(f"  Cost per cold turn: ${report['cost_cold_turn']:.6f}")
    print(f"  Cost per warm turn: ${report['cost_warm_turn']:.6f}")
    if baseline:
        prev = baseline.get("prefix_total_est", 0)
        if prev > 0:
            delta = report["prefix_total_est"] - prev
            print(f"  vs baseline: {delta:+d} tok ({prev} → {report['prefix_total_est']})")
    if alerts:
        print(f"\n⚠ ALERTS ({len(alerts)}):")
        for a in alerts:
            print(f"  - {a}")
        sys.exit(1)
    else:
        print("\n✓ No alerts. Prefix within limits.")
        sys.exit(0)


if __name__ == "__main__":
    main()
