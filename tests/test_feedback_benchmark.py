# Copyright (c) 2026 Chao Liu
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for benchmark A/B comparison and PR feedback collection."""

from __future__ import annotations

import json
from typing import Any

from zephyr_reviewer.benchmark.compare import compare_runs, load_run, render_comparison
from zephyr_reviewer.benchmark.feedback import collect_pr_feedback, render_feedback_markdown, summarize_feedback
from zephyr_reviewer.cli import build_parser
from zephyr_reviewer.review.followup import answered_marker
from zephyr_reviewer.review.render import inline_marker


def _row(
    commit: str,
    *,
    verdict: str | None = "MISSED",
    findings: int = 0,
    matched_finding: int = 0,
    source: str = "trailer",
    tokens: int = 1000,
    cost_usd: float = 0.01,
    subject: str = "kernel: fix",
) -> dict[str, Any]:
    return {
        "commit": commit,
        "source": source,
        "subsystem": "Kernel",
        "commit_subject": subject,
        "completed": True,
        "verdict": verdict,
        "matched_finding": matched_finding,
        "findings": findings,
        "tokens": tokens,
        "cost_usd": cost_usd,
    }


def test_compare_runs_tracks_flips_clean_silence_and_noise(tmp_path):
    baseline = {
        "results": [
            _row("aaaa1111aaaa", verdict="MISSED", findings=2, matched_finding=0, subject="missed -> detected"),
            _row("bbbb2222bbbb", verdict="DETECTED", findings=1, matched_finding=1, subject="detected -> missed"),
            _row("cccc3333cccc", verdict=None, findings=0, source="clean", subject="clean stays clean"),
            _row("dddd4444dddd", verdict=None, findings=0, source="clean", subject="clean regresses"),
        ]
    }
    candidate = {
        "results": [
            _row("aaaa1111aaaa", verdict="DETECTED", findings=1, matched_finding=1, subject="missed -> detected"),
            _row("bbbb2222bbbb", verdict="MISSED", findings=2, matched_finding=0, subject="detected -> missed"),
            _row("cccc3333cccc", verdict=None, findings=0, source="clean", subject="clean stays clean"),
            _row("dddd4444dddd", verdict=None, findings=2, source="clean", subject="clean regresses"),
        ]
    }
    (tmp_path / "base.json").write_text(json.dumps(baseline), encoding="utf-8")
    cand_dir = tmp_path / "cand"
    cand_dir.mkdir()
    (cand_dir / "results.json").write_text(json.dumps(candidate), encoding="utf-8")

    diff = compare_runs(load_run(tmp_path / "base.json"), load_run(cand_dir))
    assert diff["shared_entries"] == 4
    assert len(diff["improvements"]) == 1 and diff["improvements"][0]["commit"] == "aaaa1111aaaa"
    assert len(diff["regressions"]) == 1 and diff["regressions"][0]["commit"] == "bbbb2222bbbb"
    assert diff["baseline"]["clean"]["pass_rate"] == 1.0
    assert diff["candidate"]["clean"]["pass_rate"] == 0.5
    assert len(diff["new_clean_false_positives"]) == 1
    assert diff["delta"]["findings_total"] == 2

    md = render_comparison(diff)
    assert "Benchmark A/B comparison" in md
    assert "Clean pass (0 findings)" in md
    assert "New false positives on clean entries" in md


class _FakeGitHub:
    def __init__(self, threads, comments, reactions):
        self._threads = threads
        self._comments = comments
        self._reactions = reactions

    def review_threads(self, number: int) -> list[dict[str, Any]]:
        return self._threads

    def review_comments(self, number: int) -> list[dict[str, Any]]:
        return self._comments

    def review_comment_reactions(self, comment_id: int) -> list[dict[str, Any]]:
        return self._reactions.get(comment_id, [])


def test_collect_pr_feedback_classifies_outcomes_and_missed_maintainer_threads():
    tag = "zephyr-reviewer"
    threads = [
        {
            "id": "T1",
            "isResolved": True,
            "isOutdated": False,
            "path": "kernel/mutex.c",
            "line": 42,
            "resolved_by": "npitre",
            "comment_ids": [101],
        },
        {
            "id": "T2",
            "isResolved": True,
            "isOutdated": True,
            "path": "arch/arm64/core/mmu.c",
            "line": 88,
            "resolved_by": "github-actions[bot]",
            "comment_ids": [102, 103],
        },
        {
            "id": "T3",
            "isResolved": False,
            "isOutdated": False,
            "path": "kernel/sched.c",
            "line": 12,
            "resolved_by": "",
            "comment_ids": [104, 105],
        },
        {
            "id": "T4",
            "isResolved": False,
            "isOutdated": False,
            "path": "kernel/work.c",
            "line": 55,
            "resolved_by": "",
            "comment_ids": [106],
        },
        {
            "id": "T5",
            "isResolved": False,
            "isOutdated": False,
            "path": "arch/arm64/core/smp.c",
            "line": 99,
            "resolved_by": "",
            "comment_ids": [201],
        },
    ]
    comments = [
        {
            "id": 101,
            "path": "kernel/mutex.c",
            "line": 42,
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "body": f"{inline_marker(tag, 'k1')}\n**False alarm** · medium\nSome wrong claim.",
            "html_url": "https://example.test/101",
        },
        {
            "id": 102,
            "path": "arch/arm64/core/mmu.c",
            "line": 88,
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "body": f"{inline_marker(tag, 'k2')}\n**Missing TLB barrier** · high\nNeed dsb ish.",
            "html_url": "https://example.test/102",
        },
        {
            "id": 103,
            "in_reply_to_id": 102,
            "path": "arch/arm64/core/mmu.c",
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "body": f"{answered_marker(tag, 'deadbeef')}\nFixed in latest push.",
        },
        {
            "id": 104,
            "path": "kernel/sched.c",
            "line": 12,
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "body": f"{inline_marker(tag, 'k3')}\n**Check lock order** · low\nVerify lock order.",
            "html_url": "https://example.test/104",
        },
        {
            "id": 105,
            "in_reply_to_id": 104,
            "path": "kernel/sched.c",
            "user": {"login": "author1", "type": "User"},
            "body": "The caller always holds sched_lock here.",
        },
        {
            "id": 106,
            "path": "kernel/work.c",
            "line": 55,
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "body": f"{inline_marker(tag, 'k4')}\n**Untouched note** · suggestion\nMinor note.",
            "html_url": "https://example.test/106",
        },
        {
            "id": 201,
            "path": "arch/arm64/core/smp.c",
            "line": 99,
            "user": {"login": "npitre", "type": "User"},
            "body": "With CONFIG_ASSERT=n this falls through and delivers the wrong IPI handler on secondary cores.",
            "html_url": "https://example.test/201",
        },
    ]
    reactions = {
        102: [{"content": "+1", "user": {"login": "author1", "type": "User"}}],
    }

    gh = _FakeGitHub(threads, comments, reactions)
    trust_map = {"npitre": "maintainer", "author1": "external"}
    fb, missed = collect_pr_feedback(
        gh,
        12345,
        tag=tag,
        pr_author="author1",
        trust_fn=lambda login, is_bot: trust_map.get(login, "unknown"),
    )

    by_id = {c.comment_id: c for c in fb}
    assert by_id[101].outcome == "dismissed" and by_id[101].how == "human_resolved"
    assert by_id[102].outcome == "fixed" and by_id[102].thumbs_up == 1
    assert by_id[104].outcome == "replied" and len(by_id[104].replies) == 1
    assert by_id[106].outcome == "ignored"
    assert len(missed) == 1 and missed[0].path == "arch/arm64/core/smp.c"

    report = summarize_feedback(fb, missed, repo="zephyrproject-rtos/zephyr", prs_scanned=1)
    assert report["outcomes"] == {"fixed": 1, "dismissed": 1, "replied": 1, "ignored": 1}
    assert report["reactions"] == {"thumbs_up": 1, "thumbs_down": 0}
    md = render_feedback_markdown(report)
    assert "False-positive candidates (1)" in md
    assert "Missed maintainer threads (1)" in md


def test_cli_parses_benchmark_compare_and_feedback():
    parser = build_parser()
    a1 = parser.parse_args(["benchmark", "compare", "runs/base", "runs/cand", "--json", "out.json"])
    assert a1.bcmd == "compare" and a1.baseline == "runs/base" and a1.candidate == "runs/cand"
    a2 = parser.parse_args(
        ["benchmark", "feedback", "--repository", "zephyrproject-rtos/zephyr", "--pr", "100", "--pr", "101"]
    )
    assert a2.bcmd == "feedback" and a2.pr == [100, 101]
