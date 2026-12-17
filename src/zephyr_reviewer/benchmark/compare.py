# Copyright (c) 2026 Chao Liu
# SPDX-License-Identifier: Apache-2.0

"""Compare two benchmark runs side by side: detection flips, clean-case silence, noise, and cost."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_VERDICT_RANK = {"MISSED": 0, "PARTIALLY_DETECTED": 1, "DETECTED": 2}
_CLEAN_SOURCES = {"clean", "negative", "must_not_flag"}


def load_run(path: str | Path) -> dict[str, Any]:
    """Load a benchmark run report from either a run directory or its results.json file."""
    p = Path(path)
    if p.is_dir():
        p = p / "results.json"
    return json.loads(p.read_text(encoding="utf-8"))


def _is_clean(entry: dict[str, Any]) -> bool:
    if entry.get("expect_clean") is True:
        return True
    return str(entry.get("source") or "").lower() in _CLEAN_SOURCES


def _unmatched_count(entry: dict[str, Any]) -> int:
    findings = int(entry.get("findings") or 0)
    matched = int(entry.get("matched_finding") or 0)
    return max(0, findings - (1 if matched > 0 else 0))


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 3) if den else None


def _side_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    pos = [r for r in rows if not _is_clean(r) and r.get("verdict") in _VERDICT_RANK]
    clean = [r for r in rows if _is_clean(r) and r.get("completed")]
    completed = [r for r in rows if r.get("completed")]
    counts = {v: sum(1 for r in pos if r.get("verdict") == v) for v in ("DETECTED", "PARTIALLY_DETECTED", "MISSED")}
    clean_silent = sum(1 for r in clean if int(r.get("findings") or 0) == 0)
    return {
        "entries": len(rows),
        "completed": len(completed),
        "positive_judged": len(pos),
        "detection": {
            **counts,
            "strict_rate": _rate(counts["DETECTED"], len(pos)),
            "lenient_rate": _rate(counts["DETECTED"] + counts["PARTIALLY_DETECTED"], len(pos)),
        },
        "clean": {
            "entries": len(clean),
            "silent": clean_silent,
            "false_positive_entries": len(clean) - clean_silent,
            "pass_rate": _rate(clean_silent, len(clean)),
        },
        "noise": {
            "findings_total": sum(int(r.get("findings") or 0) for r in completed),
            "unmatched_total": sum(_unmatched_count(r) for r in pos),
        },
        "resources": {
            "tokens_total": sum(int(r.get("tokens") or 0) for r in completed),
            "cost_usd_total": round(sum(float(r.get("cost_usd") or 0.0) for r in completed), 4),
        },
    }


def compare_runs(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Compare baseline and candidate benchmark reports over their shared entries."""
    base_by_id = {str(r.get("commit") or ""): r for r in baseline.get("results") or [] if r.get("commit")}
    cand_by_id = {str(r.get("commit") or ""): r for r in candidate.get("results") or [] if r.get("commit")}
    shared_ids = [cid for cid in base_by_id if cid in cand_by_id]

    base_shared = [base_by_id[cid] for cid in shared_ids]
    cand_shared = [cand_by_id[cid] for cid in shared_ids]
    base_m = _side_metrics(base_shared)
    cand_m = _side_metrics(cand_shared)

    improvements: list[dict[str, Any]] = []
    regressions: list[dict[str, Any]] = []
    new_clean_fps: list[dict[str, Any]] = []
    fixed_clean_fps: list[dict[str, Any]] = []

    for cid in shared_ids:
        b = base_by_id[cid]
        c = cand_by_id[cid]
        subject = str(c.get("commit_subject") or b.get("commit_subject") or "")
        if _is_clean(b) or _is_clean(c):
            bf = int(b.get("findings") or 0)
            cf = int(c.get("findings") or 0)
            if bf == 0 and cf > 0:
                new_clean_fps.append(
                    {"commit": cid, "subject": subject, "baseline_findings": bf, "candidate_findings": cf}
                )
            elif bf > 0 and cf == 0:
                fixed_clean_fps.append(
                    {"commit": cid, "subject": subject, "baseline_findings": bf, "candidate_findings": cf}
                )
            continue
        bv = b.get("verdict")
        cv = c.get("verdict")
        if bv in _VERDICT_RANK and cv in _VERDICT_RANK and bv != cv:
            flip = {
                "commit": cid,
                "subsystem": c.get("subsystem") or b.get("subsystem") or "",
                "subject": subject,
                "from": bv,
                "to": cv,
                "baseline_findings": int(b.get("findings") or 0),
                "candidate_findings": int(c.get("findings") or 0),
            }
            if _VERDICT_RANK[cv] > _VERDICT_RANK[bv]:
                improvements.append(flip)
            else:
                regressions.append(flip)

    return {
        "shared_entries": len(shared_ids),
        "baseline_only": len(base_by_id) - len(shared_ids),
        "candidate_only": len(cand_by_id) - len(shared_ids),
        "baseline": base_m,
        "candidate": cand_m,
        "delta": {
            "detected": cand_m["detection"]["DETECTED"] - base_m["detection"]["DETECTED"],
            "partially_detected": cand_m["detection"]["PARTIALLY_DETECTED"] - base_m["detection"]["PARTIALLY_DETECTED"],
            "missed": cand_m["detection"]["MISSED"] - base_m["detection"]["MISSED"],
            "clean_silent": cand_m["clean"]["silent"] - base_m["clean"]["silent"],
            "findings_total": cand_m["noise"]["findings_total"] - base_m["noise"]["findings_total"],
            "unmatched_total": cand_m["noise"]["unmatched_total"] - base_m["noise"]["unmatched_total"],
            "tokens_total": cand_m["resources"]["tokens_total"] - base_m["resources"]["tokens_total"],
            "cost_usd_total": round(cand_m["resources"]["cost_usd_total"] - base_m["resources"]["cost_usd_total"], 4),
        },
        "improvements": improvements,
        "regressions": regressions,
        "new_clean_false_positives": new_clean_fps,
        "fixed_clean_false_positives": fixed_clean_fps,
    }


