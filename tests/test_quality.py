"""Story-complete cuts, a QA that hears the context, and a manager/growth that work from the scoreboard (5 Dec)."""
from pathlib import Path

from clipper import cuts, kpi
from clipper.agents import manager, qa, selector
from test_safety import scratch  # noqa: F401  (shared scratch-database fixture)


def _talk(*sentences, start=0.0, word=0.3, gap=0.05, pause=1.0):
    """Synthetic transcript: each sentence is a list of words spoken back to back, sentences split by `pause`."""
    out, t = [], start
    for s in sentences:
        for w in s.split():
            out.append({"w": w, "s": round(t, 2), "e": round(t + word, 2)})
            t += word + gap
        t += pause
    return out


W = _talk("vale ahora voy a robar ese coche", "corre corre que viene la poli",
          "me ha pillado no me lo creo tío", "jajaja qué desastre")


def test_cut_mid_sentence_is_detected():
    mid_start = W[3]["s"] + 0.1          # inside "a"
    mid_end = W[10]["e"] - 0.1           # chops a word of sentence 2
    assert "starts in the middle of a sentence" in cuts.issues([(mid_start, 9.0)], W)
    assert "ends in the middle of a sentence" in cuts.issues([(0.0, mid_end)], W)
    assert cuts.issues([(W[0]["s"] - 0.2, W[6]["e"] + 0.3)], W) == []


def test_snap_keeps_setup_and_payoff_whole():
    segs = cuts.snap([(W[2]["s"] + 0.1, W[16]["s"] + 0.1)], W)
    assert cuts.issues(segs, W) == []
    a, b = segs[0]
    assert a <= W[0]["s"]                 # moved back to the start of the sentence (setup kept)
    assert b >= W[20]["e"]                # moved forward to the end of the sentence (payoff kept)
    assert abs(a - W[2]["s"]) <= cuts.MAX_SHIFT and abs(b - W[16]["s"]) <= cuts.MAX_SHIFT


def test_snap_never_chops_a_word_or_jumps_far():
    long = _talk(" ".join(["bla"] * 40), word=0.25, gap=0.12)  # 15 s of non-stop talk, no sentence boundary
    segs = cuts.snap([(5.03, 10.0)], long)
    for a, b in segs:
        for t in (a, b):
            assert not any(w["s"] < t - 0.02 and w["e"] > t + 0.02 for w in long)
        assert abs(a - 5.03) <= cuts.MAX_SHIFT + 0.01 and abs(b - 10.0) <= cuts.MAX_SHIFT + 0.01


def test_selector_cuts_are_snapped(monkeypatch):
    report = {"words": W, "duration": 60, "signals": {"loudness_z": [0] * 60}, "spikes": [], "title": "t"}
    moment = {"start": W[2]["s"], "end": W[20]["e"], "what_happens": "x", "why_it_could_go_viral": "y"}
    pick = {"moment_id": 0, "keep_segments": [{"start": W[2]["s"] + 0.1, "end": W[16]["s"] + 0.1}], "hook": "h",
            "viral_chance": 60, "title": "t", "caption": "c", "hashtags": [], "music_mood": "funny",
            "reason": "r", "risk_notes": "none"}
    monkeypatch.setattr(selector, "_frames", lambda *a, **k: [])
    monkeypatch.setattr(selector, "_context", lambda creator: "")
    seen = {}

    def fake(system, prompt, schema, **kw):
        seen["prompt"] = prompt
        return {"picks": [pick]}
    monkeypatch.setattr(selector, "ask_json", fake)
    monkeypatch.setitem(selector.SETTINGS["analysis"], "min_seconds", 1)

    class C:
        display_name, language = "X", "es"
    out = selector.edit(Path("/nonexistent.mp4"), report, C(), [moment])
    assert out and cuts.issues([tuple(c) for c in out[0]["cuts"]], W) == []
    assert "never inside a phrase" in seen["prompt"]


def test_qa_hears_what_comes_before_and_after(monkeypatch):
    seen = {}
    monkeypatch.setattr(qa, "_frames", lambda short, tmp: [])
    monkeypatch.setattr(qa.llm, "ask_json", lambda system, prompt, schema, **kw: seen.update(p=prompt, kw=kw) or {
        "passed": True, "issues": [], "duplicate_of": "", "title": "t", "caption": "c"})
    before, heard, after = cuts.context([(W[7]["s"], W[12]["e"] + 0.3)], W)
    qa.review(Path("x.mp4"), {"title": "t", "caption": "c"}, heard, [], "es", before=before, after=after,
              cut_issues=["ends in the middle of a sentence"])
    assert "voy a robar ese coche" in seen["p"] and "BEFORE" in seen["p"] and "AFTER" in seen["p"]
    assert "STORY CUT" in seen["p"] and "ends in the middle of a sentence" in seen["p"]
    assert seen["kw"]["effort"] == "medium"


def test_scorecard_is_age_matched_and_runs_on_live_data():
    text = kpi.scorecard()
    assert "Views at 48 h" in text and "youtube" in text


def test_manager_state_is_live_not_stale():
    s = manager._state()
    assert "every 4 h" not in s and "switched on 16 Nov" not in s
    assert "PRODUCTION" in s and "last 24 h" in s
    assert "targets" in manager.SCHEMA["required"]


def test_no_new_slots_in_dead_hours(tmp_path, monkeypatch):
    import sqlite3
    from datetime import datetime, timedelta, timezone
    from clipper import scheduler
    monkeypatch.setitem(scheduler.SETTINGS["schedule"], "skip_hours_utc", [20, 21, 22, 23])
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE clips (id INTEGER PRIMARY KEY, status TEXT, slot_at TEXT)")
    last = datetime.now(timezone.utc).replace(hour=18, minute=30, second=0, microsecond=0) + timedelta(days=2)
    conn.execute("INSERT INTO clips (status, slot_at) VALUES ('approved', ?)", (last.isoformat(),))
    for _ in range(12):
        slot = datetime.fromisoformat(scheduler.assign_slot(conn))
        assert not scheduler.dead_hour(slot)
        conn.execute("INSERT INTO clips (status, slot_at) VALUES ('approved', ?)", (slot.isoformat(),))


def test_instagram_daily_cap_and_tiktok_short(scratch, monkeypatch):
    from clipper import scheduler
    ig = scheduler.SETTINGS["platforms"]["instagram"]
    monkeypatch.setitem(ig, "max_per_day", 3)
    monkeypatch.setitem(ig, "min_gap_minutes", 90)
    with scratch() as c:
        c.execute("DELETE FROM uploads WHERE platform='instagram'")
        ids = [r[0] for r in c.execute("SELECT id FROM clips LIMIT 3")]
        for i, cid in enumerate(ids):
            scheduler._record(c, cid, "instagram", "published", f"m{i}")
        c.execute("UPDATE uploads SET created_at=datetime('now','-3 hours') WHERE platform='instagram'")
    assert scheduler._ig_gap_ok() is False          # 3 in 24 h: capped
    monkeypatch.setitem(ig, "max_per_day", 0)
    assert scheduler._ig_gap_ok() is True           # no cap, gap respected

    monkeypatch.setitem(scheduler.SETTINGS["platforms"]["tiktok"], "long_cut", False)
    clip = {"path": "/x/00001/short.mp4"}
    monkeypatch.setattr(scheduler.Path, "exists", lambda self: True)
    assert scheduler._tiktok_file(clip).name == "short.mp4"
