from __future__ import annotations

import csv
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from plan_batch import PUBLIC_RE, extract_emails, main, resolve_timezone, route_history_eligibility


class RouteAddressTests(unittest.TestCase):
    def test_route_exclusions_and_public_classification_use_the_whole_address(self) -> None:
        routes = extract_emails("O'Neil@a.test; neil@a.test; research&team@b.test")
        excluded = extract_emails(["o'neil@a.test"])
        self.assertEqual({"o'neil@a.test"}, excluded)
        self.assertEqual({"neil@a.test", "research&team@b.test"}, routes - excluded)
        self.assertFalse(any(PUBLIC_RE.search(email.split("@")[0]) for email in routes))

    def test_quoted_routes_and_adjacent_chinese_text_keep_their_boundaries(self) -> None:
        routes = extract_emails("""邮箱Alice+West@a.test地址；'bob@b.test'; "O'Lee@c.test", <info@d.test>""")
        self.assertEqual({"alice+west@a.test", "bob@b.test", "o'lee@c.test", "info@d.test"}, routes)

    def test_labels_and_query_parameters_still_match_exact_suppressions(self) -> None:
        for value in (
            "https://site.test/joe@url.test",
            "email=joe@url.test",
            "Sales|joe@url.test",
            "mailto:joe@url.test?cc=jane@copy.test",
            "ready/joe@url.test",
        ):
            with self.subTest(value=value):
                suppressed = {"joe@url.test"}
                if value.startswith("mailto:"):
                    suppressed.add("jane@copy.test")
                self.assertEqual(suppressed, extract_emails(value))

    def test_no_partial_match_for_chained_or_incomplete_domains(self) -> None:
        for value in ("wrong@a@b.test", "a@b.test@c.test", "a@sub.b.test12", "a@b.xn--p1ai"):
            with self.subTest(value=value):
                self.assertEqual(set(), extract_emails(value))


class RouteHistoryEligibilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 8, 10, 10, 0, tzinfo=timezone.utc)
        self.cutoff = self.now - timedelta(days=7)

    def test_never_sent_non_ready_route_is_eligible(self) -> None:
        eligible, source = route_history_eligibility(
            {"roll_status": "not_eligible", "roll_ready": False},
            None,
            self.cutoff,
        )
        self.assertTrue(eligible)
        self.assertEqual("derived_never_sent", source)

    def test_recent_route_send_blocks_even_if_source_says_ready(self) -> None:
        eligible, source = route_history_eligibility(
            {"roll_status": "ready", "roll_ready": True},
            self.now - timedelta(days=3),
            self.cutoff,
        )
        self.assertFalse(eligible)
        self.assertEqual("contact_7d_cooldown", source)

    def test_elapsed_route_cooldown_restores_non_ready_route(self) -> None:
        eligible, source = route_history_eligibility(
            {"roll_status": "not_eligible", "roll_ready": False},
            self.now - timedelta(days=8),
            self.cutoff,
        )
        self.assertTrue(eligible)
        self.assertEqual("derived_contact_cooldown_elapsed", source)

    def test_success_locked_route_remains_blocked(self) -> None:
        eligible, source = route_history_eligibility(
            {"roll_status": "success_locked", "roll_ready": False},
            None,
            self.cutoff,
        )
        self.assertFalse(eligible)
        self.assertEqual("source_success_locked", source)

    def test_london_timezone_fallback_tracks_summer_and_winter_offsets(self) -> None:
        summer = datetime(2026, 8, 10, 10, 0, tzinfo=timezone.utc)
        winter = datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(timedelta(hours=1), resolve_timezone("Europe/London", summer).utcoffset(summer))
        self.assertEqual(timedelta(0), resolve_timezone("Europe/London", winter).utcoffset(winter))


class LegacyBatchPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "out"
        self.bd, self.wb = Path(temp.name) / "bd.sqlite", Path(temp.name) / "wb.sqlite"
        with closing(sqlite3.connect(self.bd)) as db:
            db.executescript("""
                CREATE TABLE companies(company_id,standard_company_name,domain,country,primary_business_region,
                    rating,company_type,source,company_remark,status,is_blacklisted);
                CREATE TABLE contacts(contact_id,company_id,row_index,contact_name,contact_position,contact_route,
                    email_send_status,priority_contact_rank,priority_roll_status,raw_json);
                CREATE TABLE activity_records(company_id,recipient_email,smtp_status,sent_at,activity_date,raw_json);
            """)
            for key in ("one", "two", "three"):
                db.execute("INSERT INTO companies VALUES(?,?,?,'','','A','','','','active',0)", (key, key, key + ".test"))
                db.execute("INSERT INTO contacts VALUES(?,?,1,'Desk','',?,'include',1,'ready','{}')",
                           (key, key, "desk@" + key + ".test"))
            db.commit()
        with closing(sqlite3.connect(self.wb)) as db:
            db.executescript("""
                CREATE TABLE company(id,name,status);
                CREATE TABLE contact(id,company_id,email,status);
                CREATE TABLE sendrecord(company_id,recipient_email,smtp_status,sent_at,template_id,sender_account_id);
                CREATE TABLE suppression(email);
                CREATE TABLE bouncerecord(recipient_email,bounce_reason,detected_at);
                CREATE TABLE emaildraft(company_id,contact_id,status,sender_account_id,scheduled_at);
                CREATE TABLE emailtemplate(id,name,template_type,is_active);
                CREATE TABLE senderaccount(id,email,daily_limit,window_start,window_end,send_timezone,send_windows_json,is_active);
                INSERT INTO emailtemplate VALUES(1,'Synthetic','first_touch',1);
                INSERT INTO senderaccount VALUES(1,'sender@example.test',1,'08:00','17:00','','[]',1);
                INSERT INTO company VALUES(1,'one','active'),(2,'two','active'),(3,'three','active');
                INSERT INTO contact VALUES(1,1,'desk@one.test','active'),(2,2,'desk@two.test','active'),
                    (3,3,'desk@three.test','inactive');
                INSERT INTO emaildraft VALUES(1,1,'pending_review',1,NULL);
            """)

    def run_plan(self) -> dict:
        args = ["plan_batch.py", "--bd-db", str(self.bd), "--workbench-db", str(self.wb), "--out", str(self.out)]
        with patch.object(sys, "argv", args), patch("builtins.print"):
            self.assertEqual(main(), 0)
        return json.loads((self.out / "batch_plan.json").read_text(encoding="utf-8"))

    def test_arranged_drafts_are_not_overflow_or_legacy_status_blocks(self) -> None:
        report = self.run_plan()
        final = report["final"]
        self.assertEqual((final["already_arranged"], final["newly_queueable"], final["today_main_count"]), (1, 2, 1))
        with (self.out / "alternates.csv").open(encoding="utf-8-sig", newline="") as handle:
            overflow = [r for r in csv.DictReader(handle) if r["alternate_reason"] == "today_sender_capacity_overflow"]
        self.assertEqual(len(overflow), 1)
        self.assertEqual(final["capacity_overflow_count"], len(overflow))
        with (self.out / "main_candidates.csv").open(encoding="utf-8-sig", newline="") as handle:
            blocked = [r["bd_company_id"] for r in csv.DictReader(handle) if r["blocked_by_legacy_active_status"] == "True"]
        self.assertEqual(blocked, ["three"])

    def test_source_route_does_not_invent_a_shorter_recipient(self) -> None:
        addresses = ("céline@one.test", "o’connor@two.test", "mar!ie@three.test")
        with closing(sqlite3.connect(self.bd)) as db, closing(sqlite3.connect(self.wb)) as wb:
            for i, (company, email) in enumerate(zip(("one", "two", "three"), addresses), 1):
                db.execute("UPDATE contacts SET contact_route=? WHERE company_id=?", (email, company))
                wb.execute("UPDATE contact SET email=? WHERE id=?", (email, i))
                wb.execute("INSERT INTO suppression VALUES(?)", (email,))
            db.commit()
            wb.commit()
        self.assertEqual([], self.run_plan()["main_candidates"])

    def test_route_boundaries_preserve_labels_quotes_and_existing_owner_conflicts(self) -> None:
        with closing(sqlite3.connect(self.bd)) as db:
            db.executescript("""
                UPDATE contacts SET contact_route='邮箱：''Bob@one.test''；' WHERE company_id='one';
                UPDATE contacts SET contact_route='联系Ann@two.test。' WHERE company_id='two';
                UPDATE contacts SET contact_route='“O''Neil@three.test”' WHERE company_id='three';
            """)
            rows = self.run_plan()["main_candidates"]
            self.assertEqual({"bob@one.test", "ann@two.test", "o'neil@three.test"}, {r["selected_to"] for r in rows})
            db.executescript("""
                UPDATE contacts SET contact_route='ce\u0301line@two.test' WHERE company_id='one';
                UPDATE contacts SET contact_route='line@two.test' WHERE company_id='two';
            """)
        report = self.run_plan()
        self.assertEqual(["three"], [r["bd_company_id"] for r in report["main_candidates"]])
        self.assertEqual("source_email_owner_conflict", report["exclusions"][0]["details"][0]["reason"])

    def test_workbench_blacklist_flag_blocks_an_otherwise_active_company(self) -> None:
        with closing(sqlite3.connect(self.wb)) as db:
            db.executescript("""
                ALTER TABLE company ADD COLUMN is_blacklisted INTEGER DEFAULT 0;
                UPDATE company SET is_blacklisted=1 WHERE id=2;
                UPDATE company SET status='paused' WHERE id=3;
            """)
        report = self.run_plan()
        self.assertEqual(["one"], [r["bd_company_id"] for r in report["main_candidates"]])
        self.assertEqual({"no_go_or_protected_company_status": 2}, report["exclusion_counts"])

    def test_domain_suppression_on_legacy_schema_does_not_match_subdomains(self) -> None:
        with closing(sqlite3.connect(self.bd)) as db:
            db.executescript("UPDATE contacts SET contact_route='desk@sub.two.test' WHERE company_id='three';")
        with closing(sqlite3.connect(self.wb)) as db:
            db.executescript("INSERT INTO suppression VALUES(' @TWO.TEST ');")
        report = self.run_plan()
        self.assertEqual({"one", "three"}, {r["bd_company_id"] for r in report["main_candidates"]})
        self.assertEqual("suppression", report["exclusions"][0]["details"][0]["reason"])

    def test_domain_expiry_preserves_ambiguous_and_existing_exact_suppressions(self) -> None:
        with closing(sqlite3.connect(self.wb)) as db:
            db.executescript("""
                ALTER TABLE suppression ADD COLUMN expires_at TEXT;
                INSERT INTO suppression VALUES('@one.test','2026-03-11 18:00:00'),
                    ('@two.test','2026-03-11 20:00:00+08:00'),('desk@three.test','2020-01-01');
            """)
        now = datetime(2026, 3, 11, 12, tzinfo=timezone.utc)
        with patch("plan_batch.datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda tz: now.astimezone(tz)
            report = self.run_plan()
        self.assertEqual(["two"], [r["bd_company_id"] for r in report["main_candidates"]])

    def capacity_at(self, zone: str, now_utc: str, sent_at: str, scheduled_at: str) -> tuple[int, int]:
        with closing(sqlite3.connect(self.wb)) as db:
            db.execute("UPDATE senderaccount SET send_timezone=?", (zone,))
            db.execute("DELETE FROM sendrecord")
            db.execute("INSERT INTO sendrecord VALUES(4,'other@four.test','sent',?,1,1)", (sent_at,))
            db.execute("UPDATE emaildraft SET status='queued',scheduled_at=?", (scheduled_at,))
            db.commit()
        now = datetime.fromisoformat(now_utc).replace(tzinfo=timezone.utc)
        with patch("plan_batch.datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda tz: now.astimezone(tz)
            sender = self.run_plan()["sender_capacity"]["senders"][0]
        return sender["sent_today"], sender["reserved_today"]

    def test_london_fallback_resolves_both_midnight_offsets(self) -> None:
        with patch("plan_batch.ZoneInfo", side_effect=ZoneInfoNotFoundError):
            for day, prior, expected in (
                ("2026-03-29", "2026-03-28", (0, 0)),
                ("2026-10-25", "2026-10-24", (1, 1)),
            ):
                for hour in ("00:45", "02:15"):
                    with self.subTest(day=day, hour=hour):
                        counts = self.capacity_at("Europe/London", day + " " + hour,
                                                  prior + " 23:30:00", day + " 23:30:00")
                        self.assertEqual(counts, expected)

    def test_default_zone_fallback_includes_start_but_not_next_midnight(self) -> None:
        with patch("plan_batch.ZoneInfo", side_effect=ZoneInfoNotFoundError):
            counts = self.capacity_at("", "2026-01-12 10:00", "2026-01-11 16:00:00", "2026-01-12 16:00:00")
            self.assertEqual(counts, (1, 0))

    def test_repeated_midnight_includes_first_hour(self) -> None:
        try:
            ZoneInfo("America/Havana")
        except ZoneInfoNotFoundError:
            self.skipTest("Havana time zone data unavailable")
        counts = self.capacity_at("America/Havana", "2026-11-01 05:45", "2026-11-01 04:30:00", "2026-11-02 05:00:00")
        self.assertEqual(counts, (1, 0))


if __name__ == "__main__":
    unittest.main()
