from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from hearthledger.billing import run_daily_bill_reminders
from hearthledger.config import Settings
from hearthledger.db import Database
from hearthledger.demo import seed_demo_data
from hearthledger.imap_sync import preview_mailbox_emails, process_email_message
from hearthledger.judge import get_judge_status, should_run_judge
from hearthledger.parser import email_matches_filters, parse_email_regex
from hearthledger.server import create_server


def _make_settings(tmp_dir: Path, port: int = 0) -> Settings:
    return Settings(
        host="127.0.0.1",
        port=port,
        db_path=tmp_dir / "test.db",
        secret_key="test-secret-key-not-for-production",
        default_currency="INR",
        session_ttl_days=1,
        cookie_secure=False,
        poll_interval_seconds=300,
        daily_alert_hour=9,
        reminder_check_interval_seconds=1800,
        enable_scheduler=False,
        openrouter_api_key="sk-or-test-key",
        openrouter_model="google/gemini-2.5-flash-lite",
        openrouter_base_url="https://openrouter.ai/api/v1",
        openrouter_app_name="HearthLedgerTest",
        ntfy_server_url="https://ntfy.sh",
        telegram_bot_token="",
        seed_demo_if_empty=False,
        default_home_split_mode="joint_covered",
        web_dir=Path(__file__).resolve().parent.parent / "web",
    )


class TestParser(unittest.TestCase):
    def test_debit_upi_expense(self):
        res = parse_email_regex(
            "alerts@hdfcbank.net",
            "UPI Transaction Alert",
            "Dear Customer, Rs.1,450.50 has been debited from account XX4421 to BigBasket on 28-12-2026. Ref No: UTR123456789.",
        )
        self.assertEqual(res.kind, "transaction")
        assert res.transaction is not None
        self.assertEqual(res.transaction.amount, 1450.50)
        self.assertEqual(res.transaction.direction, "debit")
        self.assertEqual(res.transaction.category_type, "expense")
        self.assertEqual(res.transaction.category, "Groceries")
        self.assertEqual(res.transaction.account_identifier, "4421")
        self.assertEqual(res.transaction.reference_id, "UTR123456789")
        self.assertEqual(res.transaction.txn_date, "2026-12-28")

    def test_sbi_card_ignores_inform_you_that_preamble(self):
        res = parse_email_regex(
            "onlinesbicard@sbicard.com",
            "Transaction Alert from SBI Card",
            "Dear Cardholder, We wish to inform you that Rs.5,000.00 spent on SBI Credit Card ending 4359 at HOTEL THE FAME on 16-01-2024.",
        )
        self.assertEqual(res.kind, "transaction")
        assert res.transaction is not None
        self.assertEqual(res.transaction.amount, 5000.0)
        self.assertEqual(res.transaction.merchant, "HOTEL THE FAME")
        self.assertEqual(res.transaction.account_identifier, "4359")

    def test_investment_sip(self):
        res = parse_email_regex(
            "alerts@zerodha.com",
            "SIP Order Executed",
            "Your Mutual Fund SIP purchase of INR 10,000.00 has been debited on 2026-12-10. Folio: ZER123456.",
        )
        self.assertEqual(res.kind, "transaction")
        assert res.transaction is not None
        self.assertEqual(res.transaction.category_type, "investment")
        self.assertEqual(res.transaction.amount, 10000.0)

    def test_bill_reminder_extracts_total_not_minimum(self):
        res = parse_email_regex(
            "statements@hdfcbank.net",
            "HDFC Credit Card Statement - Payment Reminder",
            (
                "Statement for card ending XX1234.\n"
                "Minimum Amount Due: Rs. 1,245.00\n"
                "Total Amount Due: Rs. 24,850.00\n"
                "Payment Due Date: 15-01-2027\n"
            ),
        )
        self.assertEqual(res.kind, "bill")
        assert res.bill is not None
        self.assertEqual(res.bill.total_amount_due, 24850.0)
        self.assertEqual(res.bill.minimum_amount_due, 1245.0)
        self.assertEqual(res.bill.due_date, "2027-01-15")
        self.assertEqual(res.bill.account_identifier, "1234")

    def test_bill_with_only_minimum_due_never_uses_minimum_as_total(self):
        res = parse_email_regex(
            "alerts@bank.net",
            "Payment Reminder",
            "Minimum Amount Due: Rs. 500.00. Payment Due Date: 15-01-2027.",
        )
        # Must NOT return a bill with total_amount_due = 500!
        self.assertNotEqual(res.kind, "bill")

    def test_noise_otp_skipped(self):
        res = parse_email_regex(
            "alerts@bank.net",
            "Your OTP for login",
            "Your one-time password is 482910. Valid for 5 minutes.",
        )
        self.assertEqual(res.kind, "skip")

    def test_subject_and_body_filters(self):
        # Subject-only
        self.assertTrue(email_matches_filters("HDFC Debit Alert", "Hello world", subject_filter="alert", body_filter=""))
        self.assertFalse(email_matches_filters("Monthly Newsletter", "Rs. 500 debited", subject_filter="alert", body_filter=""))
        # Body-only (subject optional!)
        self.assertTrue(email_matches_filters("Generic Notice", "Amount Rs. 900 debited from XX1234", subject_filter="", body_filter="debited, total due"))
        self.assertFalse(email_matches_filters("Alert", "Just checking in", subject_filter="", body_filter="debited, total due"))
        # Both filters: ANY vs ALL
        self.assertTrue(email_matches_filters("Statement", "Nothing here", subject_filter="statement", body_filter="debited", filter_match="any"))
        self.assertFalse(email_matches_filters("Statement", "Nothing here", subject_filter="statement", body_filter="debited", filter_match="all"))
        self.assertTrue(email_matches_filters("Statement", "Rs. 500 debited", subject_filter="statement", body_filter="debited", filter_match="all"))


