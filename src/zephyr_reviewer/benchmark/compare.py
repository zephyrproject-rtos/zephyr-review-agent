# Copyright (c) 2026 Chao Liu
# SPDX-License-Identifier: Apache-2.0

"""Compare benchmark runs side by side: detection flips, A/A variance, noise, and cost."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

_VERDICT_RANK = {"MISSED": 0, "PARTIALLY_DETECTED": 1, "DETECTED": 2}


def load_run(path: str | Path) -> dict[str, Any]:
    """Load a benchmark run report from either a run directory or its results.json file."""
    p = Path(path)
    if p.is_dir():
        p = p / "results.json"
    return json.loads(p.read_text(encoding="utf-8"))


def _judge_failed(row: dict[str, Any]) -> bool:
    explanation = str(row.get("explanation") or "").strip()
    if explanation.startswith("judge failed:"):
        return True
    # judge.py falls back to MISSED with an empty explanation when the judge answer cannot be parsed.
    return row.get("verdict") == "MISSED" and not explanation and int(row.get("matched_finding") or 0) == 0


def _is_judged_ok(row: dict[str, Any]) -> bool:
    return bool(row.get("completed")) and row.get("verdict") in _VERDICT_RANK and not _judge_failed(row)


def _is_unjudged_ok(row: dict[str, Any]) -> bool:
    return bool(row.get("completed")) and row.get("verdict") is None and not _judge_failed(row)


def _unmatched_count(row: dict[str, Any]) -> int:
    findings = int(row.get("findings") or 0)
    matched = int(row.get("matched_finding") or 0)
    return max(0, findings - (1 if matched > 0 else 0))


def _rate(num: float, den: float) -> float | None:
    return round(num / den, 3) if den else None


def _index_rows(run: dict[str, Any]) -> dict[tuple[str, str, int], dict[str, Any]]:
    """Index result rows by (commit, fixed_by, occurrence) so multiple fixes for one commit never collide."""
    seen: Counter[tuple[str, str]] = Counter()
    indexed: dict[tuple[str, str, int], dict[str, Any]] = {}
    for row in run.get("results") or []:
        commit = str(row.get("commit") or "")
        if not commit:
            continue
        pair = (commit, str(row.get("fixed_by") or ""))
        occ = seen[pair]
        seen[pair] += 1
        indexed[(pair[0], pair[1], occ)] = row
    return indexed


def _key_label(key: tuple[str, str, int]) -> str:
    commit, fixed_by, occ = key
    base = f"{commit[:12]}:{fixed_by[:8]}" if fixed_by else commit[:12]
    return f"{base}#{occ + 1}" if occ else base


def _side_metrics(
    judged_runs: list[list[dict[str, Any]]],
    unjudged_runs: list[list[dict[str, Any]]],
) -> dict[str, Any]:
    n_runs = max(1, len(judged_runs))
    n_judged = len(judged_runs[0]) if judged_runs else 0
    n_unjudged = len(unjudged_runs[0]) if unjudged_runs else 0

    det_counts = {v: 0.0 for v in ("DETECTED", "PARTIALLY_DETECTED", "MISSED")}
    unjudged_zero = 0.0
    findings_total = 0.0
    unmatched_total = 0.0
    tokens_total = 0.0
    cost_total = 0.0

    for j_rows, u_rows in zip(judged_runs, unjudged_runs, strict=True):
        for r in j_rows:
            det_counts[str(r["verdict"])] += 1
            unmatched_total += _unmatched_count(r)
        for r in u_rows:
            if int(r.get("findings") or 0) == 0:
                unjudged_zero += 1
        all_rows = j_rows + u_rows
        findings_total += sum(int(r.get("findings") or 0) for r in all_rows)
        tokens_total += sum(int(r.get("tokens") or 0) for r in all_rows)
        cost_total += sum(float(r.get("cost_usd") or 0.0) for r in all_rows)

    def avg(val: float) -> int | float:
        return int(round(val)) if n_runs == 1 else round(val / n_runs, 2)

    det_avg = {k: avg(v) for k, v in det_counts.items()}
    return {
        "runs": n_runs,
        "judged_entries": n_judged,
        "unjudged_entries": n_unjudged,
        "detection": {
            **det_avg,
            "strict_rate": _rate(det_counts["DETECTED"], n_judged * n_runs),
            "lenient_rate": _rate(det_counts["DETECTED"] + det_counts["PARTIALLY_DETECTED"], n_judged * n_runs),
        },
        "unjudged": {
            "entries": n_unjudged,
            "zero_findings": avg(unjudged_zero),
            "zero_findings_rate": _rate(unjudged_zero, n_unjudged * n_runs),
        },
        "noise": {
            "findings_total": avg(findings_total),
            "unmatched_total": avg(unmatched_total),
        },
        "resources": {
            "tokens_total": avg(tokens_total),
            "cost_usd_total": round(cost_total / n_runs, 4),
        },
    }


def _within_side_flips(
    indexed_runs: list[dict[tuple[str, str, int], dict[str, Any]]],
) -> dict[str, Any] | None:
    """Measure A/A run-to-run verdict variation over entries valid across all runs of this side."""
    if len(indexed_runs) < 2:
        return None
    side_keys = [key for key in indexed_runs[0] if all(key in run and _is_judged_ok(run[key]) for run in indexed_runs)]
    unstable: list[dict[str, Any]] = []
    for key in side_keys:
        verdicts = [str(run[key]["verdict"]) for run in indexed_runs]
        if len(set(verdicts)) > 1:
            row = indexed_runs[0][key]
            unstable.append(
                {
                    "entry": _key_label(key),
                    "commit": key[0],
                    "fixed_by": key[1],
                    "subject": str(row.get("commit_subject") or ""),
                    "verdicts": verdicts,
                }
            )
    return {
        "runs": len(indexed_runs),
        "judged_entries": len(side_keys),
        "unstable_entries": len(unstable),
        "flip_rate": _rate(len(unstable), len(side_keys)),
        "entries": unstable,
    }


def compare_run_sets(
    baselines: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compare one or more baseline runs against one or more candidate runs over entries valid in all runs."""
    if not baselines or not candidates:
        raise ValueError("need at least one baseline run and one candidate run")

    base_idx = [_index_rows(r) for r in baselines]
    cand_idx = [_index_rows(r) for r in candidates]
    all_idx = base_idx + cand_idx

    shared_keys = [k for k in base_idx[0] if all(k in idx for idx in all_idx[1:])]
    all_base_keys = set().union(*(idx.keys() for idx in base_idx))
    all_cand_keys = set().union(*(idx.keys() for idx in cand_idx))

    judged_keys: list[tuple[str, str, int]] = []
    unjudged_keys: list[tuple[str, str, int]] = []
    excluded: list[dict[str, Any]] = []

    for key in shared_keys:
        rows = [idx[key] for idx in all_idx]
        if all(_is_judged_ok(r) for r in rows):
            judged_keys.append(key)
        elif all(_is_unjudged_ok(r) for r in rows):
            unjudged_keys.append(key)
        else:
            reasons: list[str] = []
            if any(not r.get("completed") for r in rows):
                reasons.append("incomplete_review")
            if any(_judge_failed(r) for r in rows):
                reasons.append("judge_failed")
            if not reasons:
                reasons.append("judged_on_one_side_only")
            excluded.append(
                {
                    "entry": _key_label(key),
                    "commit": key[0],
                    "fixed_by": key[1],
                    "subject": str(rows[0].get("commit_subject") or ""),
                    "reasons": reasons,
                }
            )

    base_m = _side_metrics(
        [[idx[k] for k in judged_keys] for idx in base_idx], [[idx[k] for k in unjudged_keys] for idx in base_idx]
    )
    cand_m = _side_metrics(
        [[idx[k] for k in judged_keys] for idx in cand_idx], [[idx[k] for k in unjudged_keys] for idx in cand_idx]
    )

    improvements: list[dict[str, Any]] = []
    regressions: list[dict[str, Any]] = []
    inconsistent_flips: list[dict[str, Any]] = []
    unjudged_new_findings: list[dict[str, Any]] = []
    unjudged_cleared_findings: list[dict[str, Any]] = []

    for key in judged_keys:
        b_verdicts = [str(idx[key]["verdict"]) for idx in base_idx]
        c_verdicts = [str(idx[key]["verdict"]) for idx in cand_idx]
        b_mean = sum(_VERDICT_RANK[v] for v in b_verdicts) / len(b_verdicts)
        c_mean = sum(_VERDICT_RANK[v] for v in c_verdicts) / len(c_verdicts)
        consistent = len(set(b_verdicts)) == 1 and len(set(c_verdicts)) == 1
        if consistent and b_mean == c_mean:
            continue
        sample = cand_idx[0][key]
        item = {
            "entry": _key_label(key),
            "commit": key[0],
            "fixed_by": key[1],
            "subsystem": sample.get("subsystem") or "",
            "subject": str(sample.get("commit_subject") or ""),
            "from": b_verdicts[0] if len(b_verdicts) == 1 else "/".join(b_verdicts),
            "to": c_verdicts[0] if len(c_verdicts) == 1 else "/".join(c_verdicts),
            "consistent": consistent,
        }
        if not consistent:
            inconsistent_flips.append(item)
        elif c_mean > b_mean:
            improvements.append(item)
        else:
            regressions.append(item)

    for key in unjudged_keys:
        b_counts = [int(idx[key].get("findings") or 0) for idx in base_idx]
        c_counts = [int(idx[key].get("findings") or 0) for idx in cand_idx]
        b_zero = all(n == 0 for n in b_counts)
        c_zero = all(n == 0 for n in c_counts)
        sample = cand_idx[0][key]
        subject = str(sample.get("commit_subject") or "")
        if b_zero and not c_zero:
            unjudged_new_findings.append(
                {"entry": _key_label(key), "commit": key[0], "subject": subject, "candidate_findings": c_counts}
            )
        elif not b_zero and c_zero:
            unjudged_cleared_findings.append(
                {"entry": _key_label(key), "commit": key[0], "subject": subject, "baseline_findings": b_counts}
            )

    def _diff_num(a: int | float, b: int | float) -> int | float:
        res = a - b
        return round(res, 2) if isinstance(res, float) else res

    return {
        "shared_entries": len(shared_keys),
        "comparable_judged": len(judged_keys),
        "comparable_unjudged": len(unjudged_keys),
        "excluded_entries": len(excluded),
        "baseline_only": len(all_base_keys - set(shared_keys)),
        "candidate_only": len(all_cand_keys - set(shared_keys)),
        "baseline": base_m,
        "candidate": cand_m,
        "baseline_aa": _within_side_flips(base_idx),
        "candidate_aa": _within_side_flips(cand_idx),
        "delta": {
            "detected": _diff_num(cand_m["detection"]["DETECTED"], base_m["detection"]["DETECTED"]),
            "partially_detected": _diff_num(
                cand_m["detection"]["PARTIALLY_DETECTED"], base_m["detection"]["PARTIALLY_DETECTED"]
            ),
            "missed": _diff_num(cand_m["detection"]["MISSED"], base_m["detection"]["MISSED"]),
            "unjudged_zero_findings": _diff_num(
                cand_m["unjudged"]["zero_findings"], base_m["unjudged"]["zero_findings"]
            ),
            "findings_total": _diff_num(cand_m["noise"]["findings_total"], base_m["noise"]["findings_total"]),
            "unmatched_total": _diff_num(cand_m["noise"]["unmatched_total"], base_m["noise"]["unmatched_total"]),
            "tokens_total": _diff_num(cand_m["resources"]["tokens_total"], base_m["resources"]["tokens_total"]),
            "cost_usd_total": round(cand_m["resources"]["cost_usd_total"] - base_m["resources"]["cost_usd_total"], 4),
        },
        "improvements": improvements,
        "regressions": regressions,
        "inconsistent_flips": inconsistent_flips,
        "unjudged_new_findings": unjudged_new_findings,
        "unjudged_cleared_findings": unjudged_cleared_findings,
        "excluded": excluded,
    }


