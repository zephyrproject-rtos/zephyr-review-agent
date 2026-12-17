# Copyright (c) 2026 Chao Liu
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for benchmark A/B comparison and PR feedback collection."""

from __future__ import annotations

import json
from typing import Any

from zephyr_reviewer.benchmark.compare import compare_run_sets, compare_runs, load_run, render_comparison
from zephyr_reviewer.benchmark.feedback import (
    collect_pr_feedback,
    render_feedback_markdown,
    search_reviewed_prs,
    summarize_feedback,
)
from zephyr_reviewer.cli import build_parser
from zephyr_reviewer.review.followup import answered_marker
from zephyr_reviewer.review.render import inline_marker, marker


def _row(
    commit: str,
    *,
    fixed_by: str = "fix00001",
    completed: bool = True,
    verdict: str | None = "MISSED",
    explanation: str = "checked",
    findings: int = 0,
    matched_finding: int = 0,
    source: str = "trailer",
    tokens: int = 1000,
    cost_usd: float = 0.01,
    subject: str = "kernel: fix",
) -> dict[str, Any]:
    return {
        "commit": commit,
        "fixed_by": fixed_by,
        "source": source,
        "subsystem": "Kernel",
        "commit_subject": subject,
        "completed": completed,
        "verdict": verdict,
        "explanation": explanation,
        "matched_finding": matched_finding,
        "findings": findings,
        "tokens": tokens,
        "cost_usd": cost_usd,
    }


def test_compare_runs_excludes_failures_pairs_by_fixed_by_and_tracks_aa(tmp_path):
    base1 = {
        "results": [
            # Consistent improvement across all baseline runs -> improvements.
            _row("aaaa1111aaaa", fixed_by="fix11111", verdict="MISSED", findings=2, matched_finding=0, subject="bug A"),
            # Same commit SHA, different fixed_by: disagrees between base1/base2 -> inconsistent_flips.
            _row("aaaa1111aaaa", fixed_by="fix22222", verdict="MISSED", findings=1, matched_finding=0, subject="bug B"),
            # Disagrees between base1/base2 AND candidate fails on it: still counted in baseline_aa.
            _row("bbbb2222bbbb", fixed_by="fix33333", verdict="DETECTED", findings=1, matched_finding=1, subject="out"),
            # Judge failure on candidate: excluded, not counted as regression.
            _row(
                "cccc3333cccc", fixed_by="fix44444", verdict="DETECTED", findings=1, matched_finding=1, subject="jerr"
            ),
            # Unparseable judge answer (empty explanation + MISSED): excluded.
            _row(
                "ffff6666ffff", fixed_by="fix55555", verdict="DETECTED", findings=1, matched_finding=1, subject="jbad"
            ),
            # Unjudged entry (--no-judge), failed on candidate: must NOT count as cleared finding.
            _row("dddd4444dddd", fixed_by="", verdict=None, findings=1, subject="unjudged outage"),
            _row("eeee5555eeee", fixed_by="", verdict=None, findings=0, subject="unjudged quiet"),
        ]
    }
    base2 = {
        "results": [
            _row("aaaa1111aaaa", fixed_by="fix11111", verdict="MISSED", findings=2, matched_finding=0, subject="bug A"),
            _row(
                "aaaa1111aaaa",
                fixed_by="fix22222",
                verdict="PARTIALLY_DETECTED",
                findings=1,
                matched_finding=1,
                subject="bug B",
            ),
            _row("bbbb2222bbbb", fixed_by="fix33333", verdict="MISSED", findings=1, matched_finding=0, subject="out"),
            _row(
                "cccc3333cccc", fixed_by="fix44444", verdict="DETECTED", findings=1, matched_finding=1, subject="jerr"
            ),
            _row(
                "ffff6666ffff", fixed_by="fix55555", verdict="DETECTED", findings=1, matched_finding=1, subject="jbad"
            ),
            _row("dddd4444dddd", fixed_by="", verdict=None, findings=1, subject="unjudged outage"),
            _row("eeee5555eeee", fixed_by="", verdict=None, findings=0, subject="unjudged quiet"),
        ]
    }
    cand = {
        "results": [
            _row(
                "aaaa1111aaaa", fixed_by="fix11111", verdict="DETECTED", findings=1, matched_finding=1, subject="bug A"
            ),
            _row(
                "aaaa1111aaaa", fixed_by="fix22222", verdict="DETECTED", findings=1, matched_finding=1, subject="bug B"
            ),
            _row(
                "bbbb2222bbbb",
                fixed_by="fix33333",
                completed=False,
                verdict="MISSED",
                findings=0,
                tokens=0,
                cost_usd=0.0,
                subject="out",
            ),
            _row(
                "cccc3333cccc",
                fixed_by="fix44444",
                verdict="MISSED",
                explanation="judge failed: timeout",
                findings=1,
                subject="jerr",
            ),
            _row(
                "ffff6666ffff",
                fixed_by="fix55555",
                verdict="MISSED",
                explanation="",
                matched_finding=0,
                findings=1,
                subject="jbad",
            ),
            _row(
                "dddd4444dddd",
                fixed_by="",
                completed=False,
                verdict=None,
                findings=0,
                tokens=0,
                cost_usd=0.0,
                subject="unjudged outage",
            ),
            _row("eeee5555eeee", fixed_by="", verdict=None, findings=1, subject="unjudged quiet"),
        ]
    }
    (tmp_path / "base1.json").write_text(json.dumps(base1), encoding="utf-8")
    (tmp_path / "base2.json").write_text(json.dumps(base2), encoding="utf-8")
    cand_dir = tmp_path / "cand"
    cand_dir.mkdir()
    (cand_dir / "results.json").write_text(json.dumps(cand), encoding="utf-8")

    diff = compare_runs(
        load_run(tmp_path / "base1.json"), load_run(cand_dir), aa_baseline=load_run(tmp_path / "base2.json")
    )
    assert diff["shared_entries"] == 7
    assert diff["comparable_judged"] == 2
    assert diff["comparable_unjudged"] == 1
    assert diff["excluded_entries"] == 4
    assert diff["regressions"] == []
    # Only the consistent shift is in improvements; the A/A-disagreeing entry is separated into inconsistent_flips.
    assert len(diff["improvements"]) == 1 and diff["improvements"][0]["fixed_by"] == "fix11111"
    assert len(diff["inconsistent_flips"]) == 1 and diff["inconsistent_flips"][0]["fixed_by"] == "fix22222"
    assert diff["unjudged_cleared_findings"] == []
    assert len(diff["unjudged_new_findings"]) == 1
    # baseline_aa covers all 5 entries valid in base1 & base2 (including bbbb2222bbbb where candidate failed).
    assert diff["baseline_aa"]["judged_entries"] == 5
    assert diff["baseline_aa"]["unstable_entries"] == 2
    assert diff["baseline_aa"]["flip_rate"] == 0.4
    # Totals cover the exact same 3 comparable entries on both sides (3 * 1000 tokens).
    assert diff["baseline"]["resources"]["tokens_total"] == 3000
    assert diff["candidate"]["resources"]["tokens_total"] == 3000

    md = render_comparison(diff)
    assert "Baseline A/A variation" in md
    assert "Flips with A/A disagreement" in md
    assert "Excluded entries (not counted in totals)" in md

    multi = compare_run_sets([base1, base2], [cand, cand])
    assert multi["candidate_aa"]["unstable_entries"] == 0


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _FakeGitHub:
    def __init__(self, threads, comments, reactions, issue_comments=None, search_items=None):
        self.repo = "zephyrproject-rtos/zephyr"
        self._threads = threads
        self._comments = comments
        self._reactions = reactions
        self._issue_comments = issue_comments or []
        self._search_items = search_items or []
        self.reaction_calls: list[int] = []
        self.search_queries: list[dict[str, Any]] = []

    def issue_comments(self, number: int) -> list[dict[str, Any]]:
        return self._issue_comments

    def review_threads(self, number: int) -> list[dict[str, Any]]:
        return self._threads

    def review_comments(self, number: int) -> list[dict[str, Any]]:
        return self._comments

    def review_comment_reactions(self, comment_id: int) -> list[dict[str, Any]]:
        self.reaction_calls.append(comment_id)
        return self._reactions.get(comment_id, [])

    def _request(self, method: str, path: str, *, params=None):
        self.search_queries.append(dict(params or {}))
        page = int((params or {}).get("page") or 1)
        per_page = int((params or {}).get("per_page") or 30)
        start = (page - 1) * per_page
        return _FakeResponse({"items": self._search_items[start : start + per_page]})


def test_collect_pr_feedback_separates_bot_outcomes_author_fixes_and_timestamps():
    tag = "zephyr-reviewer"
    issue_comments = [
        {"id": 1, "created_at": "2026-12-10T10:00:00Z", "body": f"{marker(tag)}\nSummary comment."},
    ]
    threads = [
        # Bot withdrew its own comment (PR #57 wording): tracked separately from confirmed false positives.
        {
            "id": "T1",
            "isResolved": True,
            "isOutdated": False,
            "path": "kernel/a.c",
            "line": 10,
            "resolved_by": "github-actions[bot]",
            "comment_ids": [101, 102],
        },
        # Bot marked fixed (PR #57 wording).
        {
            "id": "T2",
            "isResolved": True,
            "isOutdated": True,
            "path": "kernel/b.c",
            "line": 20,
            "resolved_by": "github-actions[bot]",
            "comment_ids": [103, 104],
        },
        # Older bot "Does not apply" whose prose mentions "withdrawn": must stay bot_closed_unclear.
        {
            "id": "T3",
            "isResolved": True,
            "isOutdated": False,
            "path": "kernel/c.c",
            "line": 30,
            "resolved_by": "github-actions[bot]",
            "comment_ids": [105, 106],
        },
        # Author resolved outdated thread: likely addressed, NOT dismissed.
        {
            "id": "T4",
            "isResolved": True,
            "isOutdated": True,
            "path": "kernel/d.c",
            "line": 40,
            "resolved_by": "author1",
            "comment_ids": [107, 108],
        },
        # Resolved with unknown resolver login: NOT assumed human-resolved.
        {
            "id": "T5",
            "isResolved": True,
            "isOutdated": False,
            "path": "kernel/e.c",
            "line": 50,
            "resolved_by": "",
            "comment_ids": [109],
        },
        # Thumbs-down reaction: confirmed false positive; reply from another bot ignored.
        {
            "id": "T6",
            "isResolved": False,
            "isOutdated": False,
            "path": "kernel/f.c",
            "line": 60,
            "resolved_by": "",
            "comment_ids": [110, 111],
        },
        # Maintainer thread opened BEFORE bot review: preexisting, NOT missed.
        {
            "id": "T7",
            "isResolved": False,
            "isOutdated": False,
            "path": "arch/arm64/core/mmu.c",
            "line": 70,
            "resolved_by": "",
            "comment_ids": [201],
        },
        # Maintainer thread opened AFTER bot review: genuine missed candidate.
        {
            "id": "T8",
            "isResolved": False,
            "isOutdated": False,
            "path": "arch/arm64/core/smp.c",
            "line": 80,
            "resolved_by": "",
            "comment_ids": [202],
        },
    ]
    zero_rx = {"+1": 0, "-1": 0}
    comments = [
        {
            "id": 101,
            "path": "kernel/a.c",
            "line": 10,
            "created_at": "2026-12-10T10:00:01Z",
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "reactions": zero_rx,
            "body": f"{inline_marker(tag, 'k1')}\n**Wrong claim** · medium\nBody.",
        },
        {
            "id": 102,
            "in_reply_to_id": 101,
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "body": f"{answered_marker(tag, 'deadbeef')}\n**Withdrawn** · at deadbeef1234\n\nDoes not hold.",
        },
        {
            "id": 103,
            "path": "kernel/b.c",
            "line": 20,
            "created_at": "2026-12-10T10:00:01Z",
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "reactions": {"+1": 1, "-1": 0},
            "body": f"{inline_marker(tag, 'k2')}\n**Real bug** · high\nBody.",
        },
        {
            "id": 104,
            "in_reply_to_id": 103,
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "body": f"{answered_marker(tag, 'deadbeef')}\n**Fixed since review** · at deadbeef1234\n\nResolved.",
        },
        {
            "id": 105,
            "path": "kernel/c.c",
            "line": 30,
            "created_at": "2026-12-10T10:00:01Z",
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "reactions": zero_rx,
            "body": f"{inline_marker(tag, 'k3')}\n**Legacy closed** · low\nBody.",
        },
        {
            "id": 106,
            "in_reply_to_id": 105,
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "body": (
                f"{answered_marker(tag, 'deadbeef')}\n**Does not apply** · at deadbeef1234\n\n"
                "The proposal was withdrawn by caller."
            ),
        },
        {
            "id": 107,
            "path": "kernel/d.c",
            "line": 40,
            "created_at": "2026-12-10T10:00:01Z",
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "reactions": zero_rx,
            "body": f"{inline_marker(tag, 'k4')}\n**Author fixed** · medium\nBody.",
        },
        {
            "id": 108,
            "in_reply_to_id": 107,
            "user": {"login": "author1", "type": "User"},
            "body": "Done, compare against 0 now.",
        },
        {
            "id": 109,
            "path": "kernel/e.c",
            "line": 50,
            "created_at": "2026-12-10T10:00:01Z",
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "reactions": zero_rx,
            "body": f"{inline_marker(tag, 'k5')}\n**Unknown resolver** · low\nBody.",
        },
        {
            "id": 110,
            "path": "kernel/f.c",
            "line": 60,
            "created_at": "2026-12-10T10:00:01Z",
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "reactions": {"+1": 0, "-1": 1},
            "body": f"{inline_marker(tag, 'k6')}\n**Thumbs down** · medium\nBody.",
        },
        {
            "id": 111,
            "in_reply_to_id": 110,
            "user": {"login": "codecov[bot]", "type": "Bot"},
            "body": "Automated coverage update.",
        },
        {
            "id": 201,
            "path": "arch/arm64/core/mmu.c",
            "line": 70,
            "created_at": "2026-12-10T09:00:00Z",
            "user": {"login": "npitre", "type": "User"},
            "body": "Pre-existing review comment opened before the automated review ever ran on this PR.",
        },
        {
            "id": 202,
            "path": "arch/arm64/core/smp.c",
            "line": 80,
            "created_at": "2026-12-10T11:00:00Z",
            "user": {"login": "npitre", "type": "User"},
            "body": "With CONFIG_ASSERT=n this falls through and delivers the wrong IPI handler on secondary cores.",
        },
    ]
    reactions = {
        103: [{"content": "+1", "user": {"login": "author1", "type": "User"}}],
        110: [{"content": "-1", "user": {"login": "npitre", "type": "User"}}],
    }

    gh = _FakeGitHub(threads, comments, reactions, issue_comments=issue_comments)
    trust_map = {"npitre": "maintainer", "author1": "external"}
    reviewed, fb, missed, pre = collect_pr_feedback(
        gh,
        12345,
        tag=tag,
        pr_author="author1",
        trust_fn=lambda login, is_bot: trust_map.get(login, "unknown"),
    )

    assert reviewed is True
    by_id = {c.comment_id: c for c in fb}
    assert by_id[101].outcome == "bot_withdrawn"
    assert by_id[103].outcome == "bot_fixed" and by_id[103].thumbs_up == 1
    assert by_id[105].outcome == "bot_closed_unclear"
    assert by_id[107].outcome == "author_resolved_outdated"
    assert by_id[109].outcome == "resolved_unknown"
    assert by_id[110].outcome == "dismissed" and by_id[110].replies == []
    # Reactions endpoint called only for comments with non-zero embedded counts (103 and 110).
    assert gh.reaction_calls == [103, 110]
    assert len(missed) == 1 and missed[0].path == "arch/arm64/core/smp.c"
    assert len(pre) == 1 and pre[0].path == "arch/arm64/core/mmu.c"

    report = summarize_feedback(fb, missed, preexisting_threads=pre, repo="zephyrproject-rtos/zephyr", prs_scanned=1)
    # Confirmed false positives include thumbs-down only; bot_withdrawn is tracked separately.
    assert len(report["false_positive_candidates"]) == 1 and report["false_positive_candidates"][0]["comment_id"] == 110
    assert len(report["bot_withdrawn_candidates"]) == 1 and report["bot_withdrawn_candidates"][0]["comment_id"] == 101
    md = render_feedback_markdown(report)
    assert "Bot withdrawn (no fix identified)" in md
    assert "Bot-withdrawn threads (no fix identified) (1)" in md
    assert "`npitre`" in md and "@npitre" not in md
    assert "Pre-existing maintainer threads opened before the tool reviewed the PR" in md


def test_collect_pr_feedback_catches_misses_when_bot_left_zero_inline_comments():
    tag = "zephyr-reviewer"
    gh = _FakeGitHub(
        threads=[
            {
                "id": "T1",
                "isResolved": False,
                "isOutdated": False,
                "path": "kernel/sched.c",
                "line": 12,
                "resolved_by": "",
                "comment_ids": [301],
            }
        ],
        comments=[
            {
                "id": 301,
                "path": "kernel/sched.c",
                "line": 12,
                "created_at": "2026-12-10T12:00:00Z",
                "user": {"login": "npitre", "type": "User"},
                "body": "This mutates held_mutexes outside mutex_lock on SMP and races with concurrent unlock.",
            }
        ],
        reactions={},
        issue_comments=[{"id": 1, "created_at": "2026-12-10T10:00:00Z", "body": f"{marker(tag)}\nNo issues found."}],
    )
    reviewed, fb, missed, pre = collect_pr_feedback(
        gh, 200, tag=tag, pr_author="author1", trust_fn=lambda login, is_bot: "maintainer"
    )
    assert reviewed is True and fb == [] and pre == []
    assert len(missed) == 1 and missed[0].path == "kernel/sched.c"


def test_search_reviewed_prs_paginates_above_30_with_fixed_per_page():
    all_items = [{"number": i} for i in range(1, 201)]
    for limit in (101, 150):
        gh = _FakeGitHub([], [], {}, search_items=all_items)
        nums = search_reviewed_prs(gh, label="ai-review", since="2026-12-01", limit=limit)
        assert nums == list(range(1, limit + 1))
        # Must keep per_page constant (100) so page offsets stay aligned and only 2 requests are sent.
        assert len(gh.search_queries) == 2
        assert [q["per_page"] for q in gh.search_queries] == [100, 100]
        assert [q["page"] for q in gh.search_queries] == [1, 2]
        assert "is:pr is:closed" in gh.search_queries[0]["q"]
        assert 'label:"ai-review"' in gh.search_queries[0]["q"]
        assert "is:issue" not in gh.search_queries[0]["q"]


def test_cli_parses_benchmark_compare_and_feedback():
    parser = build_parser()
    a1 = parser.parse_args(
        ["benchmark", "compare", "runs/base", "runs/cand", "--aa", "runs/base2", "--json", "out.json"]
    )
    assert a1.bcmd == "compare" and a1.aa == ["runs/base2"]
    a2 = parser.parse_args(
        ["benchmark", "feedback", "--repository", "zephyrproject-rtos/zephyr", "--label", "ai-review", "--limit", "50"]
    )
    assert a2.bcmd == "feedback" and a2.label == "ai-review" and a2.limit == 50
