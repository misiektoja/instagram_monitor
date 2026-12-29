"""Offline tests for the persistent Follow Timeline and Watchlist alert features."""

import json
from pathlib import Path


# Creates a dashboard test client pointed at the local templates directory
def _client(im_module, monkeypatch, tmp_path, targets=None):
    monkeypatch.setattr(im_module, "OUTPUT_DIR", str(tmp_path), raising=False)
    monkeypatch.setattr(im_module, "WEB_DASHBOARD_TEMPLATE_DIR", str(Path(__file__).resolve().parents[1] / "templates"))
    monkeypatch.setattr(im_module, "WEB_DASHBOARD_DATA", {"targets": {t: {} for t in (targets or ["alice"])}, "activities": []})
    monkeypatch.setattr(im_module, "log_activity", lambda *args, **kwargs: None)
    return im_module.create_web_dashboard_app().test_client()


class TestFollowTimeline:
    # Tracks first_seen, added, removed and re_added transitions with timestamps across snapshots
    def test_records_full_lifecycle_including_refollow(self, im_module, tmp_path):
        timeline_path = str(tmp_path / "instagram_alice_follow_timeline.json")

        im_module.record_follow_timeline_snapshot(
            timeline_path, "followers", ["bob", "carol"], reported_count=2, timestamp_iso="2026-12-10T10:00:00+00:00"
        )
        im_module.record_follow_timeline_snapshot(
            timeline_path, "followers", ["carol", "dave"], reported_count=2, timestamp_iso="2026-12-11T10:00:00+00:00"
        )
        im_module.record_follow_timeline_snapshot(
            timeline_path, "followers", ["bob", "carol", "dave"], reported_count=3, timestamp_iso="2026-12-12T10:00:00+00:00"
        )

        data = json.loads(Path(timeline_path).read_text(encoding="utf-8"))
        bob = data["followers"]["bob"]
        assert bob["first_seen"] == "2026-12-10T10:00:00+00:00"
        assert bob["last_seen"] == "2026-12-12T10:00:00+00:00"
        assert bob["status"] == "active"
        assert bob["removed_count"] == 1
        assert bob["refollow_count"] == 1
        assert [ev["type"] for ev in bob["events"]] == ["first_seen", "removed", "re_added"]

        dave = data["followers"]["dave"]
        assert dave["first_seen"] == "2026-12-11T10:00:00+00:00"
        assert [ev["type"] for ev in dave["events"]] == ["added"]

    # Partial REST snapshots mark removals as partial so callers can filter out pagination noise
    def test_hide_partial_filters_unconfirmed_removals(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        timeline_path = im_module._follow_timeline_path("alice")

        im_module.record_follow_timeline_snapshot(
            timeline_path, "followers", ["bob", "carol"], reported_count=500, timestamp_iso="2026-12-10T10:00:00+00:00"
        )
        im_module.record_follow_timeline_snapshot(
            timeline_path, "followers", ["carol"], reported_count=500, timestamp_iso="2026-12-11T10:00:00+00:00"
        )

        all_removed = client.get("/api/follow-timeline/alice?event=removed&hide_partial=false")
        assert all_removed.status_code == 200
        assert all_removed.get_json()["timeline"]["total"] == 1
        assert all_removed.get_json()["timeline"]["items"][0]["partial"] is True

        filtered = client.get("/api/follow-timeline/alice?event=removed&hide_partial=true")
        assert filtered.status_code == 200
        assert filtered.get_json()["timeline"]["total"] == 0

    # Partial REST omissions never falsely promote to unfollows or drop handles from Accumulated; only complete snapshots confirm removal
    def test_partial_omissions_never_cause_false_unfollows_until_complete_snapshot(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        f_path, g_path = im_module.get_follow_list_paths("alice")
        Path(f_path).parent.mkdir(parents=True, exist_ok=True)
        Path(f_path).write_text(json.dumps([500, ["carol"]]), encoding="utf-8")
        Path(g_path).write_text(json.dumps([0, []]), encoding="utf-8")

        tl_path = im_module._follow_timeline_path("alice")
        im_module.record_follow_timeline_snapshot(tl_path, "followers", ["bob", "carol"], reported_count=500, timestamp_iso="2026-12-10T10:00:00+00:00")
        im_module.record_follow_timeline_snapshot(tl_path, "followers", ["carol"], reported_count=500, timestamp_iso="2026-12-11T10:00:00+00:00")
        im_module.record_follow_timeline_snapshot(tl_path, "followers", ["carol"], reported_count=500, timestamp_iso="2026-12-12T10:00:00+00:00")
        im_module.record_follow_timeline_snapshot(tl_path, "followers", ["carol"], reported_count=500, timestamp_iso="2026-12-13T10:00:00+00:00")

        # Even after 3 partial REST omissions, bob stays in Accumulated and is hidden when hide_partial=true
        acc_partial = client.get("/api/follow-analysis/alice?category=fans&scope=accumulated").get_json()["analysis"]
        assert "bob" in acc_partial["items"]
        tl_hidden = client.get("/api/follow-timeline/alice?event=removed&hide_partial=true").get_json()["timeline"]
        assert tl_hidden["total"] == 0

        # Once a complete snapshot omits bob, removal is confirmed and bob is excluded from Accumulated
        im_module.record_follow_timeline_snapshot(tl_path, "followers", ["carol"], reported_count=1, timestamp_iso="2026-12-14T10:00:00+00:00")
        acc_confirmed = client.get("/api/follow-analysis/alice?category=fans&scope=accumulated").get_json()["analysis"]
        assert "bob" not in acc_confirmed["items"]
        tl_confirmed = client.get("/api/follow-timeline/alice?event=removed&hide_partial=true").get_json()["timeline"]
        assert tl_confirmed["total"] == 1
        assert tl_confirmed["items"][0]["handle"] == "bob"
        assert tl_confirmed["items"][0]["likely_removed"] is True

    # Seeds automatically from existing saved baseline JSONs when no timeline file exists yet
    def test_auto_seeds_from_saved_baselines_and_serves_handle_detail(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        f_path, g_path = im_module.get_follow_list_paths("alice")
        Path(f_path).parent.mkdir(parents=True, exist_ok=True)
        Path(f_path).write_text(json.dumps([2, ["bob", "carol"]]), encoding="utf-8")
        Path(g_path).write_text(json.dumps([1, ["carol"]]), encoding="utf-8")

        resp = client.get("/api/follow-timeline/alice?relation=all")
        assert resp.status_code == 200
        tl = resp.get_json()["timeline"]
        assert tl["summary"]["total_tracked"] == 3
        assert tl["total"] == 3

        detail_resp = client.get("/api/follow-timeline/alice/handle/carol")
        assert detail_resp.status_code == 200
        detail = detail_resp.get_json()["detail"]
        assert detail["followers"]["status"] == "active"
        assert detail["followings"]["status"] == "active"

        assert client.get("/api/follow-timeline/unknown").status_code == 404
        assert client.get("/api/follow-timeline/alice?relation=invalid").status_code == 400

    # Additive-only snapshots merge newly discovered handles without marking absent handles removed
    def test_additive_only_snapshot_never_marks_removals(self, im_module, tmp_path):
        tl_path = str(tmp_path / "instagram_alice_follow_timeline.json")
        im_module.record_follow_timeline_snapshot(
            tl_path, "followings", ["bob", "carol"], reported_count=10, timestamp_iso="2026-12-10T10:00:00+00:00"
        )
        im_module.record_follow_timeline_snapshot(
            tl_path,
            "followings",
            ["carol", "dave", "dave"],
            reported_count=10,
            timestamp_iso="2026-12-11T10:00:00+00:00",
            additive_only=True,
        )

        data = json.loads(Path(tl_path).read_text(encoding="utf-8"))
        assert set(data["followings"].keys()) == {"bob", "carol", "dave"}
        # bob was absent from the partial scan and must remain active with missed_streak 0
        assert data["followings"]["bob"]["status"] == "active"
        assert data["followings"]["bob"]["missed_streak"] == 0
        assert data["followings"]["bob"]["removed_count"] == 0
        # dave was harvested as a newly discovered handle with partial=True
        assert data["followings"]["dave"]["status"] == "active"
        assert data["followings"]["dave"]["events"][0]["type"] == "added"
        assert data["followings"]["dave"]["events"][0]["partial"] is True

    # Shrinking or incomplete scans still harvest new handles into the timeline while keeping the saved baseline intact
    def test_harvest_partial_follow_timeline_seeds_from_baseline_and_merges_new_handles(self, im_module, monkeypatch, tmp_path):
        monkeypatch.setattr(im_module, "log_activity", lambda *args, **kwargs: None)
        baseline_file = tmp_path / "instagram_alice_followings.json"
        baseline_file.write_text(json.dumps([100, ["bob", "carol", "bob"]]), encoding="utf-8")

        added = im_module._harvest_partial_follow_timeline(
            str(baseline_file), 100, ["carol", "dave", "erin", "dave"], user="alice", kind="followings"
        )
        assert added == 2

        # Baseline file remains untouched
        assert json.loads(baseline_file.read_text(encoding="utf-8")) == [100, ["bob", "carol", "bob"]]

        # Timeline seeded bob & carol from the baseline and harvested dave & erin without removing bob
        tl_path = tmp_path / "instagram_alice_follow_timeline.json"
        data = json.loads(tl_path.read_text(encoding="utf-8"))
        assert set(data["followings"].keys()) == {"bob", "carol", "dave", "erin"}
        assert data["followings"]["bob"]["status"] == "active"
        assert data["followings"]["dave"]["status"] == "active"

        # Repeating the same scan reports 0 newly discovered handles
        assert im_module._harvest_partial_follow_timeline(
            str(baseline_file), 100, ["carol", "dave"], user="alice", kind="followings"
        ) == 0


class TestWatchlistAndAlerts:
    # CRUD endpoints persist watched profiles and report live presence in saved follow lists
    def test_watchlist_crud_and_live_presence(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        f_path, g_path = im_module.get_follow_list_paths("alice")
        Path(f_path).parent.mkdir(parents=True, exist_ok=True)
        Path(f_path).write_text(json.dumps([1, ["vip.person"]]), encoding="utf-8")
        Path(g_path).write_text(json.dumps([0, []]), encoding="utf-8")

        add_resp = client.post("/api/watchlist", json={"username": "VIP.Person", "note": "Important", "targets": ["alice"]})
        assert add_resp.status_code == 200
        assert add_resp.get_json()["username"] == "vip.person"

        get_resp = client.get("/api/watchlist")
        assert get_resp.status_code == 200
        wl = get_resp.get_json()["watchlist"]
        assert wl["watched_count"] == 1
        entry = wl["watched"][0]
        assert entry["username"] == "vip.person"
        assert entry["note"] == "Important"
        assert entry["matches"][0]["follows_target"] is True
        assert entry["matches"][0]["followed_by_target"] is False

        bad_resp = client.post("/api/watchlist", json={"username": "../bad"})
        assert bad_resp.status_code == 400

        assert client.delete("/api/watchlist/vip.person").status_code == 415
        del_resp = client.delete("/api/watchlist/vip.person", json={})
        assert del_resp.status_code == 200
        assert client.delete("/api/watchlist/vip.person", json={}).status_code == 404

    # Follow changes, post tags and bio mentions trigger watchlist hits and notification channels
    def test_watchlist_triggers_hits_and_notifications_on_follow_and_interactions(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        dispatched = []
        monkeypatch.setattr(im_module, "send_notification_channels", lambda *args, **kwargs: dispatched.append((args, kwargs)) or (True, True))

        im_module.add_watchlist_entry("vip_user", note="VIP")
        im_module.check_watchlist_follow_changes("alice", "followings", added=["vip_user"], removed=[])
        im_module.check_watchlist_post_interactions("alice", ["vip_user"], "Great day!", "https://www.instagram.com/p/abc/", source="post")
        im_module.check_watchlist_text_interactions("alice", "bio_mention", "Working with @vip_user now", "https://www.instagram.com/alice/")

        assert len(dispatched) == 3
        resp = client.get("/api/watchlist")
        hits = resp.get_json()["watchlist"]["hits"]
        assert len(hits) == 3
        events = {h["event"] for h in hits}
        assert events == {"started_following", "post_tag", "bio_mention"}

        clear_resp = client.post("/api/watchlist/hits/clear", json={})
        assert clear_resp.status_code == 200
        assert client.get("/api/watchlist").get_json()["watchlist"]["hits_count"] == 0

    # Watchlist payload exposes dates, target avatar URL and combined both_removed flag for mutual unfollow or block
    def test_watchlist_payload_exposes_dates_target_avatar_and_both_removed(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        monkeypatch.setattr(im_module, "WEB_DASHBOARD_MEDIA_FILES", {})

        # Save a cached target avatar so target_avatar_url resolves to an opaque /media/<token> URL
        avatar_dir = tmp_path / "avatars"
        avatar_dir.mkdir(parents=True, exist_ok=True)
        (avatar_dir / "instagram_alice_avatar.jpg").write_bytes(b"\xff\xd8\xff\xd9")

        f_path, g_path = im_module.get_follow_list_paths("alice")
        Path(f_path).parent.mkdir(parents=True, exist_ok=True)
        Path(f_path).write_text(json.dumps([1, ["carol"]]), encoding="utf-8")
        Path(g_path).write_text(json.dumps([1, ["carol"]]), encoding="utf-8")

        tl_path = im_module._follow_timeline_path("alice")
        # Initial snapshot with bob present on both sides
        im_module.record_follow_timeline_snapshot(
            tl_path, "followers", ["bob", "carol"], reported_count=2, timestamp_iso="2026-12-10T10:00:00+00:00"
        )
        im_module.record_follow_timeline_snapshot(
            tl_path, "followings", ["bob", "carol"], reported_count=2, timestamp_iso="2026-12-10T10:00:00+00:00"
        )
        # Complete snapshot removing bob from both sides (mutual unfollow or block)
        im_module.record_follow_timeline_snapshot(
            tl_path, "followers", ["carol"], reported_count=1, timestamp_iso="2026-12-18T06:21:00+00:00"
        )
        im_module.record_follow_timeline_snapshot(
            tl_path, "followings", ["carol"], reported_count=1, timestamp_iso="2026-12-18T06:25:00+00:00"
        )

        im_module.add_watchlist_entry("bob", note="Check dates")
        wl = client.get("/api/watchlist").get_json()["watchlist"]
        match = wl["watched"][0]["matches"][0]
        assert match["target"] == "alice"
        assert match["target_avatar_url"] and match["target_avatar_url"].startswith("/media/")
        assert match["follower_first_seen"] == "2026-12-10T10:00:00+00:00"
        assert match["follower_last_seen"] == "2026-12-10T10:00:00+00:00"
        assert match["follower_removed_at"] == "2026-12-18T06:21:00+00:00"
        assert match["following_removed_at"] == "2026-12-18T06:25:00+00:00"
        assert match["follower_removed"] is True
        assert match["following_removed"] is True
        assert match["both_removed"] is True

    # Partial REST harvests fire watchlist alerts for newly discovered handles and deduplicated 5x-absent removals
    def test_partial_rest_harvest_fires_watchlist_alerts_and_absent_removals_once(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        monkeypatch.setattr(im_module, "send_notification_channels", lambda *args, **kwargs: (True, True))

        im_module.add_watchlist_entry("new_vip")
        im_module.add_watchlist_entry("vanished_vip")

        _, g_path = im_module.get_follow_list_paths("alice")
        baseline_file = Path(g_path)
        baseline_file.parent.mkdir(parents=True, exist_ok=True)
        baseline_file.write_text(json.dumps([10, ["vanished_vip", "steady1", "steady2", "steady3", "steady4", "steady5"]]), encoding="utf-8")
        # Backdate the baseline file so the 5 simulated subsequent scans are strictly newer than vanished_vip's last_seen
        __import__("os").utime(baseline_file, (1765360800, 1765360800))  # 2025-12-10T10:00:00Z

        # Harvest discovers new_vip on a partial REST scan -> fires started_following alert
        added = im_module._harvest_partial_follow_timeline(
            str(baseline_file), 10, ["steady1", "steady2", "steady3", "steady4", "steady5", "new_vip"], user="alice", kind="followings"
        )
        assert added == 1

        # Simulate 5 subsequent substantial partial scans where vanished_vip is absent
        tl_path = Path(im_module._follow_timeline_path("alice"))
        for day in range(11, 16):
            im_module.record_follow_timeline_snapshot(
                str(tl_path),
                "followings",
                ["steady1", "steady2", "steady3", "steady4", "steady5", "new_vip"],
                reported_count=10,
                timestamp_iso=f"2025-12-{day:02d}T10:00:00+00:00",
                additive_only=True,
            )

        tl_data = im_module._read_follow_timeline_file(str(tl_path))
        # First call records one absent-removal hit; second call deduplicates and emits zero extra hits
        hits_first = im_module.check_watchlist_absent_removals("alice", "followings", tl_data)
        hits_second = im_module.check_watchlist_absent_removals("alice", "followings", tl_data)
        assert len(hits_first) == 1
        assert hits_first[0]["watched"] == "vanished_vip"
        assert hits_first[0]["event"] == "stopped_following"
        assert hits_second == []

        wl = client.get("/api/watchlist").get_json()["watchlist"]
        events = {(h["watched"], h["event"]) for h in wl["hits"]}
        assert ("new_vip", "started_following") in events
        assert ("vanished_vip", "stopped_following") in events
        vanished_entry = next(w for w in wl["watched"] if w["username"] == "vanished_vip")
        assert vanished_entry["matches"][0]["following_removed"] is True
        assert vanished_entry["matches"][0]["following_absent_scans"] >= 5

    # Both-sides 5x absence sets both_removed even on partial REST baselines and masks handles under PRIVACY_SUBSTITUTIONS
    def test_watchlist_both_absent_and_privacy_masking(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["secret_target"])
        monkeypatch.setattr(im_module, "PRIVACY_SUBSTITUTIONS", [("secret_target", "masked_target"), ("secret_vip", "masked_vip")])

        f_path, g_path = im_module.get_follow_list_paths("secret_target")
        Path(f_path).parent.mkdir(parents=True, exist_ok=True)
        # Saved baselines still contain secret_vip (as happens when shrinking partial REST scans are rejected)
        Path(f_path).write_text(json.dumps([10, ["secret_vip", "s1", "s2", "s3", "s4", "s5"]]), encoding="utf-8")
        Path(g_path).write_text(json.dumps([10, ["secret_vip", "s1", "s2", "s3", "s4", "s5"]]), encoding="utf-8")

        tl_path = im_module._follow_timeline_path("secret_target")
        im_module.record_follow_timeline_snapshot(
            tl_path, "followers", ["secret_vip", "s1", "s2", "s3", "s4", "s5"], reported_count=10, timestamp_iso="2025-12-10T10:00:00+00:00"
        )
        im_module.record_follow_timeline_snapshot(
            tl_path, "followings", ["secret_vip", "s1", "s2", "s3", "s4", "s5"], reported_count=10, timestamp_iso="2025-12-10T10:00:00+00:00"
        )
        for day in range(11, 16):
            im_module.record_follow_timeline_snapshot(
                tl_path, "followers", ["s1", "s2", "s3", "s4", "s5"], reported_count=10, timestamp_iso=f"2025-12-{day:02d}T10:00:00+00:00", additive_only=True
            )
            im_module.record_follow_timeline_snapshot(
                tl_path, "followings", ["s1", "s2", "s3", "s4", "s5"], reported_count=10, timestamp_iso=f"2025-12-{day:02d}T10:00:00+00:00", additive_only=True
            )

        im_module.add_watchlist_entry("secret_vip", note="About secret_target")
        wl = client.get("/api/watchlist").get_json()["watchlist"]
        entry = wl["watched"][0]
        assert entry["display_name"] == "masked_vip"
        assert entry["note"] == "About masked_target"
        match = entry["matches"][0]
        assert match["target"] == "masked_target"
        assert match["raw_target"] == "masked_target"
        assert match["follower_removed"] is True
        assert match["following_removed"] is True
        assert match["both_removed"] is True
        assert match["follower_absent_scans"] == 5
        assert match["following_absent_scans"] == 5

    # Dashboard template includes the visual Watchlist avatar chips, dates and combined blocked/unfollowed indicator
    def test_watchlist_dashboard_template_contains_visual_relationship_helpers(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        html = client.get("/").get_data(as_text=True)
        assert "renderWatchlistMatchGroup" in html
        assert "formatShortWatchDate" in html
        assert "Both removed (or blocked)" in html
        assert "Current Relationship &amp; Dates" in html


class TestFollowerAvatarCache:
    # Saves the first seen avatar once, skips existing files and rejects unsafe URLs or handles
    def test_enqueues_once_and_serves_opaque_media_url(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        monkeypatch.setattr(im_module, "WEB_DASHBOARD_MEDIA_FILES", {})
        monkeypatch.setattr(im_module, "AVATAR_CACHE_DOWNLOAD_DELAY", 0)
        monkeypatch.setattr(im_module, "AVATAR_CACHE_QUEUE", [])
        monkeypatch.setattr(im_module, "AVATAR_CACHE_PENDING", set())
        monkeypatch.setattr(im_module, "AVATAR_CACHE_WORKER_RUNNING", False)

        downloads = []

        # Stubs media download to write valid bytes locally without network access
        def fake_save(url, dest):
            downloads.append((url, dest))
            Path(dest).write_bytes(b"\xff\xd8\xff\xd9")
            return True

        monkeypatch.setattr(im_module, "save_pic_video", fake_save)

        assert im_module.enqueue_follower_avatar_cache({"username": "bob", "profile_pic_url": "javascript:alert(1)"}) is False
        assert im_module.enqueue_follower_avatar_cache({"username": "../bad", "profile_pic_url": "https://cdn.example/a.jpg"}) is False
        assert im_module.enqueue_follower_avatar_cache({"username": "bob", "profile_pic_url": "https://cdn.example/bob.jpg"}) is True

        # Wait briefly for the local daemon worker to write the stubbed file
        deadline = __import__("time").time() + 3.0
        avatar_file = tmp_path / "avatars" / "instagram_bob_avatar.jpg"
        while not avatar_file.is_file() and __import__("time").time() < deadline:
            __import__("time").sleep(0.02)

        assert avatar_file.is_file()
        assert len(downloads) == 1

        # Second enqueue for the same handle is skipped because the first avatar is already cached
        assert im_module.enqueue_follower_avatar_cache({"username": "bob", "profile_pic_url": "https://cdn.example/bob_new.jpg"}) is False

        avatar_url = im_module.get_cached_avatar_url("bob")
        assert avatar_url is not None and avatar_url.startswith("/media/")
        media_resp = client.get(avatar_url)
        assert media_resp.status_code == 200
        assert media_resp.data == b"\xff\xd8\xff\xd9"

        # Settings endpoint toggles CACHE_FOLLOWER_AVATARS cleanly
        assert client.post("/api/settings", json={"cache_follower_avatars": True}).status_code == 200
        assert im_module.CACHE_FOLLOWER_AVATARS is True
        assert client.get("/api/settings").get_json()["cache_follower_avatars"] is True


class TestDashboardHydrationAndFollowChanges:
    # Persisted dashboard state and baseline files immediately hydrate counts, deltas and activities after restart
    def test_dashboard_state_saves_and_hydrates_on_restart(self, im_module, monkeypatch, tmp_path):
        monkeypatch.setattr(im_module, "OUTPUT_DIR", str(tmp_path), raising=False)
        monkeypatch.setattr(im_module, "WEB_DASHBOARD_ENABLED", True)
        monkeypatch.setattr(
            im_module,
            "WEB_DASHBOARD_DATA",
            {"targets": {"alice": {"followers": 100, "following": 50, "posts": 10}}, "activities": [], "check_count": 1, "last_check": "12:00"},
        )

        # Updating counts computes deltas and persists the snapshot to disk
        im_module.update_web_dashboard_data(
            targets={"alice": {"followers": 102, "following": 48, "posts": 11}},
            check_count=2,
            last_check="13:00",
        )
        assert im_module.WEB_DASHBOARD_DATA["targets"]["alice"]["followers_delta"] == 2
        assert im_module.WEB_DASHBOARD_DATA["targets"]["alice"]["following_delta"] == -2
        assert im_module.WEB_DASHBOARD_DATA["targets"]["alice"]["posts_delta"] == 1

        # Prepare a second target with only saved baseline JSONs (no cached dashboard state yet)
        f_path, g_path = im_module.get_follow_list_paths("bob", is_multi=False)
        Path(f_path).parent.mkdir(parents=True, exist_ok=True)
        Path(f_path).write_text(json.dumps([321, ["u1", "u2"]]), encoding="utf-8")
        Path(g_path).write_text(json.dumps([123, ["u3"]]), encoding="utf-8")

        # Simulate a fresh restart with empty pending targets
        monkeypatch.setattr(
            im_module,
            "WEB_DASHBOARD_DATA",
            {"targets": {"alice": {"status": "Pending"}, "bob": {"status": "Pending"}}, "activities": [], "check_count": 0, "last_check": None},
        )
        im_module.hydrate_web_dashboard_from_disk(is_multi=False)

        alice = im_module.WEB_DASHBOARD_DATA["targets"]["alice"]
        bob = im_module.WEB_DASHBOARD_DATA["targets"]["bob"]
        assert alice["followers"] == 102
        assert alice["followers_delta"] == 2
        assert alice["following"] == 48
        assert alice["posts"] == 11
        assert im_module.WEB_DASHBOARD_DATA["check_count"] == 2
        assert im_module.WEB_DASHBOARD_DATA["last_check"] == "13:00"
        assert bob["followers"] == 321
        assert bob["following"] == 123

    # Follow changes endpoint and /api/status return added/removed handles with reciprocal other-side analysis
    def test_follow_changes_endpoint_includes_reciprocal_other_side_status(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        monkeypatch.setattr(im_module, "_DASHBOARD_FOLLOW_CHANGES_CACHE", {})
        tl_path = im_module._follow_timeline_path("alice")

        # Initial complete snapshot
        im_module.record_follow_timeline_snapshot(
            tl_path, "followers", ["bob", "carol"], reported_count=2, timestamp_iso="2026-12-10T10:00:00+00:00"
        )
        im_module.record_follow_timeline_snapshot(
            tl_path, "followings", ["bob", "dave"], reported_count=2, timestamp_iso="2026-12-10T10:00:00+00:00"
        )
        # Second snapshot: bob unfollowed alice AND alice also unfollowed bob; dave started following alice (now mutual); erin followed alice (never followed back)
        im_module.record_follow_timeline_snapshot(
            tl_path, "followers", ["carol", "dave", "erin"], reported_count=3, timestamp_iso="2026-12-11T10:00:00+00:00"
        )
        im_module.record_follow_timeline_snapshot(
            tl_path, "followings", ["dave"], reported_count=1, timestamp_iso="2026-12-11T10:05:00+00:00"
        )

        resp = client.get("/api/follow-changes/alice?relation=followers")
        assert resp.status_code == 200
        rel = resp.get_json()["changes"]["relations"]["followers"]
        assert rel["added"] == 2
        assert rel["removed"] == 1

        added_by_handle = {it["handle"]: it for it in rel["added_items"]}
        assert added_by_handle["dave"]["other_side"]["status"] == "mutual"
        assert added_by_handle["erin"]["other_side"]["status"] == "never"

        removed_by_handle = {it["handle"]: it for it in rel["removed_items"]}
        assert removed_by_handle["bob"]["other_side"]["status"] == "unfollowed"
        assert removed_by_handle["bob"]["other_side"]["ts"] == "2026-12-11T10:05:00+00:00"

        # /api/status attaches the compact summary for inline [+N] [-M] pills and hover preview
        status_resp = client.get("/api/status")
        assert status_resp.status_code == 200
        fc = status_resp.get_json()["targets"]["alice"]["follow_changes"]["followers"]
        assert fc["added"] == 2
        assert fc["removed"] == 1
        assert len(fc["preview_added"]) == 2
        assert len(fc["preview_removed"]) == 1

        assert client.get("/api/follow-changes/unknown").status_code == 404
        assert client.get("/api/follow-changes/alice?relation=invalid").status_code == 400

    # Paginated follow fetches publish live percentage/count progress and clear download_progress when done
    def test_fetch_usernames_paginated_emits_live_dashboard_progress(self, im_module, monkeypatch):
        updates = []
        monkeypatch.setattr(im_module, "WEB_DASHBOARD_ENABLED", True)
        monkeypatch.setattr(im_module, "DASHBOARD_ENABLED", False)
        monkeypatch.setattr(im_module, "circuit_breaker_state", lambda: None)
        monkeypatch.setattr(im_module, "_account_breaker_memory_state", lambda: None)
        monkeypatch.setattr(im_module, "verify_exposure_ledger_writable", lambda: None)
        monkeypatch.setattr(im_module, "identity_budget_exhausted", lambda: False)
        monkeypatch.setattr(im_module, "identity_budget_remaining", lambda: None)
        monkeypatch.setattr(im_module, "record_identities_returned", lambda n: None)
        monkeypatch.setattr(im_module, "log_activity", lambda *args, **kwargs: None)
        monkeypatch.setattr(im_module, "update_ui_data", lambda **kwargs: updates.append(kwargs))

        class _Item:
            def __init__(self, username):
                self.username = username

        im_module._thread_local.FETCH_TYPE = "followee"
        try:
            res = im_module.fetch_usernames_paginated(
                bot=None,
                get_generator_fn=lambda: (_Item(f"user{i}") for i in range(10)),
                max_per_batch=5,
                total_limit=0,
                fetch_delay=0,
                advanced_fetch=True,
                estimated_limit=20,
                user="alice",
                identities_counted_at_source=True,
            )
        finally:
            im_module._thread_local.FETCH_TYPE = None

        assert len(res) == 10
        statuses = [u["targets"]["alice"]["status"] for u in updates if "status" in u.get("targets", {}).get("alice", {})]
        assert any("25% Downloading Following (5 / 20)" in s for s in statuses)
        assert any("50% Downloading Following (10 / 20)" in s for s in statuses)
        assert updates[-1]["targets"]["alice"]["download_progress"] is None

    # Complete snapshots set an automatic cutoff and POST /cutoff locks a manual cutoff that hides pre-cutoff warm-up noise
    def test_baseline_cutoff_filters_pre_cutoff_noise_and_tracks_new_diffs(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        monkeypatch.setattr(im_module, "_DASHBOARD_FOLLOW_CHANGES_CACHE", {})
        tl_path = im_module._follow_timeline_path("alice")

        # Partial REST warm-up scans before any cutoff must NOT flood /api/status pills
        im_module.record_follow_timeline_snapshot(
            tl_path, "followers", ["u1", "u2"], reported_count=500, timestamp_iso="2026-12-10T10:00:00+00:00"
        )
        im_module.record_follow_timeline_snapshot(
            tl_path, "followers", ["u2", "u3", "u4"], reported_count=500, timestamp_iso="2026-12-11T10:00:00+00:00"
        )
        status_before = client.get("/api/status").get_json()["targets"]["alice"]["follow_changes"]["followers"]
        assert status_before["has_cutoff"] is False
        assert status_before["added"] == 0
        assert status_before["removed"] == 0
        # Latest-scan brand-new discoveries are still exposed for pre-cutoff hover & modal inspection
        assert [x["handle"] for x in status_before["preview_latest_added"]] == ["u4", "u3"]
        assert status_before["last_list_update_ts"] == "2026-12-11T10:00:00+00:00"
        pre_modal = client.get("/api/follow-changes/alice?relation=followers").get_json()["changes"]["relations"]["followers"]
        assert [x["handle"] for x in pre_modal["latest_batch_added"]] == ["u4", "u3"]

        # Manual cutoff locks the current base so counters start clean at 0/0
        resp_cutoff = client.post("/api/follow-changes/alice/cutoff", json={"relation": "followers"})
        assert resp_cutoff.status_code == 200
        assert resp_cutoff.get_json()["cutoffs"]["followers"]["source"] == "manual"

        # A new handle appearing AFTER the manual cutoff is counted cleanly as +1
        im_module.record_follow_timeline_snapshot(
            tl_path, "followers", ["u2", "u3", "u4", "u5"], reported_count=500, timestamp_iso="2099-01-01T00:00:00+00:00"
        )
        status_after = client.get("/api/status").get_json()["targets"]["alice"]["follow_changes"]["followers"]
        assert status_after["has_cutoff"] is True
        assert status_after["added"] == 1
        assert status_after["preview_added"][0]["handle"] == "u5"

        # A complete snapshot automatically locks a complete cutoff on a fresh relation (followings)
        im_module.record_follow_timeline_snapshot(
            tl_path, "followings", ["a", "b"], reported_count=500, timestamp_iso="2026-12-10T10:00:00+00:00"
        )
        im_module.record_follow_timeline_snapshot(
            tl_path, "followings", ["a", "b", "c"], reported_count=3, timestamp_iso="2026-12-12T10:00:00+00:00"
        )
        # Complete snapshot became the base (0/0), then a subsequent follow adds +1
        rel_at_complete = client.get("/api/follow-changes/alice?relation=followings").get_json()["changes"]["relations"]["followings"]
        assert rel_at_complete["has_cutoff"] is True
        assert rel_at_complete["cutoff"]["source"] == "complete"
        assert rel_at_complete["added"] == 0

        im_module.record_follow_timeline_snapshot(
            tl_path, "followings", ["a", "b", "c", "d"], reported_count=4, timestamp_iso="2026-12-13T10:00:00+00:00"
        )
        rel_post_complete = client.get("/api/follow-changes/alice?relation=followings").get_json()["changes"]["relations"]["followings"]
        assert rel_post_complete["added"] == 1
        assert rel_post_complete["added_items"][0]["handle"] == "d"

        # Removing a manual cutoff clears it cleanly
        clear_resp = client.post("/api/follow-changes/alice/cutoff", json={"relation": "followers", "clear": True})
        assert clear_resp.status_code == 200
        assert "followers" not in clear_resp.get_json()["cutoffs"]

    # Accounts absent from 5+ consecutive substantial partial REST scans surface in likely_unfollowed_items with last_seen
    def test_likely_unfollowed_detected_after_five_substantial_partial_scans(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        monkeypatch.setattr(im_module, "_DASHBOARD_FOLLOW_CHANGES_CACHE", {})
        tl_path = im_module._follow_timeline_path("alice")
        base_handles = [f"u{i}" for i in range(1, 13)]
        im_module.record_follow_timeline_snapshot(
            tl_path, "followings", base_handles, reported_count=15, timestamp_iso="2026-12-10T10:00:00+00:00", additive_only=True
        )
        # 5 subsequent substantial scans (>=50% of 15) all omit u1
        remaining = [f"u{i}" for i in range(2, 13)]
        for day in range(11, 16):
            im_module.record_follow_timeline_snapshot(
                tl_path, "followings", remaining, reported_count=15, timestamp_iso=f"2026-12-{day}T10:00:00+00:00", additive_only=True
            )
        rel = client.get("/api/follow-changes/alice?relation=followings").get_json()["changes"]["relations"]["followings"]
        likely = rel["likely_unfollowed_items"]
        assert len(likely) == 1
        assert likely[0]["handle"] == "u1"
        assert likely[0]["absent_scans"] == 5
        assert likely[0]["last_seen"] == "2026-12-10T10:00:00+00:00"
        status_fc = client.get("/api/status").get_json()["targets"]["alice"]["follow_changes"]["followings"]
        assert [x["handle"] for x in status_fc["preview_likely_removed"]] == ["u1"]

    # Offline viewer mode exposes saved data while refusing any endpoint that would contact Instagram
    def test_offline_viewer_mode_blocks_instagram_network_routes(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        monkeypatch.setattr(im_module, "WEB_DASHBOARD_OFFLINE_ONLY", True)
        status = client.get("/api/status").get_json()
        assert status["offline_only"] is True
        assert client.post("/api/monitoring/start", json={}).status_code == 403
        assert client.post("/api/trigger-check", json={}).status_code == 403
        assert client.post("/api/session/test", json={}).status_code == 403
        assert client.post("/api/session/refresh", json={}).status_code == 403
        assert im_module.start_monitoring_for_target("alice") is False

    # Historical trends endpoint parses followers/followings/posts evolution offline from saved log files
    def test_target_trends_endpoint_parses_local_log_history(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        log_file = tmp_path / "instagram_monitor_alice.log"
        log_file.write_text(
            "Timestamp: Sun 13 Dec 2026, 10:00:00\n"
            "Followers: 100\n"
            "Followings: 200\n"
            "Posts: 10\n"
            "Timestamp: Mon 14 Dec 2026, 12:00:00\n"
            "* Followers number changed for user alice from 100 to 105 (+5)\n"
            "* Followings number changed by user alice from 200 to 198 (-2)\n"
            "Timestamp: Tue 15 Dec 2026, 15:30:00\n"
            "* Posts number changed for user alice from 10 to 11 (+1)\n",
            encoding="utf-8",
        )
        resp = client.get("/api/trends/alice")
        assert resp.status_code == 200
        tr = resp.get_json()["trends"]
        assert len(tr["points"]) == 3
        assert tr["summary"]["followers_net"] == 5
        assert tr["summary"]["followings_net"] == -2
        assert tr["summary"]["posts_net"] == 1
        assert client.get("/api/trends/unknown").status_code == 404

    # Saving and shrinking-baseline checks deduplicate repeated usernames from REST pagination
    def test_baseline_save_and_shrink_check_deduplicate_handles(self, im_module, monkeypatch, tmp_path):
        monkeypatch.setattr(im_module, "log_activity", lambda *args, **kwargs: None)
        out = tmp_path / "instagram_alice_followings.json"
        im_module.save_username_baseline(str(out), 3, ["a", "b", "a", "c", "b"])
        saved = json.loads(out.read_text(encoding="utf-8"))
        assert saved == [3, ["a", "b", "c"]]

        # A previous file with duplicates (5 raw, 3 unique) must not reject a clean 3-unique result
        res = im_module.PaginatedUsernameResult(["a", "b", "c"])
        res.complete = True
        im_module.reject_shrinking_username_baseline(res, 4, ["a", "b", "a", "c", "b"], "followings", user="alice")
        assert res.complete is True

    # Selective recheck records a one-shot scope for any running target and rejects invalid scopes
    def test_selective_recheck_scope_validation_and_dispatch(self, im_module, monkeypatch, tmp_path):
        import threading
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        evt = threading.Event()
        monkeypatch.setattr(im_module, "WEB_DASHBOARD_RECHECK_EVENTS", {"alice": evt})
        monkeypatch.setattr(im_module, "WEB_DASHBOARD_RECHECK_SCOPES", {})
        monkeypatch.setattr(im_module, "WEB_DASHBOARD_OFFLINE_ONLY", False)

        bad = client.post("/api/trigger-check", json={"target": "alice", "scope": "invalid"})
        assert bad.status_code == 400

        ok = client.post("/api/trigger-check", json={"target": "alice", "scope": "followings_only"})
        assert ok.status_code == 200
        payload = ok.get_json()
        assert payload["success"] is True
        assert payload["scope"] == "followings_only"
        assert "Following only" in payload["message"]
        assert evt.is_set() is True
        assert im_module.WEB_DASHBOARD_RECHECK_SCOPES["alice"] == "followings_only"

        # Resetting back to 'all' clears any pending selective override
        evt.clear()
        ok_all = client.post("/api/trigger-check", json={"target": "alice", "scope": "all"})
        assert ok_all.status_code == 200
        assert "alice" not in im_module.WEB_DASHBOARD_RECHECK_SCOPES
        assert evt.is_set() is True

        # Triggering Selective Check on a stopped/standby target starts it on-demand with that scope
        started = []
        monkeypatch.setattr(im_module, "WEB_DASHBOARD_RECHECK_EVENTS", {})
        monkeypatch.setattr(im_module, "start_monitoring_for_target", lambda u: (started.append(u) or True))
        ok_standby = client.post("/api/trigger-check", json={"target": "alice", "scope": "followings_only"})
        assert ok_standby.status_code == 200
        assert ok_standby.get_json()["success"] is True
        assert started == ["alice"]
        assert im_module.WEB_DASHBOARD_RECHECK_SCOPES["alice"] == "followings_only"
        assert im_module.WEB_DASHBOARD_AUTO_START is False

    # Reappearing after an unconfirmed partial REST omission must NOT increment refollow_count or record re_added
    def test_partial_omission_reappearance_does_not_count_as_refollow(self, im_module, tmp_path):
        tl_path = str(tmp_path / "instagram_alice_follow_timeline.json")
        im_module.record_follow_timeline_snapshot(
            tl_path, "followers", ["bob", "carol"], reported_count=2, timestamp_iso="2026-12-10T10:00:00+00:00"
        )
        # Truncated partial scan omits bob (reported_count=500 -> partial=True)
        im_module.record_follow_timeline_snapshot(
            tl_path, "followers", ["carol"], reported_count=500, timestamp_iso="2026-12-11T10:00:00+00:00"
        )
        # Complete scan includes bob again — must restore active without a false re-follow
        im_module.record_follow_timeline_snapshot(
            tl_path, "followers", ["bob", "carol"], reported_count=2, timestamp_iso="2026-12-12T10:00:00+00:00"
        )
        bob = json.loads(Path(tl_path).read_text(encoding="utf-8"))["followers"]["bob"]
        assert bob["status"] == "active"
        assert bob["refollow_count"] == 0
        assert bob["removed_count"] == 0
        assert [ev["type"] for ev in bob["events"]] == ["first_seen"]

    # Trends endpoint resolves OUTPUT_DIR/logs/ and OUTPUT_DIR/<user>/logs/ and parses 12-hour AM/PM timestamps
    def test_target_trends_resolves_output_dir_logs_and_12h_timestamps(self, im_module, monkeypatch, tmp_path):
        # Single-target layout: OUTPUT_DIR/logs/instagram_monitor.log
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        single_log = tmp_path / "logs" / "instagram_monitor.log"
        single_log.parent.mkdir(parents=True, exist_ok=True)
        single_log.write_text(
            "Timestamp: Sun 13 Dec 2026, 09:30:00 AM\n"
            "Followers: 50\n"
            "Followings: 80\n"
            "Timestamp: Sun 13 Dec 2026, 08:15:00 PM\n"
            "* Followers number changed for user alice from 50 to 54 (+4)\n",
            encoding="utf-8",
        )
        resp = client.get("/api/trends/alice")
        assert resp.status_code == 200
        tr = resp.get_json()["trends"]
        assert len(tr["points"]) == 2
        assert tr["summary"]["followers_net"] == 4

        # Multi-target layout: OUTPUT_DIR/<user>/logs/instagram_monitor.log
        client_multi = _client(im_module, monkeypatch, tmp_path, targets=["alice", "bob"])
        bob_log = tmp_path / "bob" / "logs" / "instagram_monitor.log"
        bob_log.parent.mkdir(parents=True, exist_ok=True)
        bob_log.write_text(
            "Timestamp: Mon 14 Dec 2026, 11:00:00 AM\n"
            "Followers: 300\n"
            "Followings: 120\n"
            "Timestamp: Tue 15 Dec 2026, 01:05:00 PM\n"
            "* Followings number changed by user bob from 120 to 117 (-3)\n",
            encoding="utf-8",
        )
        resp_bob = client_multi.get("/api/trends/bob")
        assert resp_bob.status_code == 200
        tr_bob = resp_bob.get_json()["trends"]
        assert len(tr_bob["points"]) == 2
        assert tr_bob["summary"]["followings_net"] == -3

    # Multi-target Saved History sorts merged events globally by timestamp before applying pagination
    def test_persisted_history_sorts_multi_target_events_globally_before_pagination(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice", "bob"])
        alice_log = tmp_path / "alice" / "logs" / "instagram_monitor.log"
        bob_log = tmp_path / "bob" / "logs" / "instagram_monitor.log"
        alice_log.parent.mkdir(parents=True, exist_ok=True)
        bob_log.parent.mkdir(parents=True, exist_ok=True)

        alice_log.write_text(
            "* Followers number changed for user alice from 10 to 11 (+1)\n"
            "Timestamp: Sun 13 Dec 2026, 10:00:00\n"
            "---\n"
            "* Followers number changed for user alice from 11 to 12 (+1)\n"
            "Timestamp: Tue 15 Dec 2026, 10:00:00\n",
            encoding="utf-8",
        )
        bob_log.write_text(
            "* Followers number changed for user bob from 20 to 21 (+1)\n"
            "Timestamp: Mon 14 Dec 2026, 10:00:00\n"
            "---\n"
            "* Followers number changed for user bob from 21 to 22 (+1)\n"
            "Timestamp: Wed 16 Dec 2026, 10:00:00\n",
            encoding="utf-8",
        )

        page1 = client.get("/api/history?limit=2&offset=0").get_json()["history"]
        assert page1["total"] == 4
        assert [it["target"] for it in page1["items"]] == ["bob", "alice"]
        assert [it["timestamp"] for it in page1["items"]] == [
            "Wed 16 Dec 2026, 10:00:00",
            "Tue 15 Dec 2026, 10:00:00",
        ]
        page2 = client.get("/api/history?limit=2&offset=2").get_json()["history"]
        assert [it["target"] for it in page2["items"]] == ["bob", "alice"]
        assert [it["timestamp"] for it in page2["items"]] == [
            "Mon 14 Dec 2026, 10:00:00",
            "Sun 13 Dec 2026, 10:00:00",
        ]

    # Unified timeline endpoint merges events across all targets, tags the source target, and reports cross-target overlap
    def test_unified_follow_timeline_includes_source_target_and_cross_target_overlap(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice", "bob"])
        alice_tl = im_module._follow_timeline_path("alice", is_multi=True)
        bob_tl = im_module._follow_timeline_path("bob", is_multi=True)

        im_module.record_follow_timeline_snapshot(
            alice_tl, "followings", ["shared_vip", "only_alice"], reported_count=2, timestamp_iso="2026-12-10T10:00:00+00:00"
        )
        im_module.record_follow_timeline_snapshot(
            bob_tl, "followings", ["shared_vip", "only_bob"], reported_count=2, timestamp_iso="2026-12-11T10:00:00+00:00"
        )

        resp = client.get("/api/follow-timeline-all?relation=followings")
        assert resp.status_code == 200
        tl = resp.get_json()["timeline"]
        assert tl["user"] == "all"
        assert tl["total"] == 4

        by_pair = {(it["target"], it["handle"]): it for it in tl["items"]}
        assert by_pair[("alice", "shared_vip")]["also_in_targets"] == [{"target": "bob", "relations": ["followings"]}]
        assert by_pair[("bob", "shared_vip")]["also_in_targets"] == [{"target": "alice", "relations": ["followings"]}]
        assert "also_in_targets" not in by_pair[("alice", "only_alice")]

    # Saved History parses per-iteration Added/Removed log blocks, partial scan notes, and timeline-harvested handles
    def test_persisted_history_attaches_per_iteration_added_removed_and_harvested_details(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        log_dir = tmp_path / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "instagram_monitor.log"
        log_file.write_text(
            "* Followings number changed by user alice from 10 to 11 (+1)\n"
            "\n"
            "Added followings:\n"
            "\n"
            "- new_friend [ https://www.instagram.com/new_friend/ ]\n"
            "- another_friend [ https://www.instagram.com/another_friend/ ]\n"
            "\n"
            "Removed followings:\n"
            "\n"
            "- old_friend [ https://www.instagram.com/old_friend/ ]\n"
            "\n"
            "Timestamp: Tue 15 Dec 2026, 17:13:45 (elapsed: 10 minutes)\n"
            "────────────────────────────────────────\n"
            "* Followings number changed by user alice from 11 to 10 (-1)\n"
            "* The followings list came back with 9 of about 10 while 11 were already saved, so the saved list is kept\n"
            "* Incomplete followings list returned, baseline not saved\n"
            "* Timeline harvested 1 newly discovered followings handle(s) from incomplete scan (12 tracked)\n"
            "\n"
            "Timestamp: Wed 16 Dec 2026, 12:12:36 (elapsed: 20 minutes)\n",
            encoding="utf-8",
        )

        # Record a harvested handle in the timeline at the exact timestamp of the second iteration
        tl_path = im_module._follow_timeline_path("alice", is_multi=False)
        ts_epoch = im_module._parse_log_timestamp_epoch("Wed 16 Dec 2026, 12:12:36")
        ts_iso = __import__("datetime").datetime.fromtimestamp(ts_epoch, __import__("datetime").timezone.utc).isoformat(timespec="seconds")
        im_module.record_follow_timeline_snapshot(tl_path, "followings", ["seed_user"], reported_count=100, timestamp_iso="2026-12-10T00:00:00+00:00")
        im_module.record_follow_timeline_snapshot(tl_path, "followings", ["seed_user", "found_in_partial"], reported_count=100, timestamp_iso=ts_iso, additive_only=True)

        resp = client.get("/api/history?target=alice&type=followings")
        assert resp.status_code == 200
        items = resp.get_json()["history"]["items"]
        assert len(items) == 2

        # Newest item (partial scan) includes harvested handle + partial scan note
        partial_item = items[0]
        assert partial_item["details"]["partial"] is True
        assert partial_item["details"]["harvested"] == ["found_in_partial"]
        assert any("came back with 9" in n for n in partial_item["details"]["notes"])

        # Older item (saved diff) includes exact Added and Removed handles parsed from the log block
        saved_item = items[1]
        assert saved_item["details"]["added"] == ["new_friend", "another_friend"]
        assert saved_item["details"]["removed"] == ["old_friend"]

        # Searching by handle name inside Saved History finds the exact iteration
        search_resp = client.get("/api/history?target=alice&q=old_friend")
        assert search_resp.status_code == 200
        assert search_resp.get_json()["history"]["total"] == 1

    # Partial REST comparisons suppress returning/already-tracked and omitted handles, logging only genuinely new accounts
    def test_partial_rest_comparison_suppresses_false_positives_and_logs_summary(self, im_module, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(im_module, "OUTPUT_DIR", str(tmp_path), raising=False)
        activities = []
        monkeypatch.setattr(im_module, "log_activity", lambda msg, **kw: activities.append(msg))
        monkeypatch.setattr(im_module, "send_notification_channels", lambda *a, **kw: (True, True))

        # Seed timeline so old_returning has been seen multiple times previously
        tl_path = im_module._follow_timeline_path("alice", is_multi=False)
        im_module.record_follow_timeline_snapshot(tl_path, "followings", ["steady", "old_returning", "omitted_old"], reported_count=100, timestamp_iso="2025-12-10T10:00:00+00:00")
        im_module.record_follow_timeline_snapshot(tl_path, "followings", ["steady", "old_returning", "omitted_old"], reported_count=100, timestamp_iso="2025-12-11T10:00:00+00:00")

        # Add all three to watchlist: only genuinely brand_new should trigger an alert
        im_module.add_watchlist_entry("old_returning")
        im_module.add_watchlist_entry("omitted_old")
        im_module.add_watchlist_entry("brand_new")

        # Simulate save_username_baseline + compare on a partial REST slice (3 of 100)
        partial_new = im_module.PaginatedUsernameResult(["steady", "old_returning", "brand_new"])
        partial_new.complete = True
        partial_new.reported_count = 100
        im_module.record_follow_timeline_snapshot(tl_path, "followings", list(partial_new), reported_count=100, timestamp_iso="2025-12-12T10:00:00+00:00")

        added_list, removed_list, *_ = im_module.compare_and_log_follower_changes(
            "alice", "followings", ["steady", "omitted_old"], partial_new, ""
        )
        out = capsys.readouterr().out

        assert "brand_new" in added_list
        assert "old_returning" not in added_list
        assert removed_list == ""
        assert "Followings comparison (partial REST: 3 of 100): +1 newly discovered" in out
        assert any("Followings comparison (partial REST: 3 of 100)" in a for a in activities)

        # Watchlist only alerted on brand_new (not returning or omitted partial noise)
        wl = im_module.get_watchlist_dashboard_payload(["alice"])
        assert [(h["watched"], h["event"]) for h in wl["hits"]] == [("brand_new", "started_following")]

    # Complete comparisons always record a comparison summary even when 0 changes occurred
    def test_complete_comparison_always_logs_summary_even_with_zero_changes(self, im_module, monkeypatch, capsys):
        activities = []
        monkeypatch.setattr(im_module, "log_activity", lambda msg, **kw: activities.append(msg))
        complete_list = im_module.PaginatedUsernameResult(["bob", "carol"])
        complete_list.complete = True
        complete_list.reported_count = 2

        added_list, removed_list, *_ = im_module.compare_and_log_follower_changes(
            "alice", "followers", ["bob", "carol"], complete_list, ""
        )
        out = capsys.readouterr().out
        assert added_list == "" and removed_list == ""
        assert "Followers comparison (complete: 2 of 2): +0 added, -0 removed" in out
        assert any("Followers comparison (complete: 2 of 2): +0 added, -0 removed" in a for a in activities)

    # Saved History captures unchanged-count comparisons and flags historical partial actual-count saves
    def test_persisted_history_records_zero_delta_comparisons_and_partial_actual_saves(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        log_dir = tmp_path / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "instagram_monitor.log"
        log_file.write_text(
            "* Followings number changed by user alice from 2983 to 2984 (+1)\n"
            "* Followings (2984) actual (2314) saved to file 'instagram_alice_followings.json'\n"
            "\n"
            "Added followings:\n"
            "\n"
            "- some_user [ https://www.instagram.com/some_user/ ]\n"
            "\n"
            "Timestamp: Sun 27 Dec 2026, 06:25:38 (elapsed: 10 minutes)\n"
            "────────────────────────────────────────\n"
            "* Followings comparison (partial REST: 2314 of 2984): +0 newly discovered (10 already-tracked returning, 5 partial omissions suppressed)\n"
            "\n"
            "Timestamp: Sun 27 Dec 2026, 07:00:00 (elapsed: 45 minutes)\n"
            "────────────────────────────────────────\n"
            "* Followers comparison (incomplete scan: 1800 of 2539): 0 newly discovered (2500 tracked)\n",
            encoding="utf-8",
        )

        resp = client.get("/api/history?target=alice")
        assert resp.status_code == 200
        items = resp.get_json()["history"]["items"]
        assert len(items) == 3
        msgs = [it["message"] for it in items]
        assert any("Followings comparison (partial REST: 2314 of 2984)" in m for m in msgs)
        assert any("Followers comparison (incomplete scan: 1800 of 2539)" in m for m in msgs)
        old_partial_save = next(it for it in items if "from 2983 to 2984" in it["message"])
        assert old_partial_save["details"]["partial"] is True

    # Partial removals pin Watchlist dates to immutable last_seen (never shifting to later scan dates) and log_activity avoids double TZ shift
    def test_watchlist_dates_stay_pinned_to_last_seen_and_log_activity_respects_timezone(self, im_module, monkeypatch, tmp_path):
        real_log_activity = im_module.log_activity
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        monkeypatch.setattr(im_module, "send_notification_channels", lambda *a, **kw: (True, True))

        # 1. Partial removal in timeline must NOT leak its later scan date into following_removed_at
        tl_path = im_module._follow_timeline_path("alice", is_multi=False)
        # 12 handles out of reported_count=24 -> partial (12 < 24-10) AND substantial (>= 50% coverage)
        steady = [f"s{i}" for i in range(12)]
        im_module.record_follow_timeline_snapshot(
            tl_path, "followings", ["vip_user"] + steady, reported_count=24, timestamp_iso="2025-12-18T11:21:16+00:00"
        )
        # Later partial REST scan omits vip_user (recorded as partial removal on Dec 23)
        im_module.record_follow_timeline_snapshot(
            tl_path, "followings", steady, reported_count=24, timestamp_iso="2025-12-23T01:56:46+00:00"
        )
        for day in range(24, 29):
            im_module.record_follow_timeline_snapshot(
                tl_path, "followings", steady, reported_count=24, timestamp_iso=f"2025-12-{day:02d}T03:00:00+00:00", additive_only=True
            )

        im_module.add_watchlist_entry("vip_user")
        tl_data = im_module._read_follow_timeline_file(tl_path)
        hits = im_module.check_watchlist_absent_removals("alice", "followings", tl_data)
        assert len(hits) == 1
        # Hit timestamp is anchored to immutable last_seen, while detected_at tracks when the scan caught it
        assert hits[0]["ts"] == "2025-12-18T11:21:16+00:00"
        assert hits[0].get("detected_at")

        # Subsequent call deduplicates and never shifts or re-emits the alert
        assert im_module.check_watchlist_absent_removals("alice", "followings", tl_data) == []

        wl = client.get("/api/watchlist").get_json()["watchlist"]
        match = wl["watched"][0]["matches"][0]
        assert match["following_removed"] is True
        assert match["following_removed_at"] is None
        assert match["following_last_seen"] == "2025-12-18T11:21:16+00:00"
        assert wl["hits"][0]["ts"] == "2025-12-18T11:21:16+00:00"
        assert wl["hits"][0]["detected_at"] == hits[0]["detected_at"]

        # 2. log_activity must not double-subtract timezone offset in non-UTC timezones
        monkeypatch.setattr(im_module, "LOCAL_TIMEZONE", "America/Sao_Paulo")
        monkeypatch.setattr(im_module, "WEB_DASHBOARD_DATA", {"activities": [], "targets": {}, "session": {}})
        fixed_local = im_module.local_timezone().localize(__import__("datetime").datetime(2026, 12, 28, 0, 7, 26))
        monkeypatch.setattr(im_module, "now_local", lambda: fixed_local)
        real_log_activity("Test TZ", user="alice")
        assert im_module.WEB_DASHBOARD_DATA["activities"][0]["time"] == "00:07:26"


class TestConsolidatedActiveBaseAndBrowserStatus:
    # Consolidated Active Base keeps active + observing (3-4x) handles, excludes 5x+ likely/confirmed removals and reports coverage metrics
    def test_consolidated_scope_classifies_confidence_tiers_and_exports_csv(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        f_path, g_path = im_module.get_follow_list_paths("alice")
        Path(f_path).parent.mkdir(parents=True, exist_ok=True)
        # Latest saved slices are partial (6 of 10)
        steady = ["s1", "s2", "s3", "s4", "s5", "s6"]
        Path(f_path).write_text(json.dumps([10, steady]), encoding="utf-8")
        Path(g_path).write_text(json.dumps([10, steady]), encoding="utf-8")

        tl_path = im_module._follow_timeline_path("alice")
        # Initial scan includes everyone: steady + obs_user + gone5_user
        im_module.record_follow_timeline_snapshot(tl_path, "followers", steady + ["obs_user", "gone5_user"], reported_count=10, timestamp_iso="2025-12-01T10:00:00+00:00")
        im_module.record_follow_timeline_snapshot(tl_path, "followings", steady + ["obs_user", "gone5_user"], reported_count=10, timestamp_iso="2025-12-01T10:00:00+00:00")
        # Scans 2..3: obs_user is still present, gone5_user is absent
        for day in (2, 3):
            im_module.record_follow_timeline_snapshot(tl_path, "followings", steady + ["obs_user"], reported_count=10, timestamp_iso=f"2025-12-0{day}T10:00:00+00:00", additive_only=True)
        # Scans 4..6: both obs_user (3x absent) and gone5_user (5x absent) are absent
        for day in (4, 5, 6):
            im_module.record_follow_timeline_snapshot(tl_path, "followings", steady, reported_count=10, timestamp_iso=f"2025-12-0{day}T10:00:00+00:00", additive_only=True)

        resp = client.get("/api/follow-analysis/alice?category=mutual&scope=consolidated")
        assert resp.status_code == 200
        analysis = resp.get_json()["analysis"]
        items = set(analysis["items"])
        # obs_user (3x absent) remains in Consolidated Active Base; gone5_user (5x absent) is excluded
        assert "obs_user" in items
        assert "gone5_user" not in items
        assert analysis["item_dates"]["obs_user"]["confidence_tier"] == "observing"
        assert analysis["item_dates"]["obs_user"]["absent_scans"] == 3

        rel = analysis["reliability"]["followings"]
        assert rel["official_count"] == 10
        assert rel["consolidated_count"] == 7
        assert rel["confirmed_active_count"] == 6
        assert rel["observing_count"] == 1
        assert rel["likely_removed_count"] == 1
        assert rel["substantial_scans"] == 6
        assert 55.0 <= rel["avg_coverage_pct"] <= 80.0

        # Consolidated CSV export includes Confidence columns and excludes gone5_user
        csv_resp = client.get("/api/follow-analysis/alice/export.csv?scope=consolidated")
        assert csv_resp.status_code == 200
        csv_text = csv_resp.get_data(as_text=True)
        assert "Confidence,Confidence %,Absent Scans,First Seen,Last Seen" in csv_text
        assert "Mutual,obs_user," in csv_text
        # gone5_user left followings (5x absent) while still active in followers -> reclassified from Mutual to Fan
        assert "Mutual,gone5_user," not in csv_text
        assert "Fan,gone5_user," in csv_text

        # Follow Changes endpoint also exposes observing_count, coverage_pct and confidence_pct
        fc_resp = client.get("/api/follow-changes/alice?relation=followings")
        assert fc_resp.status_code == 200
        fc_rel = fc_resp.get_json()["changes"]["relations"]["followings"]
        assert fc_rel["observing_count"] == 1
        assert fc_rel["consolidated_active_count"] == 7
        assert fc_rel["coverage_pct"] > 0
        likely = fc_rel["likely_unfollowed_items"]
        assert any(it["handle"] == "gone5_user" and it["confidence_tier"] == "likely_removed" and it["confidence_pct"] >= 95.0 for it in likely)

    # Browser source status endpoint checks Playwright readiness and TLS fingerprint compatibility live
    def test_browser_source_status_endpoint_reports_readiness_and_mismatch(self, im_module, monkeypatch, tmp_path):
        client = _client(im_module, monkeypatch, tmp_path, targets=["alice"])
        monkeypatch.setattr(im_module, "browser_follow_list_readiness", lambda: (True, "", ""))
        monkeypatch.setattr(im_module, "FOLLOW_LIST_BROWSER_CHANNEL", "chrome")

        bad = client.get("/api/browser-source/status?http_backend=curl_cffi&impersonate=firefox")
        assert bad.status_code == 200
        bs_bad = bad.get_json()["browser_source"]
        assert bs_bad["playwright_ready"] is True
        assert bs_bad["identity_mismatch"] is True
        assert bs_bad["ready"] is False

        ok = client.get("/api/browser-source/status?http_backend=curl_cffi&impersonate=chrome")
        assert ok.status_code == 200
        bs_ok = ok.get_json()["browser_source"]
        assert bs_ok["playwright_ready"] is True
        assert bs_ok["identity_mismatch"] is False
        assert bs_ok["ready"] is True
