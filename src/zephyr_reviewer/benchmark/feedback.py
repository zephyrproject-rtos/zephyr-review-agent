# Copyright (c) 2026 Chao Liu
# SPDX-License-Identifier: Apache-2.0

"""Read-only collector for contributor and maintainer feedback on reviewed pull requests."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any

from ..review.discussion import TRUSTED_BOTS, sanitize
from ..review.followup import THUMBS_DOWN, TrustFn, answered_marker, parse_posted
from ..review.github_api import GitHub, GitHubError
from ..review.render import inline_marker, marker

THUMBS_UP = "+1"
_MAINTAINER_TRUST = {"maintainer", "collaborator"}
_MIN_MISSED_CHARS = 40
_FIXED_LABEL = re.compile(r"^\*\*Fixed since review\*\*(?:\s*·|\s|$)")
_WITHDRAWN_LABEL = re.compile(r"^\*\*Withdrawn\*\*(?:\s*·|\s|$)")


@dataclass
class CommentFeedback:
    pr_number: int
    comment_id: int
    path: str
    line: int
    title: str
    severity: str
    outcome: str
    how: str
    thumbs_up: int = 0
    thumbs_down: int = 0
    resolved_by: str = ""
    outdated: bool = False
    replies: list[dict[str, str]] = field(default_factory=list)
    url: str = ""


@dataclass
class MissedThread:
    pr_number: int
    thread_id: str
    path: str
    line: int
    author: str
    trust: str
    excerpt: str
    created_at: str = ""
    url: str = ""


def _is_bot(user: dict[str, Any] | None) -> bool:
    u = user or {}
    login = str(u.get("login") or "")
    return u.get("type") == "Bot" or login.endswith("[bot]") or login in TRUSTED_BOTS


def _reactions(gh: GitHub, raw: dict[str, Any]) -> tuple[int, int]:
    """Count non-bot +1/-1 reactions, skipping the extra API call when payload counts are already zero."""
    embedded = raw.get("reactions")
    if isinstance(embedded, dict):
        e_up = int(embedded.get(THUMBS_UP) or 0)
        e_down = int(embedded.get(THUMBS_DOWN) or 0)
        if e_up == 0 and e_down == 0:
            return 0, 0
    try:
        items = gh.review_comment_reactions(int(raw["id"]))
    except GitHubError:
        if isinstance(embedded, dict):
            return int(embedded.get(THUMBS_UP) or 0), int(embedded.get(THUMBS_DOWN) or 0)
        return 0, 0
    up = sum(1 for r in items if r.get("content") == THUMBS_UP and not _is_bot(r.get("user")))
    down = sum(1 for r in items if r.get("content") == THUMBS_DOWN and not _is_bot(r.get("user")))
    return up, down


def search_reviewed_prs(
    gh: GitHub,
    *,
    label: str = "ai-review",
    since: str | None = None,
    query: str = "",
    limit: int = 20,
) -> list[int]:
    """Search closed pull requests in the repository with pagination above 30 results."""
    parts = [f"repo:{gh.repo}", "is:pr", "is:closed"]
    if label:
        parts.append(f'label:"{label}"')
    if since:
        parts.append(f"closed:>={since}")
    if query.strip():
        parts.append(query.strip())
    q = " ".join(parts)

    numbers: list[int] = []
    seen: set[int] = set()
    # Keep per_page fixed across pages so page offsets stay aligned; trim to limit at the end.
    per_page = min(100, max(1, limit))
    page = 1
    while len(numbers) < limit:
        data = gh._request(
            "GET",
            "/search/issues",
            params={"q": q, "sort": "updated", "order": "desc", "per_page": per_page, "page": page},
        ).json()
        items = list(data.get("items") or []) if isinstance(data, dict) else []
        if not items:
            break
        for it in items:
            num = it.get("number")
            if num and int(num) not in seen:
                seen.add(int(num))
                numbers.append(int(num))
        if len(items) < per_page:
            break
        page += 1
    return numbers[:limit]


def _closing_heading(body: str) -> str:
    """First non-comment, non-blank line of a closing reply (where PR #57 places its bold label)."""
    for raw in body.splitlines():
        ln = raw.strip()
        if not ln or ln.startswith("<!--"):
            continue
        return ln
    return ""


def _classify_bot_closing_reply(bodies: list[str]) -> tuple[str, str]:
    """Match PR #57 bold closing labels without misfiring on prose text in the reply body."""
    for body in reversed(bodies):
        heading = _closing_heading(body)
        if _FIXED_LABEL.match(heading):
            return "bot_fixed", "bot_fixed"
        if _WITHDRAWN_LABEL.match(heading):
            return "bot_withdrawn", "bot_withdrawn"
    return "bot_closed_unclear", "bot_closed_unclear"


def collect_pr_feedback(
    gh: GitHub,
    number: int,
    *,
    tag: str = "zephyr-reviewer",
    pr_author: str = "",
    trust_fn: TrustFn | None = None,
) -> tuple[bool, list[CommentFeedback], list[MissedThread], list[MissedThread]]:
    """Collect feedback on one PR: (was_reviewed, bot_comments, missed_after_review, preexisting_human_threads)."""
    summary_tag = marker(tag)
    prefix = inline_marker(tag, "")[:-4]
    answered_prefix = answered_marker(tag, "")[:-4]
    ours_marker = f"<!-- {tag}:"

    summary_times: list[str] = []
    for ic in gh.issue_comments(number):
        ibody = str(ic.get("body") or "")
        if summary_tag in ibody or ours_marker in ibody:
            ts = str(ic.get("created_at") or "")
            if ts:
                summary_times.append(ts)
            else:
                summary_times.append("")

    threads = gh.review_threads(number)
    by_comment: dict[int, dict[str, Any]] = {}
    for t in threads:
        for cid in t.get("comment_ids") or []:
            if cid is not None:
                by_comment[int(cid)] = t

    comments = gh.review_comments(number)
    answered_bodies: dict[str, list[str]] = {}
    replies_by_root: dict[int, list[dict[str, Any]]] = {}
    bot_roots: list[dict[str, Any]] = []
    human_roots: list[dict[str, Any]] = []

    for raw in comments:
        cid = int(raw.get("id") or 0)
        body = str(raw.get("body") or "")
        thread = by_comment.get(cid)
        if answered_prefix in body and thread and thread.get("id"):
            answered_bodies.setdefault(str(thread["id"]), []).append(body)
        if raw.get("in_reply_to_id"):
            replies_by_root.setdefault(int(raw["in_reply_to_id"]), []).append(raw)
        elif prefix in body and thread and thread.get("id"):
            bot_roots.append(raw)
        elif not _is_bot(raw.get("user")) and thread and thread.get("id"):
            human_roots.append(raw)

    reviewed = bool(summary_times or bot_roots)
    if not reviewed:
        return False, [], [], []

    review_times = [t for t in summary_times if t] + [
        str(r.get("created_at") or "") for r in bot_roots if r.get("created_at")
    ]
    earliest_review_at = min(review_times) if review_times else ""

    bot_files: set[str] = set()
    feedback: list[CommentFeedback] = []

    for raw in sorted(bot_roots, key=lambda r: int(r.get("id") or 0)):
        cid = int(raw["id"])
        thread = by_comment[cid]
        tid = str(thread["id"])
        path = str(thread.get("path") or raw.get("path") or "")
        line = int(thread.get("line") or raw.get("line") or raw.get("original_line") or 0)
        bot_files.add(path)
        title, _, severity, _ = parse_posted(str(raw.get("body") or ""))
        up, down = _reactions(gh, raw)

        human_replies: list[dict[str, str]] = []
        for rep in sorted(replies_by_root.get(cid, []), key=lambda r: int(r.get("id") or 0)):
            rbody = str(rep.get("body") or "")
            if ours_marker in rbody or _is_bot(rep.get("user")):
                continue
            text = sanitize(rbody)
            if not text:
                continue
            ruser = rep.get("user") or {}
            login = str(ruser.get("login") or "unknown")
            role = "author" if pr_author and login == pr_author else "reviewer"
            human_replies.append({"author": login, "role": role, "excerpt": text[:300]})

        resolved = bool(thread.get("isResolved"))
        outdated = bool(thread.get("isOutdated"))
        resolved_by = str(thread.get("resolved_by") or "")
        bot_login = str((raw.get("user") or {}).get("login") or "")
        has_answered = tid in answered_bodies
        bot_closed = has_answered or (resolved and bool(resolved_by) and resolved_by == bot_login)

        if down > 0:
            outcome, how = "dismissed", "thumbs_down"
        elif bot_closed:
            outcome, how = _classify_bot_closing_reply(answered_bodies.get(tid, []))
        elif resolved:
            if not resolved_by:
                outcome, how = "resolved_unknown", "resolved_unknown"
            elif pr_author and resolved_by == pr_author:
                if outdated:
                    outcome, how = "author_resolved_outdated", "author_resolved_outdated"
                else:
                    outcome, how = "author_resolved", "author_resolved"
            elif outdated:
                outcome, how = "reviewer_resolved_outdated", "reviewer_resolved_outdated"
            else:
                outcome, how = "reviewer_resolved", "reviewer_resolved"
        elif outdated:
            outcome, how = "outdated", "outdated"
        elif human_replies:
            outcome, how = "replied", "human_replied"
        else:
            outcome, how = "untouched", "untouched"

        feedback.append(
            CommentFeedback(
                pr_number=number,
                comment_id=cid,
                path=path,
                line=line,
                title=title or "(untitled)",
                severity=severity or "unknown",
                outcome=outcome,
                how=how,
                thumbs_up=up,
                thumbs_down=down,
                resolved_by=resolved_by,
                outdated=outdated,
                replies=human_replies,
                url=str(raw.get("html_url") or ""),
            )
        )

    missed_after: list[MissedThread] = []
    preexisting: list[MissedThread] = []
    for raw in sorted(human_roots, key=lambda r: int(r.get("id") or 0)):
        cid = int(raw["id"])
        thread = by_comment[cid]
        path = str(thread.get("path") or raw.get("path") or "")
        if path in bot_files:
            continue
        user = raw.get("user") or {}
        login = str(user.get("login") or "unknown")
        if pr_author and login == pr_author:
            continue
        trust = trust_fn(login, False) if trust_fn else ""
        if trust_fn is not None and trust not in _MAINTAINER_TRUST:
            continue
        text = sanitize(str(raw.get("body") or ""))
        if len(text) < _MIN_MISSED_CHARS:
            continue
        created_at = str(raw.get("created_at") or "")
        item = MissedThread(
            pr_number=number,
            thread_id=str(thread["id"]),
            path=path,
            line=int(thread.get("line") or raw.get("line") or raw.get("original_line") or 0),
            author=login,
            trust=trust or "reviewer",
            excerpt=text[:300],
            created_at=created_at,
            url=str(raw.get("html_url") or ""),
        )
        if earliest_review_at and created_at and created_at < earliest_review_at:
            preexisting.append(item)
        else:
            missed_after.append(item)

    return True, feedback, missed_after, preexisting


OUTCOME_ORDER = (
    "bot_fixed",
    "author_resolved_outdated",
    "reviewer_resolved_outdated",
    "outdated",
    "bot_closed_unclear",
    "author_resolved",
    "resolved_unknown",
    "reviewer_resolved",
    "bot_withdrawn",
    "dismissed",
    "replied",
    "untouched",
)


def summarize_feedback(
    comments: list[CommentFeedback],
    missed: list[MissedThread],
    *,
    preexisting_threads: list[MissedThread] | None = None,
    repo: str = "",
    prs_scanned: int = 0,
    prs_reviewed: int | None = None,
) -> dict[str, Any]:
    """Aggregate collected PR feedback into honest outcome buckets and candidate lists."""
    preexisting_list = preexisting_threads or []
    outcomes = Counter(c.outcome for c in comments)
    by_severity: dict[str, dict[str, int]] = {}
    for c in comments:
        bucket = by_severity.setdefault(c.severity, {})
        bucket[c.outcome] = bucket.get(c.outcome, 0) + 1

    total = len(comments)
    reviewed_count = prs_scanned if prs_reviewed is None else prs_reviewed

    def rate(keys: tuple[str, ...]) -> float | None:
        return round(sum(outcomes.get(k, 0) for k in keys) / total, 3) if total else None

    return {
        "repo": repo,
        "prs_scanned": prs_scanned,
        "prs_reviewed": reviewed_count,
        "bot_comments_total": total,
        "outcomes": {k: outcomes.get(k, 0) for k in OUTCOME_ORDER},
        "rates": {
            "confirmed_fp_rate": rate(("dismissed",)),
            "bot_withdrawn_rate": rate(("bot_withdrawn",)),
            "likely_addressed_rate": rate(("bot_fixed", "author_resolved_outdated", "outdated")),
            "ambiguous_resolved_rate": rate(("bot_closed_unclear", "author_resolved", "resolved_unknown")),
            "untouched_rate": rate(("untouched",)),
        },
        "reactions": {
            "thumbs_up": sum(c.thumbs_up for c in comments),
            "thumbs_down": sum(c.thumbs_down for c in comments),
        },
        "by_severity": by_severity,
        "false_positive_candidates": [asdict(c) for c in comments if c.outcome == "dismissed"],
        "bot_withdrawn_candidates": [asdict(c) for c in comments if c.outcome == "bot_withdrawn"],
        "reviewer_resolved_candidates": [asdict(c) for c in comments if c.outcome == "reviewer_resolved"],
        "replied_threads": [asdict(c) for c in comments if c.replies],
        "missed_bug_candidates": [asdict(m) for m in missed],
        "preexisting_human_threads": [asdict(m) for m in preexisting_list],
        "comments": [asdict(c) for c in comments],
    }


def render_feedback_markdown(report: dict[str, Any]) -> str:
    """Render an aggregated PR feedback report as concise Markdown without @-mentioning users."""
    o = report["outcomes"]
    rx = report["reactions"]
    total = report["bot_comments_total"]

    def pct(n: int) -> str:
        return f"{(n / total) * 100:.1f}%" if total else "n/a"

    labels = [
        ("bot_fixed", "Bot marked fixed (`Fixed since review`)"),
        ("author_resolved_outdated", "Author resolved, outdated (likely fixed)"),
        ("reviewer_resolved_outdated", "Reviewer resolved, outdated"),
        ("outdated", "Outdated (open)"),
        ("bot_closed_unclear", "Bot closed (fixed or withdrawn, unclear)"),
        ("author_resolved", "Author resolved, not outdated (ambiguous)"),
        ("resolved_unknown", "Resolved, resolver unknown"),
        ("reviewer_resolved", "Reviewer resolved, not outdated"),
        ("bot_withdrawn", "Bot withdrawn (no fix identified)"),
        ("dismissed", "Thumbs-down reaction (confirmed false positive)"),
        ("replied", "Human reply (open)"),
        ("untouched", "Untouched (open, no reply)"),
    ]

    lines = [
        f"# PR feedback summary ({report['repo'] or 'local'})",
        "",
        f"PRs scanned: **{report['prs_scanned']}** (reviewed by tool: **{report['prs_reviewed']}**) | "
        f"Bot inline comments: **{total}** | Reactions: +{rx['thumbs_up']} / -{rx['thumbs_down']}",
        "",
        "| Outcome | Count | Share |",
        "| --- | ---: | ---: |",
    ]
    for key, label in labels:
        count = o.get(key, 0)
        if count or key in ("bot_fixed", "bot_withdrawn", "dismissed", "untouched"):
            lines.append(f"| {label} | {count} | {pct(count)} |")
    lines.append("")

    fps = report["false_positive_candidates"]
    if fps:
        lines += [f"## Confirmed false-positive candidates ({len(fps)})", ""]
        for c in fps[:20]:
            lines.append(
                f"- PR #{c['pr_number']} `{c['path']}:{c['line']}` [{c['severity']}] ({c['how']}): {c['title']}"
            )
        lines.append("")

    withdrawn = report.get("bot_withdrawn_candidates") or []
    if withdrawn:
        lines += [f"## Bot-withdrawn threads (no fix identified) ({len(withdrawn)})", ""]
        for c in withdrawn[:20]:
            lines.append(f"- PR #{c['pr_number']} `{c['path']}:{c['line']}` [{c['severity']}]: {c['title']}")
        lines.append("")

    rev_res = report["reviewer_resolved_candidates"]
    if rev_res:
        lines += [f"## Reviewer-resolved threads to inspect ({len(rev_res)})", ""]
        for c in rev_res[:20]:
            lines.append(
                f"- PR #{c['pr_number']} `{c['path']}:{c['line']}` [{c['severity']}] "
                f"(resolved by `{c['resolved_by']}`): {c['title']}"
            )
        lines.append("")

    missed = report["missed_bug_candidates"]
    if missed:
        lines += [f"## Maintainer threads opened after bot review ({len(missed)})", ""]
        for m in missed[:20]:
            lines.append(f"- PR #{m['pr_number']} `{m['path']}:{m['line']}` (`{m['author']}`): {m['excerpt']}")
        lines.append("")

    pre = report.get("preexisting_human_threads") or []
    if pre:
        lines.append(
            "Pre-existing maintainer threads opened before the tool reviewed the PR "
            f"(not counted as missed): {len(pre)}."
        )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
