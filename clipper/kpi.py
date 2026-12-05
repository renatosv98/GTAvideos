"""The team's scoreboard (pure Python, no Claude): are views going up, and what drives them.

Every number compares like with like: views at ~48 h after a post went live (age-matched), so a new post is never
compared with a two-week-old one. The manager and growth agents read this before they judge or plan anything.
"""
from __future__ import annotations

import json
import statistics as st
from datetime import datetime, timedelta, timezone

from . import db

AGE_H, AGE_TOL = 48, 14


def _q(sql: str, *args) -> list:
    with db.connect() as conn:
        try:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]
        except Exception:  # table missing in a fresh/test database
            return []


def at48() -> list[dict]:
    """One row per (clip, platform): views closest to 48 h after it went live, + publish time and clip facts."""
    rows = _q(
        "WITH x AS (SELECT clip_id, platform, views, likes, comments, age_hours, "
        "datetime(captured_at, printf('-%d minutes', CAST(age_hours*60 AS INT))) AS pub, "
        "ROW_NUMBER() OVER (PARTITION BY clip_id, platform ORDER BY ABS(age_hours - ?)) AS r FROM stats) "
        "SELECT x.*, c.edit_json, c.score, s.creator_id FROM x JOIN clips c ON c.id = x.clip_id "
        "JOIN streams s ON s.id = c.stream_id WHERE x.r = 1 AND ABS(x.age_hours - ?) <= ? AND x.views IS NOT NULL",
        AGE_H, AGE_H, AGE_TOL)
    for r in rows:
        cuts = json.loads(r.pop("edit_json") or "{}").get("cuts") or []
        r["seconds"] = sum(b - a for a, b in cuts) if cuts else None
    return rows


def _med(v: list) -> str:
    return f"{int(st.median(v)):,}" if v else "-"


def scorecard() -> str:
    rows = at48()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    out = ["Views at 48 h after posting (median per post, age-matched; n = posts measured)."]

    def window(days_from: int, days_to: int, plat: str) -> list[int]:
        a, b = now - timedelta(days=days_from), now - timedelta(days=days_to)
        return [r["views"] for r in rows if r["platform"] == plat
                and a <= datetime.fromisoformat(r["pub"]) < b]

    out.append("| Platform | last 7 days | 7-14 days ago | 14-21 days ago | trend |")
    out.append("|---|---|---|---|---|")
    for plat in sorted({r["platform"] for r in rows}):
        w = [window(9, 2, plat), window(16, 9, plat), window(23, 16, plat)]  # 48 h stats lag 2 days
        trend = ("-" if not (w[0] and w[1]) else
                 f"{(st.median(w[0]) / max(1, st.median(w[1])) - 1) * 100:+.0f}% vs previous week")
        out.append(f"| {plat} | {_med(w[0])} (n={len(w[0])}) | {_med(w[1])} (n={len(w[1])}) | "
                   f"{_med(w[2])} (n={len(w[2])}) | {trend} |")

    yt = [r for r in rows if r["platform"] == "youtube"]
    buckets = {"<20 s": lambda s: s < 20, "20-30 s": lambda s: 20 <= s < 30, "30 s+": lambda s: s >= 30}
    out.append("\nYouTube by clip length: " + ", ".join(
        f"{k} {_med([r['views'] for r in yt if r['seconds'] and f(r['seconds'])])} "
        f"(n={sum(1 for r in yt if r['seconds'] and f(r['seconds']))})" for k, f in buckets.items()))
    by_c: dict[str, list[int]] = {}
    for r in yt:
        by_c.setdefault(r["creator_id"], []).append(r["views"])
    out.append("YouTube by creator: " + ", ".join(
        f"{c} {_med(v)} (n={len(v)})" for c, v in sorted(by_c.items(), key=lambda kv: -st.median(kv[1]))))
    sb = {"selector score <50": lambda s: s < 50, "50-64": lambda s: 50 <= s < 65, "65+": lambda s: s >= 65}
    out.append("YouTube by selector's viral_chance: " + ", ".join(
        f"{k} {_med([r['views'] for r in yt if r['score'] is not None and f(r['score'])])}" for k, f in sb.items())
        + " (if these are flat, the selector's score does not predict views)")
    ig = sorted((r for r in rows if r["platform"] == "instagram"), key=lambda r: r["pub"])[-40:]
    if ig:
        likes = sum(r["likes"] or 0 for r in ig) / max(1, sum(r["views"] or 0 for r in ig)) * 100
        out.append(f"Instagram last {len(ig)} Reels: median {_med([r['views'] for r in ig])} views, best "
                   f"{max(r['views'] for r in ig):,}, like rate {likes:.1f}%")

    q = _q("SELECT status, COUNT(*) AS n, MAX(slot_at) AS last FROM clips WHERE status='approved' AND id NOT IN "
           "(SELECT clip_id FROM uploads WHERE status IN ('scheduled','published','inbox')) GROUP BY status")
    if q:
        last = (q[0]["last"] or "")[:10]
        out.append(f"\nQueue: {q[0]['n']} approved clips not live anywhere yet; the last is booked for {last}.")
    qa = _q("SELECT SUM(review_notes LIKE 'QA:%') AS rej, SUM(review_notes LIKE '%QA passed%') AS ok FROM clips "
            "WHERE created_at > datetime('now','-7 days')")
    if qa and (qa[0]["ok"] or qa[0]["rej"]):
        ok, rej = qa[0]["ok"] or 0, qa[0]["rej"] or 0
        out.append(f"QA last 7 days: {ok} passed, {rej} rejected ({rej / max(1, ok + rej) * 100:.0f}% rejected).")
    return "\n".join(out)
