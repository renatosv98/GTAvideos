"""Autopilot (launchd, every 3 h): new streams -> clips -> QA -> auto-approve; daily analyst; disk housekeeping.
Publishing runs separately every 15 min (`clipper publish-due`)."""
from __future__ import annotations

import fcntl
import shutil
import subprocess
import traceback
from datetime import date, datetime, timezone

from . import db, discover, health
from .agents import analyst
from .config import DATA, SETTINGS


def _cfg() -> dict:
    return SETTINGS.get("autopilot", {})


def _free_gb() -> float:
    return shutil.disk_usage(DATA).free / 1e9


def cleanup() -> None:
    """Delete stream recordings once clipped (render, QA and TikTok cuts all run inside process()).
    `keep_streams` (default 0) = how many of the newest recordings to keep anyway."""
    keep = int(_cfg().get("keep_streams", 0))
    with db.connect() as conn:
        rows = conn.execute("SELECT id, video_path FROM streams WHERE status='rendered' AND video_path IS NOT NULL "
                            "ORDER BY id DESC").fetchall()
        for r in rows[keep:]:
            d = (DATA / "streams" / r["video_path"].split("/streams/")[-1]).parent
            if d.is_dir() and d.parent == DATA / "streams":
                for f in d.glob("source.*"):
                    f.unlink()
                print(f"  cleanup: deleted recording of stream #{r['id']} ({d.name})")
            conn.execute("UPDATE streams SET video_path=NULL WHERE id=?", (r["id"],))


def _cycle_due() -> bool:
    """launchd wakes us every hour; run every `every_hours` (1 h during the launch fast lane)."""
    cfg = _cfg()
    every = float(cfg.get("every_hours", 3))
    fl = cfg.get("fast_lane") or {}
    if fl and date.fromisoformat(fl["from"]) <= date.today() <= date.fromisoformat(fl["to"]):
        every = float(fl.get("every_hours", 1))
    try:
        last = datetime.fromisoformat((DATA / "autopilot_last.txt").read_text().strip())
    except (OSError, ValueError):
        return True
    return (datetime.now(timezone.utc) - last).total_seconds() >= every * 3600 - 300


def _online(wait: float = 120.0, hosts: tuple[str, ...] = ("www.youtube.com", "api.anthropic.com")) -> bool:
    """Waking from sleep (seen 16-19 Dec, Mac on battery) the Wi-Fi often isn't back yet, so every agent crashed on
    DNS errors and the 3 h cycle was wasted. Wait for DNS up to `wait` seconds."""
    import socket
    import time
    end = time.monotonic() + wait
    while True:
        try:
            for h in hosts:
                socket.getaddrinfo(h, 443)
            return True
        except OSError:
            if time.monotonic() >= end:
                return False
            time.sleep(10)


def _notify(msg: str) -> None:
    subprocess.run(["osascript", "-e", f'display notification "{msg}" with title "GTAuploads autopilot"'],
                   check=False)


def run() -> int:
    DATA.mkdir(parents=True, exist_ok=True)
    with open(DATA / "autopilot.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("autopilot already running; skipping")
            return 0
        from .pipeline import process

        if not _cycle_due():
            return 0
        if not _online():
            print("📡 No internet connection after waking: skipping; the cycle runs at the next hourly wake.")
            return 0
        (DATA / "autopilot_last.txt").write_text(datetime.now(timezone.utc).isoformat())

        cleanup()
        made = 0
        if _free_gb() < float(_cfg().get("min_free_gb", 40)):
            _notify(f"Disk almost full ({_free_gb():.0f} GB free): not downloading new streams.")
        elif __import__("clipper.live", fromlist=["active"]).active():
            print("scout: a live GTA stream is being clipped right now; other streams wait so it goes first")
        else:
            print("scout: looking for new GTA streams ...")
            for creator, url, title in discover.find_new()[: int(_cfg().get("max_streams_per_run", 2))]:
                print(f"\n=== {creator.display_name}: {title[:80]}\n    {url}")
                try:
                    n = len(process(url, creator.id))
                    made += n
                    with db.connect() as conn:
                        g6 = conn.execute("SELECT gta6 FROM streams WHERE url=?", (url,)).fetchone()
                    if n and g6 and g6[0]:
                        from . import compilation
                        try:
                            compilation.build(url)  # long video for watch hours (agent 9)
                        except Exception:
                            traceback.print_exc()
                except Exception as e:
                    traceback.print_exc()
                    _notify(f"{creator.display_name} stream failed: {str(e)[:120]}")
                cleanup()
            if made:
                with db.connect() as conn:
                    ok = conn.execute("SELECT COUNT(*) FROM clips WHERE status='approved' AND review_notes LIKE "
                                      "'auto-approved%' AND created_at > datetime('now','-1 day')").fetchone()[0]
                _notify(f"{made} new clips made, {ok} auto-approved and scheduled.")
        if analyst.due():
            try:
                analyst.run()
            except Exception:
                traceback.print_exc()
        from .agents import growth
        if growth.due():
            try:
                growth.run()
            except Exception:
                traceback.print_exc()
        from .agents import monetization
        if monetization.due():
            try:
                monetization.run()
            except Exception:
                traceback.print_exc()
        from .agents import growth as _g, manager
        if _g.research_due():  # market research (web) every ~3 days, before packaging uses it
            try:
                _g.research()
            except Exception:
                traceback.print_exc()
        try:  # every cycle: YouTube status sync + packaging for queued clips
            for note in manager.reconcile():
                print(f"  manager: {note}")
        except Exception:
            traceback.print_exc()
        if manager.due():  # last: reviews what everyone else just did
            try:
                manager.run()
            except Exception:
                traceback.print_exc()
        health.notify(health.check())
    return 0