class TestOpenRouterFallbackAndBilling(unittest.TestCase):
    def test_openrouter_fallback_on_ambiguous_email(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            db = Database(settings.db_path)
            seed_demo_data(db, settings)

            fake_response_body = json.dumps(
                {
                    "model": "google/gemini-2.5-flash-lite",
                    "usage": {"total_tokens": 182},
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "kind": "bill",
                                        "bill": {
                                            "biller_name": "Society Maintenance",
                                            "bill_type": "utility",
                                            "account_identifier": "FLAT302",
                                            "total_amount_due": 6500.00,
                                            "minimum_amount_due": None,
                                            "currency": "INR",
                                            "due_date": (date.today() + timedelta(days=5)).isoformat(),
                                        },
                                    }
                                )
                            }
                        }
                    ],
                }
            ).encode("utf-8")

            class FakeResp:
                status = 200

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self):
                    return fake_response_body

            with patch("urllib.request.urlopen", return_value=FakeResp()) as mock_url:
                res = process_email_message(
                    db,
                    settings,
                    sender="treasurer@mygate.example",
                    subject="Gentle nudge regarding December apartment upkeep",
                    body="Hi folks, kindly settle six thousand five hundred rupees for Flat 302 upkeep before next week.",
                    received_at=date.today().isoformat(),
                    owner_type="joint",
                    learn_regex=False,
                )
            self.assertTrue(mock_url.called)
            self.assertEqual(res["status"], "parsed_bill")
            self.assertEqual(res["parse_method"], "llm")
            with db.read() as conn:
                log = conn.execute("SELECT llm_tokens, parse_method FROM email_logs WHERE id = ?", (res["email_log_id"],)).fetchone()
                self.assertEqual(log["parse_method"], "llm")
                self.assertEqual(log["llm_tokens"], 182)
            db.close()

    def test_minimum_payment_keeps_bill_partial_and_alerts_daily_until_total_paid(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            settings.openrouter_api_key = ""
            db = Database(settings.db_path)
            seed_demo_data(db, settings)

            with db.read() as conn:
                user1 = conn.execute("SELECT id FROM users WHERE username = 'user1'").fetchone()
                user2 = conn.execute("SELECT id FROM users WHERE username = 'user2'").fetchone()
                # User 1's Card A starts partial (1245 min paid of 24850 total)
                card_a = conn.execute("SELECT * FROM bills WHERE biller_name = 'Card A 1234'").fetchone()
                self.assertEqual(card_a["status"], "partial")
                self.assertEqual(card_a["assigned_to_user_id"], user1["id"])

            # Clear alert date and simulate next day — user1 MUST get alerted
            next_day = (date.today() + timedelta(days=1)).isoformat()
            with patch("hearthledger.billing.deliver_user_alert", return_value="sent") as mock_push:
                sent = run_daily_bill_reminders(db, settings, force=True, today_str=next_day)
            alerted_bill_ids = {s["bill_id"] for s in sent}
            self.assertIn(card_a["id"], alerted_bill_ids)
            pushed_user_ids = {call.args[0]["id"] for call in mock_push.call_args_list}
            # Both user1 (Card A) and user2 (BESCOM + Card B) get their OWN alerts
            self.assertIn(user1["id"], pushed_user_ids)
            self.assertIn(user2["id"], pushed_user_ids)

            # Now pay another Rs 2,000 (still below remaining 23,605!) — MUST stay partial!
            res_partial = process_email_message(
                db,
                settings,
                sender="alerts@hdfcbank.net",
                subject="Credit Card Payment Received",
                body="Thank you for your payment of Rs. 2,000.00 towards HDFC Credit Card ending XX1234 on " + date.today().isoformat(),
                received_at=date.today().isoformat(),
                owner_type="personal",
                owner_user_id=user1["id"],
            )
            self.assertEqual(res_partial["status"], "parsed_txn")
            self.assertEqual(res_partial["matched_bills"][0]["status"], "partial")

            # Now pay the remaining Rs 21,605.00 — MUST mark PAID and STOP future alerts!
            res_full = process_email_message(
                db,
                settings,
                sender="alerts@hdfcbank.net",
                subject="Credit Card Payment Received",
                body="Thank you for your payment of Rs. 21,605.00 towards HDFC Credit Card ending XX1234 Ref UTR99887766 on " + date.today().isoformat(),
                received_at=date.today().isoformat(),
                owner_type="personal",
                owner_user_id=user1["id"],
            )
            self.assertEqual(res_full["matched_bills"][0]["status"], "paid")

            day_after = (date.today() + timedelta(days=2)).isoformat()
            sent_after = run_daily_bill_reminders(db, settings, force=True, today_str=day_after)
            self.assertNotIn(card_a["id"], {s["bill_id"] for s in sent_after})
            db.close()

    def test_shared_inbox_routes_by_last_4_digits(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            settings.openrouter_api_key = ""
            db = Database(settings.db_path)
            seed_demo_data(db, settings)

            # A single 'joint' inbox receives Card A (1234 -> user1), Card B (2345 -> user2), and Joint (9012 -> joint)
            r1 = process_email_message(
                db, settings,
                sender="alerts@hdfcbank.net",
                subject="Credit Card Alert",
                body="Rs. 500.00 debited on HDFC Credit Card XX1234 at Cafe on " + date.today().isoformat(),
                received_at=date.today().isoformat(),
                owner_type="joint",
            )
            r2 = process_email_message(
                db, settings,
                sender="alerts@hdfcbank.net",
                subject="Credit Card Alert",
                body="Rs. 700.00 debited on HDFC Credit Card XX2345 at Books on " + date.today().isoformat(),
                received_at=date.today().isoformat(),
                owner_type="joint",
            )
            r3 = process_email_message(
                db, settings,
                sender="alerts@hdfcbank.net",
                subject="Account Alert",
                body="Rs. 900.00 debited from A/c XX9012 at Grocery on " + date.today().isoformat(),
                received_at=date.today().isoformat(),
                owner_type="joint",
            )
            with db.read() as conn:
                t1 = conn.execute("SELECT a.name, t.is_shared FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.id = ?", (r1["transaction_id"],)).fetchone()
                t2 = conn.execute("SELECT a.name, t.is_shared FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.id = ?", (r2["transaction_id"],)).fetchone()
                t3 = conn.execute("SELECT a.name, t.is_shared FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.id = ?", (r3["transaction_id"],)).fetchone()
            self.assertEqual((t1["name"], t1["is_shared"]), ("Card A", 0))
            self.assertEqual((t2["name"], t2["is_shared"]), ("Card B", 0))
            self.assertEqual((t3["name"], t3["is_shared"]), ("Joint Household", 1))
            db.close()

    def test_llm_learns_regex_rule_and_reuses_it_without_llm(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            db = Database(settings.db_path)
            seed_demo_data(db, settings)
            # Disable judge so only fallback + synthesis fire on email #1
            db.set_setting("judge_enabled", "0")

            extract_resp = json.dumps(
                {
                    "model": "z-ai/glm-5.3-flash",
                    "usage": {"total_tokens": 120},
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "kind": "transaction",
                                        "transaction": {
                                            "txn_date": "2026-12-20",
                                            "amount": 1234.0,
                                            "currency": "INR",
                                            "direction": "debit",
                                            "category_type": "expense",
                                            "category": "Dining",
                                            "merchant": "CornerRoast",
                                            "account_identifier": "1234",
                                        },
                                    }
                                )
                            }
                        }
                    ],
                }
            ).encode("utf-8")

            synth_resp = json.dumps(
                {
                    "model": "z-ai/glm-5.3-flash",
                    "usage": {"total_tokens": 150},
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "name": "CornerWallet Custom Charge",
                                        "kind": "transaction",
                                        "sender_pattern": "cornerwallet",
                                        "match_pattern": r"wallet\s+charge\s+settled",
                                        "patterns": {
                                            "amount": r"value\s*=\s*([0-9]+(?:\.[0-9]{1,2})?)",
                                            "merchant": r"shop\s*=\s*([A-Za-z0-9]+)",
                                            "account_identifier": r"card\s*=\s*(\d{4})",
                                        },
                                        "fixed_fields": {
                                            "currency": "INR",
                                            "direction": "debit",
                                            "category_type": "expense",
                                        },
                                    }
                                )
                            }
                        }
                    ],
                }
            ).encode("utf-8")

            class FakeResp:
                def __init__(self, body: bytes) -> None:
                    self._body = body
                    self.status = 200

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self):
                    return self._body

            with patch("urllib.request.urlopen", side_effect=[FakeResp(extract_resp), FakeResp(synth_resp)]) as mock_llm:
                r1 = process_email_message(
                    db, settings,
                    sender="no-reply@cornerwallet.example",
                    subject="Notice",
                    body="Wallet charge settled; value=1234 shop=CornerRoast card=1234",
                    received_at="2026-12-20",
                    owner_type="personal",
                    owner_user_id=1,
                )
            self.assertEqual(mock_llm.call_count, 2)
            self.assertEqual(r1["parse_method"], "llm")
            self.assertIsNotNone(r1["learned_rule"])
            self.assertEqual(r1["learned_rule"]["status"], "created")

            # Second email with different amount & shop MUST match learned_regex with ZERO LLM calls!
            with patch("urllib.request.urlopen") as mock_llm_2:
                r2 = process_email_message(
                    db, settings,
                    sender="no-reply@cornerwallet.example",
                    subject="Notice",
                    body="Wallet charge settled; value=888.50 shop=FreshBake card=1234",
                    received_at="2026-12-21",
                    owner_type="personal",
                    owner_user_id=1,
                )
            self.assertFalse(mock_llm_2.called)
            self.assertEqual(r2["parse_method"], "learned_regex")
            self.assertEqual(r2["matched_rule_id"], r1["learned_rule"]["id"])
            with db.read() as conn:
                t2 = conn.execute("SELECT amount, merchant FROM transactions WHERE id = ?", (r2["transaction_id"],)).fetchone()
                self.assertEqual(t2["amount"], 888.50)
                self.assertEqual(t2["merchant"], "FreshBake")
                log2 = conn.execute("SELECT body_preview FROM email_logs WHERE id = ?", (r2["email_log_id"],)).fetchone()
                self.assertIn("FreshBake", log2["body_preview"])
            db.close()

    def test_judge_week1_all_then_daily_10_cap_with_seed(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            db = Database(settings.db_path)
            start = date.today() - timedelta(days=2)
            db.set_setting("judge_started_at", start.isoformat())
            db.set_setting("judge_daily_sample_limit", "10")
            db.set_setting("judge_random_seed", "my-seed")

            # Day 3 (inside Week 1): judges every request
            ok, reason = should_run_judge(db, "msg-1", today_str=date.today().isoformat())
            self.assertTrue(ok)
            self.assertIn("week1", reason)

            # Day 10 (after Week 1): sampling mode, stops after 10 judged today
            after_week = (start + timedelta(days=9)).isoformat()
            st = get_judge_status(db, today_str=after_week)
            self.assertEqual(st["phase"], "daily_sample")
            with db.write() as conn:
                for i in range(10):
                    conn.execute(
                        "INSERT INTO email_logs(message_id, subject, status, parse_method, judge_verdict, judge_date, created_at) "
                        "VALUES (?, 's', 'parsed_txn', 'regex', 'pass', ?, ?)",
                        (f"j-{i}", after_week, f"{after_week}T10:00:00Z"),
                    )
            ok_cap, reason_cap = should_run_judge(db, "msg-11", today_str=after_week)
            self.assertFalse(ok_cap)
            self.assertEqual(reason_cap, "daily_cap_reached")
            db.close()

    def test_batch_preview_pulls_5_matching_by_body_filter(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            settings.openrouter_api_key = ""
            db = Database(settings.db_path)
            seed_demo_data(db, settings)
            with db.write() as conn:
                mb_id = conn.execute(
                    "INSERT INTO mailboxes(label, owner_type, owner_user_id, imap_host, imap_port, imap_user, "
                    "password_value, folder, subject_filter, body_filter, filter_match, use_ssl, created_at) "
                    "VALUES ('Test MB', 'personal', 1, 'imap.example', 993, 'u1@example', 'pw', 'INBOX', '', 'debited', 'any', 1, '2026-12-30T00:00:00Z')"
                ).lastrowid

            # 6 matching bank emails + 2 non-matching newsletters
            raw_emails = {}
            for i in range(1, 9):
                if i in (3, 6):
                    raw = f"From: news@shop.example\r\nSubject: Weekly Sale #{i}\r\nMessage-ID: <m{i}>\r\n\r\nBig discounts today.".encode()
                else:
                    raw = f"From: alerts@hdfcbank.net\r\nSubject: Notice #{i}\r\nMessage-ID: <m{i}>\r\n\r\nRs. {i}00.00 debited from A/c XX1234 at Shop{i} on 2026-12-2{i}.".encode()
                raw_emails[str(i)] = raw

            class FakeIMAP:
                def __init__(self, *a, **kw): pass
                def login(self, u, p): return ("OK", [])
                def select(self, f, readonly=True): return ("OK", [b"8"])
                def uid(self, cmd, *args):
                    if cmd == "search":
                        return ("OK", [b"1 2 3 4 5 6 7 8"])
                    return ("OK", [(b"1", raw_emails[args[0]])])
                def logout(self): return ("BYE", [])

            with patch("imaplib.IMAP4_SSL", FakeIMAP):
                res = preview_mailbox_emails(db, settings, mb_id, subject_filter="", body_filter="debited", limit=5)
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["items"]), 5)
            # Every preview item includes cleaned body contents
            self.assertTrue(all("debited" in it["body_preview"] for it in res["items"]))
            self.assertEqual(res["items"][0]["parse"]["kind"], "transaction")
            db.close()

    def test_openrouter_null_content_does_not_crash(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            db = Database(settings.db_path)
            seed_demo_data(db, settings)
            null_resp = json.dumps(
                {"model": "z-ai/glm-5.3-flash", "usage": {"total_tokens": 400}, "choices": [{"message": {"content": None, "reasoning": "thinking..."}}]}
            ).encode("utf-8")

            class FakeResp:
                status = 200
                def __enter__(self): return self
                def __exit__(self, *args): return False
                def read(self): return null_resp

            with patch("urllib.request.urlopen", return_value=FakeResp()):
                res = process_email_message(
                    db, settings,
                    sender="alerts@bank.example",
                    subject="Unusual statement wording",
                    body="Please review your balance of Rs 1500 rupees.",
                    received_at="2026-12-30",
                    owner_type="personal",
                    owner_user_id=1,
                )
            self.assertEqual(res["status"], "failed")
            self.assertEqual(res["reason"], "openrouter_empty_or_invalid_json")
            db.close()


class TestEndToEndAPIAndPrivacy(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.settings = _make_settings(Path(self._td.name), port=0)
        self.settings.openrouter_api_key = ""
        self.db = Database(self.settings.db_path)
        seed_demo_data(self.db, self.settings)
        self.server = create_server(self.db, self.settings)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.db.close()
        self._td.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None, token: str = "") -> tuple[int, dict]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8"))
            finally:
                exc.close()

    def test_privacy_isolation_share_toggle_and_bill_silence(self):
        # Login both users
        st, u1_login = self._req("POST", "/api/auth/login", {"username": "user1", "password": "demo1234"})
        self.assertEqual(st, 200)
        u1_tok = u1_login["token"]

        st, u2_login = self._req("POST", "/api/auth/login", {"username": "user2", "password": "demo1234"})
        self.assertEqual(st, 200)
        u2_tok = u2_login["token"]

        # user2 must NOT see user1's private Myntra transaction or private Card A bill
        _, u2_txns = self._req("GET", "/api/transactions?scope=all", token=u2_tok)
        merchants_u2 = [t["merchant"] for t in u2_txns["transactions"]]
        self.assertNotIn("Myntra", merchants_u2)
        self.assertIn("BigBasket", merchants_u2)  # joint is visible by default!
        self.assertIn("Blinkit", merchants_u2)    # user1 shared -> visible!
        # Transaction responses include account_identifier so UI clearly shows Card A ••1234 / Card B ••2345
        blinkit = next(t for t in u2_txns["transactions"] if t["merchant"] == "Blinkit")
        self.assertEqual((blinkit["account_name"], blinkit["account_identifier"]), ("Card A", "1234"))

        _, u2_bills = self._req("GET", "/api/bills?status=all", token=u2_tok)
        bill_names_u2 = [b["biller_name"] for b in u2_bills["bills"]]
        self.assertNotIn("Card A 1234", bill_names_u2)
        self.assertIn("BESCOM Electricity", bill_names_u2)

        # Find user1's private Myntra txn and verify user2 cannot toggle it
        _, u1_txns = self._req("GET", "/api/transactions?scope=personal", token=u1_tok)
        myntra = next(t for t in u1_txns["transactions"] if t["merchant"] == "Myntra")
        st_unauth, _ = self._req("POST", f"/api/transactions/{myntra['id']}/share", {"is_shared": True}, token=u2_tok)
        self.assertEqual(st_unauth, 404)

        # user1 toggles Myntra -> Home Expense -> user2 immediately sees it & Home total increases!
        _, dash_before = self._req("GET", "/api/dashboard", token=u2_tok)
        st_ok, _ = self._req("POST", f"/api/transactions/{myntra['id']}/share", {"is_shared": True, "home_share_pct": 100}, token=u1_tok)
        self.assertEqual(st_ok, 200)
        _, dash_after = self._req("GET", "/api/dashboard", token=u2_tok)
        self.assertAlmostEqual(
            dash_after["home"]["total_expenses"] - dash_before["home"]["total_expenses"],
            myntra["amount"],
            places=2,
        )

        # user1 renames Card A (1234) and confirms transactions reflect the new name immediately
        _, u1_accts = self._req("GET", "/api/accounts", token=u1_tok)
        card_a = next(a for a in u1_accts["accounts"] if a["identifier"] == "1234")
        st_put, _ = self._req(
            "PUT",
            f"/api/accounts/{card_a['id']}",
            {"name": "Travel Card A", "identifier": "1234", "account_type": "credit_card", "owner_type": "personal"},
            token=u1_tok,
        )
        self.assertEqual(st_put, 200)
        _, u1_txns_after = self._req("GET", f"/api/transactions?account_id={card_a['id']}", token=u1_tok)
        self.assertTrue(all(t["account_name"] == "Travel Card A" for t in u1_txns_after["transactions"]))

        # user2 CANNOT edit user1's private card
        st_deny, _ = self._req("PUT", f"/api/accounts/{card_a['id']}", {"name": "Hacked"}, token=u2_tok)
        self.assertEqual(st_deny, 404)

        # Silence user2's BESCOM bill -> reminders skip it
        bescom = next(b for b in u2_bills["bills"] if b["biller_name"] == "BESCOM Electricity")
        st_sil, _ = self._req("POST", f"/api/bills/{bescom['id']}/silence", {"mode": "forever"}, token=u2_tok)
        self.assertEqual(st_sil, 200)
        _, rem_res = self._req("POST", "/api/bills/run-reminders", {"force": True}, token=u2_tok)
        self.assertNotIn(bescom["id"], {s["bill_id"] for s in rem_res["sent"]})

        # Unsilence -> reminder fires again
        self._req("POST", f"/api/bills/{bescom['id']}/unsilence", {}, token=u2_tok)
        _, rem_res2 = self._req("POST", "/api/bills/run-reminders", {"force": True}, token=u2_tok)
        self.assertIn(bescom["id"], {s["bill_id"] for s in rem_res2["sent"]})

        # Mailbox creation works with BOTH subject_filter and body_filter blank (label-only mode)
        st_mb_blank, mb_blank = self._req(
            "POST",
            "/api/mailboxes",
            {"label": "LabelOnly", "imap_user": "u@example.com", "folder": "bank-alerts", "subject_filter": "", "body_filter": ""},
            token=u1_tok,
        )
        self.assertEqual(st_mb_blank, 201)
        self.assertIn("id", mb_blank)
        st_mb_ok, mb_res = self._req(
            "POST",
            "/api/mailboxes",
            {"label": "BodyOnly", "imap_user": "u@example.com", "subject_filter": "", "body_filter": "debited, total due"},
            token=u1_tok,
        )
        self.assertEqual(st_mb_ok, 201)
        self.assertIn("id", mb_res)

        # OpenRouter model can be overridden live from UI settings (no restart required)
        st_llm, llm_res = self._req("POST", "/api/settings/llm", {"openrouter_model": "z-ai/glm-5.3-flash"}, token=u1_tok)
        self.assertEqual(st_llm, 200)
        self.assertEqual(llm_res["openrouter_model"], "z-ai/glm-5.3-flash")
        _, auth_st = self._req("GET", "/api/auth/status", token=u1_tok)
        self.assertEqual(auth_st["openrouter_model"], "z-ai/glm-5.3-flash")

        # PWA assets served cleanly
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/") as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn(b"HearthLedger", resp.read())


if __name__ == "__main__":
    unittest.main()