def compare_runs(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    aa_baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare one baseline run against one candidate run, with optional second baseline run for A/A variance."""
    baselines = [baseline, aa_baseline] if aa_baseline is not None else [baseline]
    return compare_run_sets(baselines, [candidate])


def _fmt_rate(val: float | None) -> str:
    return f"{val * 100:.1f}%" if val is not None else "n/a"


def _fmt_delta(n: int | float, prefix: str = "", decimals: int = 2) -> str:
    if isinstance(n, float):
        return f"{'+' if n > 0 else ''}{prefix}{n:.{decimals}f}"
    return f"{'+' if n > 0 else ''}{prefix}{n}"


def render_comparison(diff: dict[str, Any]) -> str:
    """Render an A/B benchmark comparison dictionary as concise Markdown."""
    b = diff["baseline"]
    c = diff["candidate"]
    d = diff["delta"]
    b_hdr = f"Baseline (n={b['runs']})" if b["runs"] > 1 else "Baseline"
    c_hdr = f"Candidate (n={c['runs']})" if c["runs"] > 1 else "Candidate"

    lines = [
        "# Benchmark A/B comparison",
        "",
        f"Comparable entries: **{diff['comparable_judged']} judged**, **{diff['comparable_unjudged']} unjudged** "
        f"(shared: {diff['shared_entries']}, excluded: {diff['excluded_entries']}, "
        f"baseline-only: {diff['baseline_only']}, candidate-only: {diff['candidate_only']})",
    ]
    if diff["baseline_aa"] is not None:
        aa = diff["baseline_aa"]
        lines.append(
            f"Baseline A/A variation ({aa['runs']} runs): **{aa['unstable_entries']}/{aa['judged_entries']}** "
            f"entries changed verdict ({_fmt_rate(aa['flip_rate'])})."
        )
    if diff["candidate_aa"] is not None:
        caa = diff["candidate_aa"]
        lines.append(
            f"Candidate A/A variation ({caa['runs']} runs): **{caa['unstable_entries']}/{caa['judged_entries']}** "
            f"entries changed verdict ({_fmt_rate(caa['flip_rate'])})."
        )

    lines += [
        "",
        f"| Metric | {b_hdr} | {c_hdr} | Delta |",
        "| --- | ---: | ---: | ---: |",
        f"| Detected (strict) | {b['detection']['DETECTED']} ({_fmt_rate(b['detection']['strict_rate'])}) "
        f"| {c['detection']['DETECTED']} ({_fmt_rate(c['detection']['strict_rate'])}) | {_fmt_delta(d['detected'])} |",
        f"| Partial | {b['detection']['PARTIALLY_DETECTED']} | {c['detection']['PARTIALLY_DETECTED']} "
        f"| {_fmt_delta(d['partially_detected'])} |",
        f"| Missed | {b['detection']['MISSED']} | {c['detection']['MISSED']} | {_fmt_delta(d['missed'])} |",
    ]
    if b["unjudged"]["entries"] or c["unjudged"]["entries"]:
        lines.append(
            f"| Unjudged with 0 findings | {b['unjudged']['zero_findings']}/{b['unjudged']['entries']} "
            f"({_fmt_rate(b['unjudged']['zero_findings_rate'])}) "
            f"| {c['unjudged']['zero_findings']}/{c['unjudged']['entries']} "
            f"({_fmt_rate(c['unjudged']['zero_findings_rate'])}) | {_fmt_delta(d['unjudged_zero_findings'])} |"
        )
    lines += [
        f"| Total findings (comparable) | {b['noise']['findings_total']} | {c['noise']['findings_total']} "
        f"| {_fmt_delta(d['findings_total'])} |",
        f"| Unmatched (judged) | {b['noise']['unmatched_total']} | {c['noise']['unmatched_total']} "
        f"| {_fmt_delta(d['unmatched_total'])} |",
        f"| Total tokens (comparable) | {b['resources']['tokens_total']} | {c['resources']['tokens_total']} "
        f"| {_fmt_delta(d['tokens_total'])} |",
        f"| Total cost USD (comparable) | ${b['resources']['cost_usd_total']:.4f} "
        f"| ${c['resources']['cost_usd_total']:.4f} "
        f"| {_fmt_delta(d['cost_usd_total'], '$', decimals=4)} |",
        "",
    ]

    for heading, items, fmt in [
        (
            "Improvements",
            diff["improvements"],
            lambda x: f"- `{x['entry']}` ({x['from']} -> {x['to']}): {x['subject']}",
        ),
        (
            "Regressions",
            diff["regressions"],
            lambda x: f"- `{x['entry']}` ({x['from']} -> {x['to']}): {x['subject']}",
        ),
        (
            "Flips with A/A disagreement",
            diff["inconsistent_flips"],
            lambda x: f"- `{x['entry']}` ({x['from']} -> {x['to']}): {x['subject']}",
        ),
        (
            "Unjudged entries with new findings (inspect manually)",
            diff["unjudged_new_findings"],
            lambda x: f"- `{x['entry']}` (0 -> {x['candidate_findings']} findings): {x['subject']}",
        ),
        (
            "Unjudged entries with cleared findings",
            diff["unjudged_cleared_findings"],
            lambda x: f"- `{x['entry']}` ({x['baseline_findings']} -> 0 findings): {x['subject']}",
        ),
        (
            "Excluded entries (not counted in totals)",
            diff["excluded"],
            lambda x: f"- `{x['entry']}` ({', '.join(x['reasons'])}): {x['subject']}",
        ),
    ]:
        if items:
            lines.append(f"## {heading} ({len(items)})")
            lines.append("")
            lines.extend(fmt(x) for x in items)
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"
