# Copyright (c) 2026 Chao Liu
# SPDX-License-Identifier: Apache-2.0

"""Read-only collector for real contributor and maintainer feedback on reviewed pull requests."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any

from ..review.discussion import TRUSTED_BOTS, sanitize
from ..review.followup import THUMBS_DOWN, TrustFn, answered_marker, parse_posted
from ..review.github_api import GitHub, GitHubError
from ..review.render import inline_marker

THUMBS_UP = "+1"
_MAINTAINER_TRUST = {"maintainer", "collaborator"}
_MIN_MISSED_CHARS = 40


@dataclass
class CommentFeedback:
    pr_number: int
    comment_id: int
    path: str
    line: int
    title: str
    severity: str
    outcome: str  # fixed | dismissed | replied | ignored
    how: str  # bot_resolved | outdated | human_resolved | thumbs_down | human_replied | untouched
    thumbs_up: int = 0
    thumbs_down: int = 0
    resolved_by: str = ""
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
    url: str = ""


def _is_bot(user: dict[str, Any] | None) -> bool:
    u = user or {}
    login = str(u.get("login") or "")
    return u.get("type") == "Bot" or login.endswith("[bot]") or login in TRUSTED_BOTS


def _reactions(gh: GitHub, comment_id: int) -> tuple[int, int]:
    try:
        items = gh.review_comment_reactions(comment_id)
    except GitHubError:
        return 0, 0
    up = sum(1 for r in items if r.get("content") == THUMBS_UP and not _is_bot(r.get("user")))
    down = sum(1 for r in items if r.get("content") == THUMBS_DOWN and not _is_bot(r.get("user")))
    return up, down


def collect_pr_feedback(
    gh: GitHub,
    number: int,
    *,
    tag: str = "zephyr-reviewer",
    pr_author: str = "",
    trust_fn: TrustFn | None = None,
) -> tuple[list[CommentFeedback], list[MissedThread]]:
    """Collect feedback signals on bot comments and potential missed maintainer threads for one PR."""
    prefix = inline_marker(tag, "")[:-4]
    answered_prefix = answered_marker(tag, "")[:-4]
    ours_marker = f"<!-- {tag}:"

    threads = gh.review_threads(number)
    by_comment: dict[int, dict[str, Any]] = {}
    for t in threads:
        for cid in t.get("comment_ids") or []:
            if cid is not None:
                by_comment[int(cid)] = t

    comments = gh.review_comments(number)
    answered_threads: set[str] = set()
    replies_by_root: dict[int, list[dict[str, Any]]] = {}
    bot_roots: list[dict[str, Any]] = []
    human_roots: list[dict[str, Any]] = []

    for raw in comments:
        cid = int(raw.get("id") or 0)
        body = str(raw.get("body") or "")
        thread = by_comment.get(cid)
        if answered_prefix in body and thread and thread.get("id"):
            answered_threads.add(str(thread["id"]))
        if raw.get("in_reply_to_id"):
            replies_by_root.setdefault(int(raw["in_reply_to_id"]), []).append(raw)
        elif prefix in body and thread and thread.get("id"):
            bot_roots.append(raw)
        elif not _is_bot(raw.get("user")) and thread and thread.get("id"):
            human_roots.append(raw)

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
        up, down = _reactions(gh, cid)

        human_replies: list[dict[str, str]] = []
        for rep in sorted(replies_by_root.get(cid, []), key=lambda r: int(r.get("id") or 0)):
            rbody = str(rep.get("body") or "")
            if ours_marker in rbody:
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
        bot_closed = tid in answered_threads or (resolved and resolved_by and resolved_by == bot_login)

        if down > 0:
            outcome, how = "dismissed", "thumbs_down"
        elif resolved and not bot_closed:
            outcome, how = "dismissed", "human_resolved"
        elif bot_closed:
            outcome, how = "fixed", "bot_resolved"
        elif outdated:
            outcome, how = "fixed", "outdated"
        elif human_replies:
            outcome, how = "replied", "human_replied"
        else:
            outcome, how = "ignored", "untouched"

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
                replies=human_replies,
                url=str(raw.get("html_url") or ""),
            )
        )

    missed: list[MissedThread] = []
    if bot_roots:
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
            missed.append(
                MissedThread(
                    pr_number=number,
                    thread_id=str(thread["id"]),
                    path=path,
                    line=int(thread.get("line") or raw.get("line") or raw.get("original_line") or 0),
                    author=login,
                    trust=trust or "reviewer",
                    excerpt=text[:300],
                    url=str(raw.get("html_url") or ""),
                )
            )

    return feedback, missed


def summarize_feedback(
    comments: list[CommentFeedback],
    missed: list[MissedThread],
    *,
    repo: str = "",
    prs_scanned: int = 0,
) -> dict[str, Any]:
    """Aggregate collected PR feedback into summary metrics and candidate benchmark cases."""
    outcomes = Counter(c.outcome for c in comments)
    by_severity: dict[str, dict[str, int]] = {}
    for c in comments:
        bucket = by_severity.setdefault(c.severity, {"fixed": 0, "dismissed": 0, "replied": 0, "ignored": 0})
        bucket[c.outcome] = bucket.get(c.outcome, 0) + 1

    total = len(comments)
    return {
        "repo": repo,
        "prs_scanned": prs_scanned,
        "bot_comments_total": total,
        "outcomes": {k: outcomes.get(k, 0) for k in ("fixed", "dismissed", "replied", "ignored")},
        "rates": {
            "fixed_rate": round(outcomes.get("fixed", 0) / total, 3) if total else None,
            "dismissed_rate": round(outcomes.get("dismissed", 0) / total, 3) if total else None,
            "ignored_rate": round(outcomes.get("ignored", 0) / total, 3) if total else None,
        },
        "reactions": {
            "thumbs_up": sum(c.thumbs_up for c in comments),
            "thumbs_down": sum(c.thumbs_down for c in comments),
        },
        "by_severity": by_severity,
        "false_positive_candidates": [asdict(c) for c in comments if c.outcome == "dismissed"],
        "replied_threads": [asdict(c) for c in comments if c.replies],
        "missed_bug_candidates": [asdict(m) for m in missed],
        "comments": [asdict(c) for c in comments],
    }


def render_feedback_markdown(report: dict[str, Any]) -> str:
    """Render an aggregated PR feedback report as concise Markdown."""
    o = report["outcomes"]
    r = report["rates"]
    rx = report["reactions"]
    total = report["bot_comments_total"]

    def pct(v: float | None) -> str:
        return f"{v * 100:.1f}%" if v is not None else "n/a"

    lines = [
        f"# PR feedback summary ({report['repo'] or 'local'})",
        "",
        f"PRs scanned: **{report['prs_scanned']}** | Bot inline comments: **{total}** | "
        f"Reactions: +{rx['thumbs_up']} / -{rx['thumbs_down']}",
        "",
        "| Outcome | Count | Share |",
        "| --- | ---: | ---: |",
        f"| Fixed (bot resolved / outdated) | {o['fixed']} | {pct(r['fixed_rate'])} |",
        f"| Dismissed (human resolved / thumbs down) | {o['dismissed']} | {pct(r['dismissed_rate'])} |",
        f"| Replied (human reply, open) | {o['replied']} | {pct(round(o['replied'] / total, 3) if total else None)} |",
        f"| Ignored (untouched) | {o['ignored']} | {pct(r['ignored_rate'])} |",
        "",
    ]

    fps = report["false_positive_candidates"]
    if fps:
        lines += [f"## False-positive candidates ({len(fps)})", ""]
        for c in fps[:20]:
            lines.append(
                f"- PR #{c['pr_number']} `{c['path']}:{c['line']}` [{c['severity']}] ({c['how']}): {c['title']}"
            )
        lines.append("")

    missed = report["missed_bug_candidates"]
    if missed:
        lines += [f"## Missed maintainer threads ({len(missed)})", ""]
        for m in missed[:20]:
            lines.append(f"- PR #{m['pr_number']} `{m['path']}:{m['line']}` (@{m['author']}): {m['excerpt']}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