def _fmt_rate(val: float | None) -> str:
    return f"{val * 100:.1f}%" if val is not None else "n/a"


def _fmt_delta(n: int | float, prefix: str = "") -> str:
    if isinstance(n, float):
        return f"{'+' if n > 0 else ''}{prefix}{n:.4f}"
    return f"{'+' if n > 0 else ''}{prefix}{n}"


def render_comparison(diff: dict[str, Any]) -> str:
    """Render an A/B benchmark comparison dictionary as concise Markdown."""
    b = diff["baseline"]
    c = diff["candidate"]
    d = diff["delta"]
    lines = [
        "# Benchmark A/B comparison",
        "",
        f"Shared entries: **{diff['shared_entries']}** "
        f"(baseline-only: {diff['baseline_only']}, candidate-only: {diff['candidate_only']})",
        "",
        "| Metric | Baseline | Candidate | Delta |",
        "| --- | ---: | ---: | ---: |",
        f"| Detected (strict) | {b['detection']['DETECTED']} ({_fmt_rate(b['detection']['strict_rate'])}) "
        f"| {c['detection']['DETECTED']} ({_fmt_rate(c['detection']['strict_rate'])}) | {_fmt_delta(d['detected'])} |",
        f"| Partial | {b['detection']['PARTIALLY_DETECTED']} | {c['detection']['PARTIALLY_DETECTED']} "
        f"| {_fmt_delta(d['partially_detected'])} |",
        f"| Missed | {b['detection']['MISSED']} | {c['detection']['MISSED']} | {_fmt_delta(d['missed'])} |",
    ]
    if b["clean"]["entries"] or c["clean"]["entries"]:
        lines.append(
            f"| Clean pass (0 findings) | {b['clean']['silent']}/{b['clean']['entries']} "
            f"({_fmt_rate(b['clean']['pass_rate'])}) | {c['clean']['silent']}/{c['clean']['entries']} "
            f"({_fmt_rate(c['clean']['pass_rate'])}) | {_fmt_delta(d['clean_silent'])} |"
        )
    lines += [
        f"| Total findings | {b['noise']['findings_total']} | {c['noise']['findings_total']} "
        f"| {_fmt_delta(d['findings_total'])} |",
        f"| Unmatched (positive) | {b['noise']['unmatched_total']} | {c['noise']['unmatched_total']} "
        f"| {_fmt_delta(d['unmatched_total'])} |",
        f"| Total tokens | {b['resources']['tokens_total']} | {c['resources']['tokens_total']} "
        f"| {_fmt_delta(d['tokens_total'])} |",
        f"| Total cost (USD) | ${b['resources']['cost_usd_total']:.4f} | ${c['resources']['cost_usd_total']:.4f} "
        f"| {_fmt_delta(d['cost_usd_total'], '$')} |",
        "",
    ]

    for heading, items, fmt in [
        (
            "Improvements",
            diff["improvements"],
            lambda x: f"- `{x['commit'][:12]}` ({x['from']} -> {x['to']}): {x['subject']}",
        ),
        (
            "Regressions",
            diff["regressions"],
            lambda x: f"- `{x['commit'][:12]}` ({x['from']} -> {x['to']}): {x['subject']}",
        ),
        (
            "New false positives on clean entries",
            diff["new_clean_false_positives"],
            lambda x: f"- `{x['commit'][:12]}` (0 -> {x['candidate_findings']} findings): {x['subject']}",
        ),
        (
            "Cleared false positives on clean entries",
            diff["fixed_clean_false_positives"],
            lambda x: f"- `{x['commit'][:12]}` ({x['baseline_findings']} -> 0 findings): {x['subject']}",
        ),
    ]:
        if items:
            lines.append(f"## {heading} ({len(items)})")
            lines.append("")
            lines.extend(fmt(x) for x in items)
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"
