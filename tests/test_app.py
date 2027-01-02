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

from hearthledger.billing import run_daily_bill_reminders, run_monthly_cc_settlement_reminders
from hearthledger.config import Settings
from hearthledger.db import Database
from hearthledger.demo import seed_demo_data
from hearthledger.imap_sync import preview_mailbox_emails, process_email_message
from hearthledger.parser import email_matches_filters, parse_email_regex
from hearthledger.transfers import reconcile_internal_transfers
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
            "Dear Cardholder, We wish to inform you that Rs.5,000.00 spent on SBI Credit Card ending 9876 at GRAND HOTEL on 16-01-2024.",
        )
        self.assertEqual(res.kind, "transaction")
        assert res.transaction is not None
        self.assertEqual(res.transaction.amount, 5000.0)
        self.assertEqual(res.transaction.merchant, "GRAND HOTEL")
        self.assertEqual(res.transaction.account_identifier, "9876")

    def test_autopay_detected_and_predebit_skipped(self):
        # Completed autopay / e-mandate -> parsed as debit expense tagged [Autopay]
        res = parse_email_regex(
            "alerts@axisbank.com",
            "Autopay executed successfully",
            "Your Autopay mandate of INR 649.00 for Netflix on card ending XX5678 has been processed on 2026-12-05.",
        )
        self.assertEqual(res.kind, "transaction")
        assert res.transaction is not None
        self.assertEqual(res.transaction.amount, 649.0)
        self.assertEqual(res.transaction.direction, "debit")
        self.assertIn("autopay", res.transaction.description.lower())

        # E-mandate without "autopay" word gets tagged [Autopay]
        res_si = parse_email_regex(
            "alerts@axisbank.com",
            "Standing Instruction executed",
            "E-Mandate of INR 299.00 for YouTube on card ending XX5678 has been processed on 2026-12-06.",
        )
        self.assertEqual(res_si.kind, "transaction")
        assert res_si.transaction is not None
        self.assertIn("[Autopay]", res_si.transaction.description)

        # Upcoming pre-debit notice -> NOT recorded as a debit yet
        pre = parse_email_regex(
            "alerts@axisbank.com",
            "Pre-debit notification for Autopay",
            "INR 649.00 will be debited from your card XX5678 for Netflix on 2026-12-05.",
        )
        self.assertNotEqual(pre.kind, "transaction")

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
            db.set_setting("llm_default_extractor", "0")
            seed_demo_data(db, settings)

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

    def test_credit_vs_income_and_type_change_updates_direction(self):
        # Generic credit email -> credit (NOT income); salary email -> income
        r_generic = parse_email_regex(
            "alerts@hdfcbank.net",
            "Amount credited to A/c XX4321",
            "Rs. 500.00 credited to your A/c XX4321 by Amazon on 2026-12-20.",
            fallback_date="2026-12-20",
        )
        self.assertEqual(r_generic.kind, "transaction")
        self.assertEqual(r_generic.transaction.direction, "credit")
        self.assertEqual(r_generic.transaction.category_type, "credit")
        self.assertEqual(r_generic.transaction.category, "Credit")

        r_salary = parse_email_regex(
            "alerts@hdfcbank.net",
            "Salary credited",
            "Rs. 80,000.00 salary credited to your A/c XX4321 on 2026-12-30.",
            fallback_date="2026-12-30",
        )
        self.assertEqual(r_salary.kind, "transaction")
        self.assertEqual(r_salary.transaction.direction, "credit")
        self.assertEqual(r_salary.transaction.category_type, "income")

    def test_email_template_fingerprint_similarity_and_finalization(self):
        from hearthledger.templates import find_best_template, upsert_template_rule

        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "tpl.db")
            with db.write() as conn:
                rid = conn.execute(
                    "INSERT INTO regex_rules(name, kind, match_pattern, patterns_json, created_at, updated_at) "
                    "VALUES ('Axis UPI', 'transaction', 'debited', '{}', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')"
                ).lastrowid
            t1 = upsert_template_rule(
                db, "alerts@axisbank.com", "INR 500.00 debited", "INR 500.00 debited from XX1234 on 01-12-2026 ref 123456789012", rid, verdict="pass"
            )
            self.assertEqual(t1["status"], "learning")
            # Different amount/date/ref -> exact SAME normalized template skeleton (similarity = 1.0)!
            best, sim = find_best_template(
                db, "alerts@axisbank.com", "INR 7000.00 debited", "INR 7000.00 debited from XX6540 on 30-12-2026 ref 999888777666"
            )
            self.assertIsNotNone(best)
            self.assertEqual(best["regex_rule_id"], rid)
            self.assertEqual(sim, 1.0)
            # Slight footer tweak -> similarity fallback still picks the right template (>= 0.80)!
            best2, sim2 = find_best_template(
                db, "alerts@axisbank.com", "INR 900.00 debited", "INR 900.00 debited from XX9876 on 31-12-2026 ref 111222333444 thank you"
            )
            self.assertIsNotNone(best2)
            self.assertGreaterEqual(sim2, 0.80)
            # Promote to finalized after 3 consecutive passes
            upsert_template_rule(db, "alerts@axisbank.com", "INR 500.00 debited", "INR 500.00 debited from XX1234 on 01-12-2026 ref 123456789012", rid, verdict="pass")
            t3 = upsert_template_rule(db, "alerts@axisbank.com", "INR 500.00 debited", "INR 500.00 debited from XX1234 on 01-12-2026 ref 123456789012", rid, verdict="pass")
            self.assertEqual(t3["status"], "finalized")
            # Backfill from email_logs safely without modifying transactions
            from hearthledger.templates import seed_templates_from_logs

            with db.write() as conn:
                conn.execute(
                    "INSERT INTO email_logs(message_id, sender, subject, body_preview, status, parse_method, matched_rule_id, created_at) "
                    "VALUES ('m-seed-1', 'alerts@hdfcbank.net', 'HDFC Alert', 'Rs. 250.00 spent on XX4321 at Cafe on 2026-12-10', 'parsed_txn', 'learned_regex', ?, '2026-12-10T10:00:00Z')",
                    (rid,),
                )
            seeded = seed_templates_from_logs(db)
            self.assertEqual(seeded["scanned_logs"], 1)
            self.assertGreaterEqual(seeded["total_templates"], 2)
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

    def test_internal_transfers_self_and_cross_user_excluded_from_spend(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            settings.openrouter_api_key = ""
            db = Database(settings.db_path)
            seed_demo_data(db, settings)

            # Pair 1: User 1 Salary (4421) -> User 2 Checking (7788) (cross-user, 1 day settlement lag)
            r_deb = process_email_message(
                db, settings,
                sender="alerts@icicibank.com",
                subject="Debit Alert",
                body="Rs. 15,000.00 debited from A/c XX4421 to External Payee on 2026-12-20.",
                received_at="2026-12-20",
                owner_type="personal",
                owner_user_id=1,
            )
            r_cred = process_email_message(
                db, settings,
                sender="alerts@axisbank.com",
                subject="Credit Alert",
                body="Rs. 15,000.00 credited to A/c XX7788 on 2026-12-21.",
                received_at="2026-12-21",
                owner_type="personal",
                owner_user_id=2,
            )
            # Same-account refund (debit + credit same account 1234) MUST NOT be marked self_transfer!
            r_buy = process_email_message(
                db, settings,
                sender="alerts@hdfcbank.net",
                subject="Card Spend",
                body="Rs. 3,333.00 spent on HDFC Credit Card XX1234 at RefundShop on 2026-12-22.",
                received_at="2026-12-22",
                owner_type="personal",
                owner_user_id=1,
            )
            r_ref = process_email_message(
                db, settings,
                sender="alerts@hdfcbank.net",
                subject="Refund Alert",
                body="Rs. 3,333.00 refunded and credited to HDFC Credit Card XX1234 on 2026-12-22.",
                received_at="2026-12-22",
                owner_type="personal",
                owner_user_id=1,
            )
            # One-sided transfer mentioning Joint Household account name (9012)
            r_joint_move = process_email_message(
                db, settings,
                sender="alerts@icicibank.com",
                subject="Transfer Alert",
                body="Rs. 8,000.00 debited from A/c XX4421 to Joint Household on 2026-12-23.",
                received_at="2026-12-23",
                owner_type="personal",
                owner_user_id=1,
            )

            with db.read() as conn:
                td_row = conn.execute("SELECT category_type, transfer_pair_id FROM transactions WHERE id = ?", (r_deb["transaction_id"],)).fetchone()
                tc_row = conn.execute("SELECT category_type, transfer_pair_id FROM transactions WHERE id = ?", (r_cred["transaction_id"],)).fetchone()
                tb_row = conn.execute("SELECT category_type, transfer_pair_id FROM transactions WHERE id = ?", (r_buy["transaction_id"],)).fetchone()
                tr_row = conn.execute("SELECT category_type, transfer_pair_id FROM transactions WHERE id = ?", (r_ref["transaction_id"],)).fetchone()
                tj_row = conn.execute("SELECT category_type FROM transactions WHERE id = ?", (r_joint_move["transaction_id"],)).fetchone()

            self.assertEqual(td_row["category_type"], "self_transfer")
            self.assertEqual(tc_row["category_type"], "self_transfer")
            self.assertEqual(td_row["transfer_pair_id"], r_cred["transaction_id"])
            self.assertEqual(tc_row["transfer_pair_id"], r_deb["transaction_id"])
            # Same-account refund untouched (generic credit, NOT forced to income)
            self.assertEqual(tb_row["category_type"], "expense")
            self.assertEqual(tr_row["category_type"], "credit")
            # One-sided joint account move detected via counterparty
            self.assertEqual(tj_row["category_type"], "self_transfer")
            # Re-running reconcile is idempotent
            self.assertEqual(reconcile_internal_transfers(db), [])
            db.close()

    def test_emails_before_start_date_are_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            settings.openrouter_api_key = ""
            settings.email_start_date = "2026-12-01"
            db = Database(settings.db_path)
            seed_demo_data(db, settings)
            r_old = process_email_message(
                db, settings,
                sender="alerts@hdfcbank.net",
                subject="Old Debit",
                body="Rs. 500.00 debited from A/c XX1234 at OldShop on 2026-11-30.",
                received_at="2026-11-30",
                owner_type="personal",
                owner_user_id=1,
            )
            self.assertEqual(r_old["status"], "skipped")
            self.assertIn("before_start_date", r_old["reason"])
            r_ok = process_email_message(
                db, settings,
                sender="alerts@hdfcbank.net",
                subject="Dec Debit",
                body="Rs. 500.00 debited from A/c XX1234 at DecShop on 2026-12-01.",
                received_at="2026-12-01",
                owner_type="personal",
                owner_user_id=1,
            )
            self.assertEqual(r_ok["status"], "parsed_txn")
            db.close()

    def test_credit_card_payment_not_counted_twice(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            settings.openrouter_api_key = ""
            db = Database(settings.db_path)
            seed_demo_data(db, settings)
            with db.write() as conn:
                u1 = conn.execute("SELECT id FROM users WHERE username = 'user1'").fetchone()["id"]
                bank_id = conn.execute("SELECT id FROM accounts WHERE identifier = '4421'").fetchone()["id"]
                cc_id = conn.execute("SELECT id FROM accounts WHERE identifier = '1234'").fetchone()["id"]
                # Exact real-world duplicate: bank debit marked 'expense' + card ack marked 'debit' 'bill_payment'
                b_tid = conn.execute(
                    "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                    "category_type, category, merchant, description, dedup_hash, is_shared, split_mode, home_share_pct, "
                    "source, parse_method, created_at, updated_at) "
                    "VALUES (?, ?, '2026-12-29', 15000.0, 'INR', 'debit', 'expense', 'Rent & Home', "
                    "'SBI Cards and Payme', 'INR 15000.00 was debited from your A/c no. XX4421.', 'h-bank-15000', "
                    "0, 'joint_covered', 100.0, 'email', 'regex', '2026-12-29T00:00:00Z', '2026-12-29T00:00:00Z')",
                    (bank_id, u1),
                ).lastrowid
                c_tid = conn.execute(
                    "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                    "category_type, category, merchant, description, dedup_hash, is_shared, split_mode, home_share_pct, "
                    "source, parse_method, created_at, updated_at) "
                    "VALUES (?, ?, '2026-12-29', 15000.0, 'INR', 'debit', 'bill_payment', 'Credit Card Payment', "
                    "'SBI Card', 'Payment success acknowledgment', 'h-card-15000', "
                    "0, 'joint_covered', 100.0, 'email', 'regex', '2026-12-29T00:00:00Z', '2026-12-29T00:00:00Z')",
                    (cc_id, u1),
                ).lastrowid

            pairs = reconcile_internal_transfers(db)
            self.assertTrue(any(p["transfer_kind"] == "card_payment" and p["amount"] == 15000.0 for p in pairs))
            with db.read() as conn:
                b_row = conn.execute("SELECT direction, category_type, transfer_kind, transfer_pair_id FROM transactions WHERE id = ?", (b_tid,)).fetchone()
                c_row = conn.execute("SELECT direction, category_type, transfer_kind, transfer_pair_id FROM transactions WHERE id = ?", (c_tid,)).fetchone()
            self.assertEqual((b_row["direction"], b_row["category_type"], b_row["transfer_kind"]), ("debit", "bill_payment", "card_payment"))
            self.assertEqual((c_row["direction"], c_row["category_type"], c_row["transfer_kind"]), ("credit", "self_transfer", "card_payment"))
            self.assertEqual(b_row["transfer_pair_id"], c_tid)
            self.assertEqual(c_row["transfer_pair_id"], b_tid)
            db.close()

    def test_monthly_cc_settlement_reminders_on_3rd_and_16th(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            settings.daily_alert_hour = 0
            db = Database(settings.db_path)
            seed_demo_data(db, settings)
            with patch("hearthledger.billing.deliver_user_alert", return_value="sent"):
                # Non-reminder day (e.g. 10th) -> sends nothing
                self.assertEqual(run_monthly_cc_settlement_reminders(db, settings, force=False, today_str="2027-01-10"), [])
                # 3rd of month -> sends once per user with their own cards only
                r3 = run_monthly_cc_settlement_reminders(db, settings, force=False, today_str="2027-01-03")
                self.assertEqual(len(r3), 2)
                # Calling again same day (3rd) -> deduped!
                self.assertEqual(run_monthly_cc_settlement_reminders(db, settings, force=False, today_str="2027-01-03"), [])
                # 16th of month -> sends again
                r16 = run_monthly_cc_settlement_reminders(db, settings, force=False, today_str="2027-01-16")
                self.assertEqual(len(r16), 2)
            # Privacy check: User 1's reminder lists Card A, NOT Card B
            u1_r = next(x for x in r3 if x["user"] == "User 1")
            self.assertTrue(any("Card A" in c for c in u1_r["cards"]))
            self.assertFalse(any("Card B" in c for c in u1_r["cards"]))
            db.close()

    def test_card_payment_health_colors_green_amber_red(self):
        from hearthledger.analytics import get_dashboard_summary

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            db = Database(settings.db_path)
            seed_demo_data(db, settings)
            with db.write() as conn:
                u1 = conn.execute("SELECT id FROM users WHERE username = 'user1'").fetchone()["id"]
                u2 = conn.execute("SELECT id FROM users WHERE username = 'user2'").fetchone()["id"]
                cc1 = conn.execute("SELECT id FROM accounts WHERE identifier = '1234'").fetchone()["id"]
                cc2 = conn.execute("SELECT id FROM accounts WHERE identifier = '2345'").fetchone()["id"]
                # Card A paid 5 days ago -> green (demo bill_payment is 1 day ago!)
                old_date = (date.today() - timedelta(days=25)).isoformat()
                conn.execute("DELETE FROM bill_payments WHERE bill_id IN (SELECT id FROM bills WHERE account_id = ?)", (cc2,))
                conn.execute(
                    "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                    "category_type, category, merchant, dedup_hash, is_shared, split_mode, home_share_pct, "
                    "source, parse_method, created_at, updated_at) "
                    "VALUES (?, ?, ?, 5000, 'INR', 'credit', 'self_transfer', 'Card Payment Received', 'Pay', 'hp-red', 0, 'joint_covered', 100, 'demo', 'manual', ?, ?)",
                    (cc2, u2, old_date, old_date, old_date),
                )
                conn.execute("UPDATE transactions SET transfer_kind = 'card_payment' WHERE dedup_hash = 'hp-red'")
                conn.execute(
                    "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                    "category_type, category, merchant, dedup_hash, is_shared, split_mode, home_share_pct, "
                    "source, parse_method, created_at, updated_at) "
                    "VALUES (?, ?, ?, 5000, 'INR', 'debit', 'bill_payment', 'Bill Payment', 'Pay', 'hp-green', 0, 'joint_covered', 100, 'demo', 'manual', ?, ?)",
                    (cc1, u1, (date.today() - timedelta(days=5)).isoformat(), old_date, old_date),
                )
            d1 = get_dashboard_summary(db, u1)
            d2 = get_dashboard_summary(db, u2)
            a1 = next(a for a in d1["accounts"] if a["identifier"] == "1234")
            a2 = next(a for a in d2["accounts"] if a["identifier"] == "2345")
            self.assertEqual(a1["payment_health"], "green")
            self.assertEqual(a2["payment_health"], "red")
            db.close()

    def test_autopay_txn_clears_bill_even_when_bill_arrives_later(self):
        from hearthledger.billing import match_all_pending_bills

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            settings.openrouter_api_key = ""
            db = Database(settings.db_path)
            seed_demo_data(db, settings)
            with db.write() as conn:
                u1 = conn.execute("SELECT id FROM users WHERE username = 'user1'").fetchone()["id"]
                bank_id = conn.execute("SELECT id FROM accounts WHERE identifier = '4421'").fetchone()["id"]
                conn.execute(
                    "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                    "category_type, category, merchant, description, dedup_hash, is_shared, split_mode, home_share_pct, "
                    "source, parse_method, created_at, updated_at) "
                    "VALUES (?, ?, '2026-12-04', 10.97, 'INR', 'debit', 'expense', 'Subscriptions', "
                    "'Google Cloud', 'Auto Pay e-mandate payment for Google Cloud via Axis Bank card', 'ap-gc', "
                    "0, 'joint_covered', 100.0, 'email', 'regex', '2026-12-04T00:00:00Z', '2026-12-04T00:00:00Z')",
                    (bank_id, u1),
                )
                bid = conn.execute(
                    "INSERT INTO bills(account_id, biller_name, bill_type, total_amount_due, paid_amount, currency, "
                    "due_date, assigned_to_user_id, is_shared, status, source, parse_method, dedup_hash, created_at, updated_at) "
                    "VALUES (?, 'Google Clouds', 'subscription', 10.97, 0.0, 'INR', '2026-12-04', ?, 0, 'pending', "
                    "'email', 'llm', 'bill-gc', '2026-12-05T00:00:00Z', '2026-12-05T00:00:00Z')",
                    (bank_id, u1),
                ).lastrowid
            matched = match_all_pending_bills(db, settings)
            self.assertTrue(any(m["bill_id"] == bid and m["status"] == "paid" for m in matched))
            db.close()

    def test_source_account_debits_do_not_auto_match_scheduled_bill(self):
        from hearthledger.billing import match_all_pending_bills

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            settings.openrouter_api_key = ""
            db = Database(settings.db_path)
            seed_demo_data(db, settings)
            with db.write() as conn:
                u1 = conn.execute("SELECT id FROM users WHERE username = 'user1'").fetchone()["id"]
                bank_id = conn.execute("SELECT id FROM accounts WHERE identifier = '4421'").fetchone()["id"]
                # Unrelated expense debits from bank account 4421
                for i, (merch, amt, desc) in enumerate([
                    ("Amazon India", 22753.0, "INR 22753.00 was debited from your A/c no. XX4421."),
                    ("BLINKIT", 372.0, "INR 372.00 was debited from your A/c no. XX4421."),
                    ("ACME LLP", 4691.68, "INR 4691.68 was debited from Axis Bank A/c no. XX4421."),
                ]):
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, description, dedup_hash, is_shared, split_mode, "
                        "home_share_pct, source, parse_method, created_at, updated_at) "
                        "VALUES (?, ?, '2026-12-04', ?, 'INR', 'debit', 'expense', 'Shopping', "
                        "?, ?, ?, 0, 'joint_covered', 100.0, 'email', 'regex', '2026-12-04T00:00:00Z', '2026-12-04T00:00:00Z')",
                        (bank_id, u1, amt, merch, desc, f"src-acct-{i}"),
                    )
                bid = conn.execute(
                    "INSERT INTO bills(account_id, biller_name, bill_type, account_identifier, total_amount_due, paid_amount, currency, "
                    "due_date, assigned_to_user_id, is_shared, status, source, parse_method, dedup_hash, created_at, updated_at) "
                    "VALUES (?, 'Axis Bank Ltd.', 'other', '4421', 40000.0, 0.0, 'INR', '2027-01-03', ?, 0, 'pending', "
                    "'email', 'llm', 'bill-axis-4421', '2027-01-02T00:00:00Z', '2027-01-02T00:00:00Z')",
                    (bank_id, u1),
                ).lastrowid
                # Unrelated spend on card 3171 should not match a subscription bill on card 3171 either
                conn.execute(
                    "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                    "category_type, category, merchant, description, dedup_hash, is_shared, split_mode, "
                    "home_share_pct, source, parse_method, created_at, updated_at) "
                    "VALUES (?, ?, '2027-01-02', 500.0, 'INR', 'debit', 'expense', 'Dining', "
                    "'Coffee Shop', 'Spent on card XX3171 at Coffee Shop', 'card-coffee', "
                    "0, 'joint_covered', 100.0, 'email', 'regex', '2027-01-02T00:00:00Z', '2027-01-02T00:00:00Z')",
                    (bank_id, u1),
                )
                sub_bid = conn.execute(
                    "INSERT INTO bills(account_id, biller_name, bill_type, account_identifier, total_amount_due, paid_amount, currency, "
                    "due_date, assigned_to_user_id, is_shared, status, source, parse_method, dedup_hash, created_at, updated_at) "
                    "VALUES (?, 'Google Clouds', 'subscription', '3171', 17.88, 0.0, 'INR', '2027-01-03', ?, 0, 'pending', "
                    "'email', 'llm', 'bill-gc-3171', '2027-01-02T00:00:00Z', '2027-01-02T00:00:00Z')",
                    (bank_id, u1),
                ).lastrowid

            matched = match_all_pending_bills(db, settings)
            matched_bill_ids = {m["bill_id"] for m in matched}
            self.assertNotIn(bid, matched_bill_ids)
            self.assertNotIn(sub_bid, matched_bill_ids)
            with db.read() as conn:
                b1 = conn.execute("SELECT status, paid_amount FROM bills WHERE id = ?", (bid,)).fetchone()
                b2 = conn.execute("SELECT status, paid_amount FROM bills WHERE id = ?", (sub_bid,)).fetchone()
                self.assertEqual(b1["status"], "pending")
                self.assertEqual(b1["paid_amount"], 0.0)
                self.assertEqual(b2["status"], "pending")
                self.assertEqual(b2["paid_amount"], 0.0)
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
        myntra_month = myntra["txn_date"][:7]
        _, dash_before = self._req("GET", f"/api/dashboard?month={myntra_month}", token=u2_tok)
        st_ok, _ = self._req("POST", f"/api/transactions/{myntra['id']}/share", {"is_shared": True, "home_share_pct": 100}, token=u1_tok)
        self.assertEqual(st_ok, 200)
        _, dash_after = self._req("GET", f"/api/dashboard?month={myntra_month}", token=u2_tok)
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

        # Manual Mark Transfer / Settlement / Not Transfer respects privacy & adjusts Month-End balance
        st_t_deny, _ = self._req("POST", f"/api/transactions/{myntra['id']}/category-type", {"category_type": "self_transfer"}, token=u2_tok)
        self.assertEqual(st_t_deny, 404)
        st_t_ok, t_res = self._req("POST", f"/api/transactions/{myntra['id']}/category-type", {"category_type": "self_transfer"}, token=u1_tok)
        self.assertEqual(st_t_ok, 200)
        self.assertEqual(t_res["category_type"], "self_transfer")
        self._req("POST", f"/api/transactions/{myntra['id']}/category-type", {"category_type": "expense"}, token=u1_tok)

        # User 2 settles ₹820 owed to User 1 (from Blinkit 3120 vs Swiggy 1480 => diff = 820)
        _, dash_pre_settle = self._req("GET", "/api/dashboard", token=u2_tok)
        self.assertTrue(dash_pre_settle["home"]["settlement"])
        owed_amt = dash_pre_settle["home"]["settlement"][0]["amount"]
        _, u2_accts = self._req("GET", "/api/accounts", token=u2_tok)
        u2_bank = next(a for a in u2_accts["accounts"] if a["identifier"] == "7788")
        _, settle_txn = self._req(
            "POST",
            "/api/transactions",
            {"account_id": u2_bank["id"], "amount": owed_amt, "txn_date": date.today().isoformat(), "direction": "debit", "category_type": "expense", "merchant": "Partner Transfer"},
            token=u2_tok,
        )
        st_s_ok, s_res = self._req(
            "POST",
            f"/api/transactions/{settle_txn['id']}/category-type",
            {"category_type": "settlement", "settlement_to_user_id": u1_login["user"]["id"]},
            token=u2_tok,
        )
        self.assertEqual(st_s_ok, 200)
        self.assertEqual(s_res["category_type"], "settlement")
        _, dash_post_settle = self._req("GET", "/api/dashboard", token=u2_tok)
        self.assertEqual(dash_post_settle["home"]["settlement"], [])
        self.assertAlmostEqual(dash_post_settle["home"]["settlements_total"], owed_amt, places=2)
        # Settlement must NOT inflate spends!
        self.assertAlmostEqual(
            dash_post_settle["home"]["total_expenses"],
            dash_pre_settle["home"]["total_expenses"],
            places=2,
        )

        # Transaction Story ("Buy TV for parents"): debit 145k, credit 75k (brother), credit 75k (dad)
        _, u1_accts_s = self._req("GET", "/api/accounts", token=u1_tok)
        u1_bank = next(a for a in u1_accts_s["accounts"] if a["identifier"] == "4421")
        _, dash_pre_story = self._req("GET", "/api/dashboard", token=u1_tok)
        _, tv_deb = self._req(
            "POST", "/api/transactions",
            {"account_id": u1_bank["id"], "amount": 145000, "txn_date": date.today().isoformat(), "direction": "debit", "category_type": "expense", "merchant": "Croma TV"},
            token=u1_tok,
        )
        _, bro_cred = self._req(
            "POST", "/api/transactions",
            {"account_id": u1_bank["id"], "amount": 75000, "txn_date": date.today().isoformat(), "direction": "credit", "category_type": "income", "merchant": "Brother"},
            token=u1_tok,
        )
        _, dad_cred = self._req(
            "POST", "/api/transactions",
            {"account_id": u1_bank["id"], "amount": 75000, "txn_date": date.today().isoformat(), "direction": "credit", "category_type": "income", "merchant": "Dad"},
            token=u1_tok,
        )
        st_story, story_res = self._req(
            "POST", "/api/stories",
            {"title": "Buy TV for parents", "notes": "TV purchase + reimbursements", "exclude_from_totals": True, "is_shared": False},
            token=u1_tok,
        )
        self.assertEqual(st_story, 201)
        sid = story_res["id"]
        self._req("POST", f"/api/stories/{sid}/transactions", {"transaction_id": tv_deb["id"], "note": "TV purchase"}, token=u1_tok)
        self._req("POST", f"/api/stories/{sid}/transactions", {"transaction_id": bro_cred["id"], "note": "From brother"}, token=u1_tok)
        self._req("POST", f"/api/stories/{sid}/transactions", {"transaction_id": dad_cred["id"], "note": "From dad"}, token=u1_tok)

        _, stories_u1 = self._req("GET", "/api/stories", token=u1_tok)
        tv_story = next(s for s in stories_u1["stories"] if s["id"] == sid)
        self.assertEqual(tv_story["total_debit"], 145000.0)
        self.assertEqual(tv_story["total_credit"], 150000.0)
        self.assertEqual(tv_story["net"], 5000.0)
        # Private story hidden from User 2
        _, stories_u2 = self._req("GET", "/api/stories", token=u2_tok)
        self.assertNotIn(sid, {s["id"] for s in stories_u2["stories"]})
        # Explicitly marked exclude_from_totals=True -> excluded from monthly personal spends & income totals!
        _, dash_post_story = self._req("GET", "/api/dashboard", token=u1_tok)
        self.assertAlmostEqual(dash_post_story["personal"]["spends"], dash_pre_story["personal"]["spends"], places=2)
        self.assertAlmostEqual(dash_post_story["personal"]["income"], dash_pre_story["personal"]["income"], places=2)

        # Mark an expense as Refunded -> record stays visible, amount removed from spends!
        _, ref_txn = self._req(
            "POST", "/api/transactions",
            {"account_id": u1_bank["id"], "amount": 12000, "txn_date": date.today().isoformat(), "direction": "debit", "category_type": "expense", "merchant": "Example Store"},
            token=u1_tok,
        )
        _, dash_with_amz = self._req("GET", "/api/dashboard", token=u1_tok)
        self.assertAlmostEqual(dash_with_amz["personal"]["spends"] - dash_post_story["personal"]["spends"], 12000.0, places=2)
        st_ref, ref_res = self._req("POST", f"/api/transactions/{ref_txn['id']}/category-type", {"category_type": "refunded"}, token=u1_tok)
        self.assertEqual(st_ref, 200)
        self.assertEqual(ref_res["category_type"], "refunded")
        _, dash_after_ref = self._req("GET", "/api/dashboard", token=u1_tok)
        self.assertAlmostEqual(dash_after_ref["personal"]["spends"], dash_post_story["personal"]["spends"], places=2)
        _, amz_list = self._req("GET", "/api/transactions?q=Example+Store", token=u1_tok)
        self.assertTrue(any(t["id"] == ref_txn["id"] and t["category_type"] == "refunded" for t in amz_list["transactions"]))

        # Exact-amount home share split (Sample Store ₹6,000.00 -> ₹2,500.00 Home)
        _, dash_pre_store = self._req("GET", "/api/dashboard", token=u2_tok)
        _, store_txn = self._req(
            "POST", "/api/transactions",
            {"account_id": u1_bank["id"], "amount": 6000.00, "txn_date": date.today().isoformat(), "direction": "debit", "category_type": "expense", "merchant": "Sample Store"},
            token=u1_tok,
        )
        st_sp, sp_res = self._req(
            "POST", f"/api/transactions/{store_txn['id']}/share",
            {"is_shared": True, "split_mode": "custom", "home_share_amount": 2500.00},
            token=u1_tok,
        )
        self.assertEqual(st_sp, 200)
        self.assertEqual(sp_res["home_share_amount"], 2500.00)
        _, dash_post_store = self._req("GET", "/api/dashboard", token=u2_tok)
        self.assertAlmostEqual(
            dash_post_store["home"]["total_expenses"] - dash_pre_store["home"]["total_expenses"],
            2500.00,
            places=2,
        )

        # Manual Mark Paid requires both positive amount and date, and turns card green immediately
        st_mp_bad, _ = self._req(
            "POST", f"/api/accounts/{card_a['id']}/mark-paid",
            {"paid_date": date.today().isoformat(), "amount": 0},
            token=u1_tok,
        )
        self.assertEqual(st_mp_bad, 400)
        st_mp, _ = self._req(
            "POST", f"/api/accounts/{card_a['id']}/mark-paid",
            {"paid_date": date.today().isoformat(), "amount": 12500.0},
            token=u1_tok,
        )
        self.assertEqual(st_mp, 201)
        _, dash_after_mp = self._req("GET", "/api/dashboard", token=u1_tok)
        cc_after = next(a for a in dash_after_mp["accounts"] if a["id"] == card_a["id"])
        self.assertEqual(cc_after["payment_health"], "green")
        self.assertEqual(cc_after["days_since_payment"], 0)

        # Mark a cross-transfer as Borrowed -> excluded from spends & income, tracked in borrowed_total
        _, br_txn = self._req(
            "POST", "/api/transactions",
            {"account_id": u1_bank["id"], "amount": 5000.0, "txn_date": date.today().isoformat(), "direction": "debit", "category_type": "expense", "merchant": "Friend Loan"},
            token=u1_tok,
        )
        st_br, br_res = self._req("POST", f"/api/transactions/{br_txn['id']}/category-type", {"category_type": "borrowed"}, token=u1_tok)
        self.assertEqual(st_br, 200)
        self.assertEqual(br_res["category_type"], "borrowed")
        _, dash_br = self._req("GET", "/api/dashboard", token=u1_tok)
        self.assertAlmostEqual(dash_br["personal"]["spends"], dash_after_mp["personal"]["spends"], places=2)
        self.assertGreaterEqual(dash_br["home"]["borrowed_total"], 5000.0)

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

        # Admin email-logs multi-term search & user_email filtering
        with self.db.write() as conn:
            mb1 = conn.execute(
                "INSERT INTO mailboxes(label, owner_type, owner_user_id, imap_host, imap_user, folder, created_at) "
                "VALUES ('U1 Bank', 'personal', 1, 'imap.example.com', 'u1@example.com', 'bank', '2027-01-01T00:00:00Z')"
            ).lastrowid
            mb2 = conn.execute(
                "INSERT INTO mailboxes(label, owner_type, owner_user_id, imap_host, imap_user, folder, created_at) "
                "VALUES ('U2 Bank', 'personal', 2, 'imap.example.com', 'u2@example.com', 'bank', '2027-01-01T00:00:00Z')"
            ).lastrowid
            conn.execute(
                "INSERT INTO email_logs(mailbox_id, message_id, sender, subject, body_preview, raw_body, received_at, status, parse_method, llm_tokens, created_at) "
                "VALUES (?, '<log-f-1@test>', 'alerts@axis.bank.in', 'Axis Debit Alert', 'Rs 450 debited', 'Rs 450 debited Ref DEEPREF777', '2027-01-01T10:00:00+05:30', 'parsed_txn', 'llm', 120, '2027-01-01T04:30:00Z')",
                (mb1,),
            )
            conn.execute(
                "INSERT INTO email_logs(mailbox_id, message_id, sender, subject, body_preview, raw_body, received_at, status, parse_method, llm_tokens, created_at) "
                "VALUES (?, '<log-f-2@test>', 'alerts@hdfc.com', 'HDFC OTP', 'Your OTP is 1234', 'Your OTP is 1234', '2027-01-01T10:05:00+05:30', 'skipped', 'regex', 0, '2027-01-01T04:35:00Z')",
                (mb2,),
            )
        st_q, q_res = self._req("GET", "/api/email-logs?q=axis%20DEEPREF777", token=u1_tok)
        self.assertEqual(st_q, 200)
        self.assertEqual(q_res["total_matched"], 1)
        self.assertEqual(q_res["logs"][0]["subject"], "Axis Debit Alert")
        self.assertEqual(q_res["logs"][0]["mailbox_user"], "u1@example.com")
        _, ue_res = self._req("GET", "/api/email-logs?user_email=u2@example.com", token=u1_tok)
        self.assertEqual(ue_res["total_matched"], 1)
        self.assertEqual(ue_res["logs"][0]["subject"], "HDFC OTP")
        _, s_res = self._req("GET", "/api/email-logs?status=skipped&parse_method=regex", token=u1_tok)
        self.assertEqual(s_res["total_matched"], 1)
        self.assertEqual(s_res["logs"][0]["subject"], "HDFC OTP")
        _, empty_res = self._req("GET", "/api/email-logs?q=axis%20OTP", token=u1_tok)
        self.assertEqual(empty_res["total_matched"], 0)
        self.assertEqual(empty_res["logs"], [])

        # RBAC: non-admin member (user2) is blocked from Sync & Settings API routes (403)
        for method, route in [
            ("GET", "/api/mailboxes"),
            ("GET", "/api/email-logs"),
            ("GET", "/api/regex-rules"),
            ("GET", "/api/settings/llm"),
            ("GET", "/api/admin/logs"),
            ("POST", "/api/sync"),
            ("POST", "/api/settings/llm"),
            ("POST", "/api/profile/notifications"),
        ]:
            st_deny, _ = self._req(method, route, {} if method == "POST" else None, token=u2_tok)
            self.assertEqual(st_deny, 403, f"Expected 403 for member on {method} {route}")

        # Admin can manage another user's alert settings & view all users' mailboxes
        u2_id_check = next(u["id"] for u in self._req("GET", "/api/users", token=u1_tok)[1]["users"] if u["username"] == "user2")
        st_n, _ = self._req(
            "POST",
            "/api/profile/notifications",
            {"user_id": u2_id_check, "telegram_chat_id": "999888777", "default_split_mode": "split_50_50"},
            token=u1_tok,
        )
        self.assertEqual(st_n, 200)
        u2_as_admin = next(u for u in self._req("GET", "/api/users", token=u1_tok)[1]["users"] if u["username"] == "user2")
        self.assertEqual(u2_as_admin["telegram_chat_id"], "999888777")
        # Admin creates & views a personal mailbox belonging to user2
        st_m2, m2_res = self._req(
            "POST",
            "/api/mailboxes",
            {"label": "User2 MB", "imap_user": "u2@example.com", "folder": "bank", "owner_type": "personal", "owner_user_id": u2_id_check},
            token=u1_tok,
        )
        self.assertEqual(st_m2, 201)
        all_mbs = self._req("GET", "/api/mailboxes", token=u1_tok)[1]["mailboxes"]
        self.assertTrue(any(m["id"] == m2_res["id"] for m in all_mbs))

        # PWA assets served cleanly
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/") as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn(b"HomeLedger", resp.read())

        # --- Google Maps Timeline correlation + strict cross-user privacy ---
        _, u1_txns_pre = self._req("GET", "/api/transactions?scope=personal", token=u1_tok)
        self.assertTrue(len(u1_txns_pre["transactions"]) >= 1)
        target_txn = next(
            t for t in u1_txns_pre["transactions"]
            if t["category_type"] == "expense" and t["direction"] == "debit"
        )
        # Give target_txn a known explicit time and mark it Home/shared so User 2 can view the txn
        with self.db.write() as conn:
            conn.execute(
                "UPDATE transactions SET txn_date = '2026-12-20', txn_time = '14:15', is_shared = 1 WHERE id = ?",
                (target_txn["id"],),
            )
        android_payload = {
            "semanticSegments": [
                {
                    "startTime": "2026-12-20T14:00:00+05:30",
                    "endTime": "2026-12-20T15:00:00+05:30",
                    "visit": {
                        "probability": 0.92,
                        "topCandidate": {
                            "placeId": "ChIJTESTMALL",
                            "semanticType": "UNKNOWN",
                            "placeLocation": {"latLng": "12.9352°, 77.6245°"},
                        },
                    },
                }
            ]
        }
        st_tl, tl_res = self._req(
            "POST",
            "/api/timeline/import",
            {"data": android_payload, "correlate": True, "window_minutes": 45, "use_start_date_cutoff": True},
            token=u1_tok,
        )
        self.assertEqual(st_tl, 200)
        self.assertEqual(tl_res["inserted"], 1)
        self.assertTrue(tl_res["correlation"]["exact"] >= 1)

        # User 1 sees the matched location and spend summary
        _, u1_after = self._req("GET", "/api/transactions?scope=home", token=u1_tok)
        u1_match = next(t for t in u1_after["transactions"] if t["id"] == target_txn["id"])
        self.assertAlmostEqual(u1_match["location_lat"], 12.9352, places=4)
        self.assertEqual(u1_match["location_match_type"], "exact")

        # User 2 sees the shared Home transaction, but NEVER User 1's location!
        _, u2_after = self._req("GET", "/api/transactions?scope=home", token=u2_tok)
        u2_match = next(t for t in u2_after["transactions"] if t["id"] == target_txn["id"])
        self.assertIsNone(u2_match["location_lat"])
        self.assertEqual(u2_match["location_label"], "")
        _, u2_sum = self._req("GET", "/api/timeline/summary?month=2026-12", token=u2_tok)
        self.assertEqual(u2_sum["places"], [])

        # Custom place label retroactively updates matched visits and transactions
        st_pl, pl_res = self._req(
            "POST",
            "/api/timeline/places",
            {"label": "Forum Mall", "lat": 12.9352, "lng": 77.6245, "radius_m": 200, "place_id": "ChIJTESTMALL"},
            token=u1_tok,
        )
        self.assertEqual(st_pl, 201)
        self.assertTrue(pl_res["place"]["relabeled_transactions"] >= 1)
        _, u1_sum = self._req("GET", "/api/timeline/summary?month=2026-12", token=u1_tok)
        self.assertTrue(any(p["label"] == "Forum Mall" for p in u1_sum["places"]))

        # Interactive map endpoint returns clustered pins for owner and empty for partner
        st_m1, m1 = self._req("GET", "/api/timeline/map?month=2026-12&scope=all", token=u1_tok)
        self.assertEqual(st_m1, 200)
        self.assertTrue(any(p["label"] == "Forum Mall" and len(p["transactions"]) >= 1 for p in m1["pins"]))
        self.assertTrue(m1["stats"]["matched_txns"] >= 1)
        _, m2 = self._req("GET", "/api/timeline/map?month=2026-12&scope=all", token=u2_tok)
        self.assertEqual(m2["pins"], [])

        # --- Transaction Notes + Splits (all 4 modes) ---
        st_note, note_res = self._req(
            "POST",
            f"/api/transactions/{target_txn['id']}/note",
            {"note": "Ordered with warranty card"},
            token=u1_tok,
        )
        self.assertEqual(st_note, 200)
        self.assertEqual(note_res["notes"], "Ordered with warranty card")
        _, q_note = self._req("GET", "/api/transactions?scope=all&q=warranty", token=u1_tok)
        self.assertTrue(any(t["id"] == target_txn["id"] for t in q_note["transactions"]))

        # Add split using shares (2 vs 1)
        users_list = self._req("GET", "/api/users", token=u1_tok)[1]["users"]
        u1_id = next(u["id"] for u in users_list if u["username"] == "user1")
        u2_id = next(u["id"] for u in users_list if u["username"] == "user2")
        st_sp, sp_res = self._req(
            "POST",
            f"/api/transactions/{target_txn['id']}/split",
            {
                "split_type": "shares",
                "paid_by_user_id": u1_id,
                "note": "2 shares / 1 share",
                "participants": [{"user_id": u1_id, "value": 2}, {"user_id": u2_id, "value": 1}],
            },
            token=u1_tok,
        )
        self.assertEqual(st_sp, 200)
        total_amt = float(target_txn["amount"])
        self.assertAlmostEqual(
            sum(p["owed_amount"] for p in sp_res["split"]["participants"]),
            total_amt,
            places=2,
        )
        st_ov, sp_ov = self._req("GET", "/api/splits?month=all", token=u2_tok)
        self.assertEqual(st_ov, 200)
        self.assertTrue(any(s["transaction_id"] == target_txn["id"] for s in sp_ov["splits"]))
        self.assertTrue(len(sp_ov["settle_lines"]) >= 1)

        # Unsettled split from 2026-12 carries over automatically into 2027-01
        _, sp_next = self._req("GET", "/api/splits?month=2027-01", token=u2_tok)
        carried = next((s for s in sp_next["splits"] if s["transaction_id"] == target_txn["id"]), None)
        self.assertIsNotNone(carried)
        self.assertTrue(carried["carried_over"])
        self.assertTrue(len(sp_next["settle_lines"]) >= 1)

        # Marking settled stops carry-over into future months and zeroes running balance
        st_settle, _ = self._req("POST", f"/api/transactions/{target_txn['id']}/split/settle", {"is_settled": True}, token=u1_tok)
        self.assertEqual(st_settle, 200)
        _, sp_next_settled = self._req("GET", "/api/splits?month=2027-01", token=u2_tok)
        self.assertFalse(any(s["transaction_id"] == target_txn["id"] for s in sp_next_settled["splits"]))
        self.assertEqual(sp_next_settled["settle_lines"], [])

        # Remove split keeps transaction intact
        st_del, _ = self._req("DELETE", f"/api/transactions/{target_txn['id']}/split", token=u1_tok)
        self.assertEqual(st_del, 200)
        _, sp_after = self._req("GET", "/api/splits?month=all", token=u1_tok)
        self.assertFalse(any(s["transaction_id"] == target_txn["id"] for s in sp_after["splits"]))

        # --- Stories default to exclude_from_totals=0 (record only), opt-in to exclude ---
        with self.db.write() as conn:
            u1_uid = conn.execute("SELECT id FROM users WHERE username = 'user1'").fetchone()["id"]
            inv_txn = conn.execute(
                "SELECT id FROM transactions WHERE owner_user_id = ? AND category_type = 'investment' AND txn_date LIKE '2026-12%' LIMIT 1",
                (u1_uid,),
            ).fetchone()
            if not inv_txn:
                acct_id = conn.execute("SELECT id FROM accounts WHERE owner_user_id = ? LIMIT 1", (u1_uid,)).fetchone()["id"]
                inv_id = conn.execute(
                    "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                    "category_type, category, merchant, dedup_hash, is_shared, split_mode, home_share_pct, "
                    "source, parse_method, created_at, updated_at) "
                    "VALUES (?, ?, '2026-12-15', 5000.0, 'INR', 'debit', 'investment', 'Investments', "
                    "'Test SIP', 'story-inv-test', 0, 'joint_covered', 100.0, 'manual', 'manual', '2026-12-15T00:00:00Z', '2026-12-15T00:00:00Z')",
                    (acct_id, u1_uid),
                ).lastrowid
            else:
                inv_id = inv_txn["id"]
        # Create via API with default (exclude_from_totals omitted -> False)
        _, rec_story = self._req("POST", "/api/stories", {"title": "Record Only Story"}, token=u1_tok)
        rec_sid = rec_story["id"]
        self._req("POST", f"/api/stories/{rec_sid}/transactions", {"transaction_id": inv_id}, token=u1_tok)
        self._req("POST", f"/api/stories/{rec_sid}/transactions", {"transaction_id": target_txn["id"]}, token=u1_tok)

        # Default: included in investments and map
        _, d_incl = self._req("GET", "/api/dashboard?month=2026-12", token=u1_tok)
        self.assertGreaterEqual(d_incl["personal"]["investments"], 5000.0)
        _, m_incl = self._req("GET", "/api/timeline/map?month=2026-12&scope=all", token=u1_tok)
        self.assertTrue(any(p["label"] == "Forum Mall" for p in m_incl["pins"]))

        # Toggle exclude_from_totals=True -> excluded from dashboard investments & map
        self._req("PUT", f"/api/stories/{rec_sid}", {"exclude_from_totals": True}, token=u1_tok)
        _, d_excl = self._req("GET", "/api/dashboard?month=2026-12", token=u1_tok)
        self.assertLess(d_excl["personal"]["investments"], d_incl["personal"]["investments"])
        _, m_excl = self._req("GET", "/api/timeline/map?month=2026-12&scope=all", token=u1_tok)
        self.assertFalse(any(p["label"] == "Forum Mall" for p in m_excl["pins"]))

        # Dashboard breakdown totals match dashboard summary cards exactly
        _, d_now = self._req("GET", "/api/dashboard?month=2026-12", token=u1_tok)
        for metric, expected in [
            ("home", d_now["home"]["total_expenses"]),
            ("personal_spends", d_now["personal"]["spends"]),
            ("investments", d_now["personal"]["investments"] + d_now["home"]["joint_investments"]),
            ("bills", d_now["bills"]["total_remaining"]),
        ]:
            st_bd, bd = self._req("GET", f"/api/dashboard/breakdown?metric={metric}&month=2026-12", token=u1_tok)
            self.assertEqual(st_bd, 200)
            self.assertAlmostEqual(bd["total"], expected, places=2)
        # Strict privacy: User 2 personal_spends breakdown never exposes User 1's private items
        _, u2_bd = self._req("GET", "/api/dashboard/breakdown?metric=personal_spends&month=2026-12", token=u2_tok)
        u1_bd = self._req("GET", "/api/dashboard/breakdown?metric=personal_spends&month=2026-12", token=u1_tok)[1]
        u1_priv_ids = {x["id"] for x in u1_bd["items"] if x["scope"] == "Personal"}
        self.assertTrue(u1_priv_ids.isdisjoint({x["id"] for x in u2_bd["items"]}))


class TestSplitsMath(unittest.TestCase):
    def test_all_four_split_types_and_rounding(self):
        from hearthledger.splits import compute_split_shares

        eq = compute_split_shares(100.01, "equal_50_50", [{"user_id": 1}, {"user_id": 2}])
        self.assertAlmostEqual(sum(x["owed_amount"] for x in eq), 100.01, places=2)
        self.assertEqual((eq[0]["owed_amount"], eq[1]["owed_amount"]), (50.01, 50.0))

        pct = compute_split_shares(1000.0, "custom_pct", [{"user_id": 1, "value": 70}, {"user_id": 2, "value": 30}])
        self.assertEqual((pct[0]["owed_amount"], pct[1]["owed_amount"]), (700.0, 300.0))

        exact = compute_split_shares(500.0, "exact_amount", [{"user_id": 1, "value": 125.5}, {"user_id": 2, "value": 374.5}])
        self.assertEqual((exact[0]["owed_amount"], exact[1]["owed_amount"]), (125.5, 374.5))

        sh = compute_split_shares(100.0, "shares", [{"user_id": 1, "value": 2}, {"user_id": 2, "value": 1}])
        self.assertAlmostEqual(sum(x["owed_amount"] for x in sh), 100.0, places=2)
        self.assertEqual((sh[0]["owed_amount"], sh[1]["owed_amount"]), (66.67, 33.33))

        with self.assertRaises(ValueError):
            compute_split_shares(100.0, "custom_pct", [{"user_id": 1, "value": 60}, {"user_id": 2, "value": 30}])
        with self.assertRaises(ValueError):
            compute_split_shares(100.0, "exact_amount", [{"user_id": 1, "value": 40}, {"user_id": 2, "value": 40}])


class TestTimelineAndTimeParser(unittest.TestCase):
    def test_parse_time_formats(self):
        from hearthledger.parser import parse_time

        self.assertEqual(parse_time("charged on 04-12-2026 at 03:47:36 IST"), "03:47")
        self.assertEqual(parse_time("spent Rs.500 at 07:24 PM on HDFC Card"), "19:24")
        self.assertEqual(parse_time("UPI debit 12:05am ref 123"), "00:05")
        self.assertEqual(parse_time("no time present here"), "")

    def test_learned_regex_upgrades_investment_merchant_and_ignores_generic_card_name(self):
        import json
        from hearthledger.parser import apply_single_learned_rule
        from hearthledger.transfers import is_internal_counterparty

        rule = {
            "id": 99,
            "name": "Axis Bank UPI Debit Alert",
            "kind": "transaction",
            "sender_pattern": "",
            "match_pattern": r"Amount\s*Debited:\s*INR\s*[0-9,]+(?:\.[0-9]{1,2})?",
            "patterns_json": json.dumps({
                "amount": r"Amount\s*Debited:\s*INR\s*([0-9,]+(?:\.[0-9]{1,2})?)",
                "merchant": r"UPI/P2M/\d+/([^\n]+)",
                "reference_id": r"UPI/P2M/(\d+)/",
            }),
            "fixed_fields_json": json.dumps({"category_type": "expense", "currency": "INR", "direction": "debit", "institution": "Axis Bank"}),
        }
        res = apply_single_learned_rule(
            rule,
            "alerts@axisbank.com",
            "INR 7000.00 was debited from your A/c no. XX1234.",
            "Amount Debited: INR 7000.00\nDate & Time: 30-12-26, 11:08:30 IST\nTransaction Info: UPI/P2M/123456789012/INDSTOCKS MF\n",
        )
        self.assertIsNotNone(res)
        self.assertEqual(res.transaction.category_type, "investment")
        self.assertEqual(res.transaction.category, "Investments")

        # Verify generic single-word card name ("Prime") doesn't flag a merchant shop as internal transfer
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "t.db")
            with db.write() as conn:
                src = conn.execute(
                    "INSERT INTO accounts(name, account_type, owner_type, identifier, currency, created_at) "
                    "VALUES ('Joint', 'bank', 'joint', '1111', 'INR', '2026-12-01T00:00:00Z')"
                ).lastrowid
                conn.execute(
                    "INSERT INTO accounts(name, account_type, owner_type, identifier, currency, created_at) "
                    "VALUES ('Prime', 'credit_card', 'joint', '2222', 'INR', '2026-12-01T00:00:00Z')"
                )
            hit, _ = is_internal_counterparty(db, src, "Prime cut kadugodi", "UPI debit")
            self.assertFalse(hit)
            db.close()

    def test_extract_android_ios_and_takeout_visits(self):
        from hearthledger.timeline import extract_visits_from_payload

        android = {
            "semanticSegments": [
                {
                    "startTime": "2026-12-10T10:00:00+05:30",
                    "endTime": "2026-12-10T11:30:00+05:30",
                    "visit": {
                        "probability": 0.9,
                        "topCandidate": {
                            "semanticType": "WORK",
                            "placeId": "ChIJ1",
                            "placeLocation": {"latLng": "12.9716°, 77.5946°"},
                        },
                    },
                }
            ]
        }
        ios = {
            "semanticSegments": [
                {
                    "startTime": "2026-12-11T09:00:00Z",
                    "endTime": "2026-12-11T10:00:00Z",
                    "visit": {
                        "probability": 0.85,
                        "topCandidate": {
                            "semanticType": "HOME",
                            "placeLocation": {"latLng": "geo:12.912300,77.641200"},
                        },
                    },
                }
            ]
        }
        takeout = {
            "timelineObjects": [
                {
                    "placeVisit": {
                        "location": {
                            "latitudeE7": 129352000,
                            "longitudeE7": 776245000,
                            "name": "Third Wave Coffee",
                            "placeId": "ChIJ3",
                        },
                        "duration": {
                            "startTimestamp": "2026-12-12T12:00:00Z",
                            "endTimestamp": "2026-12-12T13:00:00Z",
                        },
                        "visitConfidence": 88,
                    }
                }
            ]
        }
        va = extract_visits_from_payload(android)
        vi = extract_visits_from_payload(ios)
        vt = extract_visits_from_payload(takeout)
        self.assertEqual((len(va), va[0]["source"], va[0]["place_label"]), (1, "android_timeline", "Work"))
        self.assertEqual((len(vi), vi[0]["source"], vi[0]["place_label"]), (1, "ios_timeline", "Home"))
        self.assertEqual((len(vt), vt[0]["source"], vt[0]["place_label"]), (1, "takeout_semantic", "Third Wave Coffee"))

    def test_sync_mailbox_emits_logs(self):
        from unittest.mock import MagicMock, patch
        from hearthledger.imap_sync import sync_all_mailboxes, sync_mailbox

        with tempfile.TemporaryDirectory() as td:
            settings = _make_settings(Path(td))
            db = Database(settings.db_path)
            with self.assertLogs("hearthledger.imap_sync", level="INFO") as cm_empty:
                self.assertEqual(sync_all_mailboxes(db, settings), [])
            self.assertTrue(any("imap_sync_all count=0" in m for m in cm_empty.output))

            with db.write() as conn:
                mb_id = conn.execute(
                    "INSERT INTO mailboxes(label, owner_type, imap_host, imap_port, imap_user, password_value, "
                    "folder, subject_filter, filter_match, last_uid, enabled, created_at) "
                    "VALUES ('Test Inbox', 'joint', 'imap.example.com', 993, 'u@example.com', 'pw', "
                    "'INBOX', 'Alert', 'any', 10, 1, '2026-12-01T00:00:00Z')"
                ).lastrowid

            fake_imap = MagicMock()
            fake_imap.login.return_value = ("OK", [b"ok"])
            fake_imap.select.return_value = ("OK", [b"10"])
            # IMAP UID 11:* returns highest UID 10 when caught up
            fake_imap.uid.return_value = ("OK", [b"10"])
            with patch("hearthledger.imap_sync.imaplib.IMAP4_SSL", return_value=fake_imap):
                with self.assertLogs("hearthledger.imap_sync", level="INFO") as cm_zero:
                    res = sync_mailbox(db, settings, int(mb_id))
            self.assertTrue(res["ok"])
            self.assertTrue(any("imap_sync_start" in m for m in cm_zero.output))
            self.assertTrue(any("new_uids=0" in m for m in cm_zero.output))

            # UID 11 arrives but does not match subject filter -> logged as skipped/filter_mismatch
            raw_msg = (
                b"From: news@example.com\r\n"
                b"Subject: Weekly Newsletter\r\n"
                b"Date: Wed, 30 Dec 2026 10:00:00 +0530\r\n"
                b"Message-ID: <nl-1@example.com>\r\n\r\nHello world"
            )
            fake_imap.uid.side_effect = [
                ("OK", [b"11"]),
                ("OK", [(b"11 (RFC822)", raw_msg)]),
            ]
            with patch("hearthledger.imap_sync.imaplib.IMAP4_SSL", return_value=fake_imap):
                with self.assertLogs("hearthledger.imap_sync", level="INFO") as cm_filt:
                    res2 = sync_mailbox(db, settings, int(mb_id))
            self.assertEqual(res2["fetched"], 1)
            self.assertEqual(res2["skipped"], 1)
            self.assertTrue(any("reason=filter_mismatch" in m for m in cm_filt.output))
            self.assertTrue(any("imap_sync_done" in m and "skipped=1" in m for m in cm_filt.output))
            db.close()


class FewShotAndBalanceTests(unittest.TestCase):
    def _make_settings(self, tmpdir: str) -> Settings:
        return Settings(
            host="127.0.0.1",
            port=0,
            db_path=Path(tmpdir) / "test.db",
            secret_key="test-secret-key-xyz",
            default_currency="INR",
            session_ttl_days=7,
            cookie_secure=False,
            poll_interval_seconds=300,
            daily_alert_hour=9,
            reminder_check_interval_seconds=1800,
            enable_scheduler=False,
            openrouter_api_key="local",
            openrouter_model="local-qwen",
            openrouter_base_url="http://127.0.0.1:9/v1",
            openrouter_app_name="HearthLedger",
            ntfy_server_url="https://ntfy.sh",
            telegram_bot_token="",
            seed_demo_if_empty=False,
            default_home_split_mode="joint_covered",
            web_dir=Path(__file__).resolve().parent.parent / "web",
            email_start_date="2026-10-01",
        )

    def test_seeded_examples_normalized_and_sender_matched(self):
        from hearthledger.examples import (
            extract_sender_email,
            find_matching_examples,
            list_examples,
            validate_and_normalize_example_json,
        )

        with tempfile.TemporaryDirectory() as tmp:
            settings = self._make_settings(tmp)
            db = Database(settings.db_path)
            examples = list_examples(db)
            senders = {ex["sender_email"] for ex in examples}
            self.assertEqual(
                senders,
                {
                    "dbsbank@dbs.com",
                    "alerts@axis.bank.in",
                    "onlinesbicard@sbicard.com",
                    "paynet@billdesk.in",
                },
            )
            for ex in examples:
                parsed = validate_and_normalize_example_json(ex["expected_json"])
                self.assertIn(parsed["kind"], ("transaction", "bill"))
                if parsed["kind"] == "transaction":
                    self.assertIn(parsed["transaction"]["direction"], ("debit", "credit"))
                    self.assertIn(
                        parsed["transaction"]["category_type"],
                        ("expense", "income", "investment", "self_transfer", "bill_payment"),
                    )
                else:
                    self.assertGreater(parsed["bill"]["total_amount_due"], 0)
                    self.assertEqual(parsed["bill"]["bill_type"], "subscription")
                    self.assertIsNone(parsed["bill"]["minimum_amount_due"])

            self.assertEqual(extract_sender_email("DBS Bank <DBSBANK@DBS.COM>"), "dbsbank@dbs.com")
            matched = find_matching_examples(
                db, "DBS Bank <dbsbank@dbs.com>", "digibank alert – Funds transfer successful"
            )
            self.assertEqual(len(matched), 1)
            self.assertEqual(matched[0]["sender_email"], "dbsbank@dbs.com")

            axis_autopay = find_matching_examples(
                db,
                "Axis Bank Alerts <alerts@axis.bank.in>",
                "Upcoming autopay transaction on your Axis Bank Card",
            )
            self.assertEqual(axis_autopay[0]["subject_pattern"], "upcoming autopay")
            self.assertEqual(
                validate_and_normalize_example_json(axis_autopay[0]["expected_json"])["kind"],
                "bill",
            )
            axis_upi = find_matching_examples(
                db,
                "Axis Bank Alerts <alerts@axis.bank.in>",
                "Alert: UPI debit transaction",
            )
            self.assertEqual([e["subject_pattern"] for e in axis_upi], [""])

            # Verify common label mixup auto-normalization
            fixed = validate_and_normalize_example_json(
                {
                    "kind": "transaction",
                    "transaction": {
                        "txn_date": "2026-10-28",
                        "txn_time": "2026-10-28 15:52:00",
                        "amount": "3,394.41",
                        "direction": "bill_payment",
                        "category_type": "bill_payment",
                        "account_identifier": "XXXX3333",
                    },
                }
            )
            self.assertEqual(fixed["transaction"]["amount"], 3394.41)
            self.assertEqual(fixed["transaction"]["direction"], "debit")
            self.assertEqual(fixed["transaction"]["account_identifier"], "3333")
            self.assertEqual(fixed["transaction"]["txn_time"], "15:52")
            db.close()

    def test_balance_extraction_and_direction_correction_updates_account(self):
        from hearthledger.imap_sync import _correlate_balance_and_update_account
        from hearthledger.parser import ParsedTransaction, extract_available_balance

        body = (
            "Your funds transfer request for INR 418.00 from Account Number XXXXXXXX1111 "
            "has been completed on 31-Dec-2026 and the funds have been credited to the beneficiary account. "
            "The available balance in your account is INR 7258.00."
        )
        self.assertEqual(extract_available_balance(body), 7258.0)

        with tempfile.TemporaryDirectory() as tmp:
            settings = self._make_settings(tmp)
            db = Database(settings.db_path)
            with db.write() as conn:
                aid = conn.execute(
                    "INSERT INTO accounts(name, institution, account_type, owner_type, identifier, currency, current_balance, balance_updated_at, created_at) "
                    "VALUES ('DBS', 'DBS Bank', 'bank', 'joint', '1111', 'INR', 7676.0, '2026-12-30T10:00:00', '2026-12-01T00:00:00Z')"
                ).lastrowid
                acct = dict(conn.execute("SELECT * FROM accounts WHERE id = ?", (aid,)).fetchone())

            # Simulate wrong LLM direction='credit' on a 418 debit where balance dropped 7676 -> 7258
            txn = ParsedTransaction(
                txn_date="2026-12-31",
                amount=418.0,
                direction="credit",
                category_type="income",
                category="Income",
                merchant="Unknown",
                account_identifier="1111",
                available_balance=7258.0,
            )
            from hearthledger.timeline import parse_iso_timestamp
            ts_iso, ts_ep = parse_iso_timestamp("2026-12-31T12:20:00+05:30")
            info = _correlate_balance_and_update_account(db, acct, txn, ts_iso, ts_ep)
            self.assertTrue(info["direction_corrected"])
            self.assertTrue(info["balance_updated"])
            self.assertEqual(info["match_type"], "exact_debit_match")
            self.assertIn("7676.00 - 418.00 = 7258.00", info["reason"])
            self.assertEqual(txn.direction, "debit")
            self.assertEqual(txn.category_type, "expense")

            # Verify format_account_context injects the exact arithmetic hint for the LLM
            from hearthledger.examples import format_account_context
            acct["current_balance"] = 7676.0
            ctx = format_account_context(acct, email_amount=418.0, email_available_balance=7258.0)
            self.assertIn("7676.00 - 418.00 = 7258.00", ctx)
            self.assertIn("EXACT DEBIT MATCH", ctx)

            with db.read() as conn:
                updated = conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (aid,)).fetchone()
            self.assertEqual(updated["current_balance"], 7258.0)
            db.close()

    def test_out_of_order_same_day_reprocess_uses_email_header_timestamps(self):
        """Reproducing #1170 (14:50+08:00, 418, bal=7258) processed BEFORE #1169 (14:26+08:00, 138, bal=7676)."""
        from hearthledger.imap_sync import _correlate_balance_and_update_account, _resolve_txn_timestamp
        from hearthledger.parser import ParsedTransaction

        with tempfile.TemporaryDirectory() as tmp:
            settings = self._make_settings(tmp)
            db = Database(settings.db_path)
            with db.write() as conn:
                aid = conn.execute(
                    "INSERT INTO accounts(name, institution, account_type, owner_type, identifier, currency, created_at) "
                    "VALUES ('User1 DBS', 'DBS Bank', 'bank', 'joint', '1111', 'INR', '2026-12-01T00:00:00Z')"
                ).lastrowid
                acct = dict(conn.execute("SELECT * FROM accounts WHERE id = ?", (aid,)).fetchone())

            # 1) Process LATER txn (#1170) FIRST — no body time, so email Date header is used
            ts2, ep2, hhmm2, src2 = _resolve_txn_timestamp(
                "2026-12-31", "Your funds transfer for INR 418.00. Available balance INR 7258.00.",
                "2026-12-31T14:50:44+08:00",
            )
            self.assertEqual(src2, "email_header")
            txn2 = ParsedTransaction(
                txn_date="2026-12-31", txn_time=hhmm2, amount=418.0,
                direction="debit", category_type="expense", category="General",
                merchant="Unknown", account_identifier="1111", available_balance=7258.0,
            )
            info2 = _correlate_balance_and_update_account(db, acct, txn2, ts2, ep2)
            self.assertTrue(info2["balance_updated"])
            self.assertEqual(txn2.direction, "debit")
            with db.write() as conn:
                t2_id = conn.execute(
                    "INSERT INTO transactions(account_id, txn_date, txn_time, txn_ts, amount, currency, direction, "
                    "category_type, category, merchant, dedup_hash, available_balance, source, parse_method, created_at, updated_at) "
                    "VALUES (?, '2026-12-31', ?, ?, 418.0, 'INR', 'debit', 'expense', 'General', 'Unknown', 'h2', 7258.0, 'email', 'llm', '2026-12-31T00:00:00Z', '2026-12-31T00:00:00Z')",
                    (aid, hhmm2, ts2),
                ).lastrowid

            # 2) Process EARLIER txn (#1169) SECOND — MUST NOT compare against #1170's future balance 7258!
            ts1, ep1, hhmm1, src1 = _resolve_txn_timestamp(
                "2026-12-31", "Your funds transfer for INR 138.00. Available balance INR 7676.00.",
                "2026-12-31T14:26:33+08:00",
            )
            self.assertEqual(src1, "email_header")
            self.assertLess(ep1, ep2)
            txn1 = ParsedTransaction(
                txn_date="2026-12-31", txn_time=hhmm1, amount=138.0,
                direction="debit", category_type="expense", category="General",
                merchant="Unknown", account_identifier="1111", available_balance=7676.0,
            )
            info1 = _correlate_balance_and_update_account(db, acct, txn1, ts1, ep1)
            self.assertFalse(info1["direction_corrected"])
            self.assertFalse(info1["balance_updated"])  # older email must NOT overwrite newer balance!
            self.assertEqual(txn1.direction, "debit")
            self.assertEqual(txn1.category_type, "expense")
            with db.read() as conn:
                acct_after = conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (aid,)).fetchone()
                self.assertEqual(acct_after["current_balance"], 7258.0)

            # Save #1169's snapshot, then re-verify #1170 finds #1169 (7676) as preceding and proves exact debit match!
            with db.write() as conn:
                conn.execute(
                    "INSERT INTO transactions(account_id, txn_date, txn_time, txn_ts, amount, currency, direction, "
                    "category_type, category, merchant, dedup_hash, available_balance, source, parse_method, created_at, updated_at) "
                    "VALUES (?, '2026-12-31', ?, ?, 138.0, 'INR', 'debit', 'expense', 'General', 'Unknown', 'h1', 7676.0, 'email', 'llm', '2026-12-31T00:00:00Z', '2026-12-31T00:00:00Z')",
                    (aid, hhmm1, ts1),
                )
            txn2_retry = ParsedTransaction(
                txn_date="2026-12-31", txn_time=hhmm2, amount=418.0,
                direction="credit", category_type="income", category="Income",
                merchant="Unknown", account_identifier="1111", available_balance=7258.0,
            )
            info2_retry = _correlate_balance_and_update_account(db, acct, txn2_retry, ts2, ep2, exclude_txn_id=int(t2_id))
            self.assertEqual(info2_retry["match_type"], "exact_debit_match")
            self.assertTrue(info2_retry["direction_corrected"])
            self.assertEqual(txn2_retry.direction, "debit")
            db.close()

    def test_credit_and_card_payment_add_to_balance_and_limit_idempotently(self):
        from hearthledger.imap_sync import _correlate_balance_and_update_account
        from hearthledger.parser import ParsedTransaction
        from hearthledger.timeline import parse_iso_timestamp

        with tempfile.TemporaryDirectory() as tmp:
            settings = self._make_settings(tmp)
            db = Database(settings.db_path)
            with db.write() as conn:
                bank_id = conn.execute(
                    "INSERT INTO accounts(name, institution, account_type, owner_type, identifier, currency, current_balance, balance_updated_at, created_at) "
                    "VALUES ('Checking', 'Axis', 'bank', 'joint', '2222', 'INR', 5000.0, '2026-12-30T10:00:00+00:00', '2026-12-01T00:00:00Z')"
                ).lastrowid
                cc_id = conn.execute(
                    "INSERT INTO accounts(name, institution, account_type, owner_type, identifier, currency, current_balance, credit_limit, balance_updated_at, created_at) "
                    "VALUES ('SBI Card', 'SBI', 'credit_card', 'joint', '3333', 'INR', 20000.0, 50000.0, '2026-12-30T10:00:00+00:00', '2026-12-01T00:00:00Z')"
                ).lastrowid
                bank = dict(conn.execute("SELECT * FROM accounts WHERE id = ?", (bank_id,)).fetchone())
                cc = dict(conn.execute("SELECT * FROM accounts WHERE id = ?", (cc_id,)).fetchone())

            ts_iso, ts_ep = parse_iso_timestamp("2026-12-31T10:00:00+00:00")

            # 1) Bank credit without available_balance adds to balance: 5000 + 2500 = 7500
            credit_txn = ParsedTransaction(
                txn_date="2026-12-31", amount=2500.0, direction="credit", category_type="income", merchant="Refund"
            )
            info_b = _correlate_balance_and_update_account(db, bank, credit_txn, ts_iso, ts_ep)
            self.assertTrue(info_b["balance_updated"])
            self.assertEqual(info_b["applied_delta"], 2500.0)
            self.assertEqual(bank["current_balance"], 7500.0)

            # Reprocessing the same credit with old_balance_delta=2500 is idempotent (no double-add!)
            info_b2 = _correlate_balance_and_update_account(
                db, bank, credit_txn, ts_iso, ts_ep, old_balance_delta=2500.0
            )
            self.assertFalse(info_b2["balance_updated"])
            self.assertEqual(bank["current_balance"], 7500.0)

            # 2) Credit card bill payment (debit/bill_payment) ADDS back to available limit: 20000 + 15000 = 35000
            cc_pay = ParsedTransaction(
                txn_date="2026-12-31", amount=15000.0, direction="debit", category_type="bill_payment", merchant="SBI Card"
            )
            info_c = _correlate_balance_and_update_account(db, cc, cc_pay, ts_iso, ts_ep)
            self.assertTrue(info_c["balance_updated"])
            self.assertEqual(info_c["applied_delta"], 15000.0)
            self.assertEqual(cc["current_balance"], 35000.0)

            # 3) Credit card refund (credit) ADDS back to available limit: 35000 + 1000 = 36000
            cc_ref = ParsedTransaction(
                txn_date="2026-12-31", amount=1000.0, direction="credit", category_type="expense", merchant="Amazon Refund"
            )
            info_r = _correlate_balance_and_update_account(db, cc, cc_ref, ts_iso, ts_ep)
            self.assertEqual(info_r["applied_delta"], 1000.0)
            self.assertEqual(cc["current_balance"], 36000.0)

            # 4) Credit card spend (debit/expense) SUBTRACTS from available limit: 36000 - 3000 = 33000
            cc_spend = ParsedTransaction(
                txn_date="2026-12-31", amount=3000.0, direction="debit", category_type="expense", merchant="Swiggy"
            )
            info_s = _correlate_balance_and_update_account(db, cc, cc_spend, ts_iso, ts_ep)
            self.assertEqual(info_s["applied_delta"], -3000.0)
            self.assertEqual(cc["current_balance"], 33000.0)
            db.close()

    def test_llm_payload_includes_few_shot_and_balance_context(self):
        from hearthledger.examples import find_matching_examples
        from hearthledger.llm import parse_email_with_openrouter

        captured = {}

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {
                        "model": "local-qwen",
                        "usage": {"total_tokens": 120},
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "kind": "transaction",
                                            "transaction": {
                                                "txn_date": "2026-12-31",
                                                "txn_time": "12:20",
                                                "amount": 138.0,
                                                "currency": "INR",
                                                "direction": "debit",
                                                "category_type": "expense",
                                                "category": "General",
                                                "merchant": "Unknown",
                                                "description": "digibank alert",
                                                "account_identifier": "1111",
                                                "institution": "DBS Bank",
                                                "available_balance": 7120.0,
                                            },
                                        }
                                    )
                                }
                            }
                        ],
                    }
                ).encode("utf-8")

        def fake_urlopen(req, timeout=60):
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            return FakeResp()

        with tempfile.TemporaryDirectory() as tmp:
            settings = self._make_settings(tmp)
            db = Database(settings.db_path)
            ex = find_matching_examples(db, "DBS Bank <dbsbank@dbs.com>", "digibank alert – Funds transfer successful")
            with patch("hearthledger.llm.urllib.request.urlopen", side_effect=fake_urlopen):
                res = parse_email_with_openrouter(
                    "DBS Bank <dbsbank@dbs.com>",
                    "digibank alert – Funds transfer successful",
                    "Your funds transfer request for INR 138.00 from Account Number XXXXXXXX1111. Available balance INR 7120.00.",
                    settings,
                    few_shot_examples=ex,
                    account_context="Previous balance: INR 7258.00",
                )
            self.assertEqual(res.kind, "transaction")
            self.assertEqual(res.transaction.direction, "debit")
            self.assertEqual(res.transaction.available_balance, 7120.0)
            msgs = captured["payload"]["messages"]
            # system + (user, assistant) few-shot + final user
            self.assertEqual(len(msgs), 4)
            self.assertEqual(msgs[1]["role"], "user")
            self.assertEqual(msgs[2]["role"], "assistant")
            self.assertIn("Previous balance: INR 7258.00", msgs[3]["content"])
            db.close()

    def test_unmatched_sender_review_and_reprocess_api(self):
        from hearthledger.imap_sync import reprocess_email_log
        from hearthledger.parser import ParseResult, ParsedTransaction

        with tempfile.TemporaryDirectory() as tmp:
            settings = self._make_settings(tmp)
            db = Database(settings.db_path)
            server = create_server(db, settings)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"
            try:
                # Setup admin
                req = urllib.request.Request(
                    f"{base}/api/auth/setup",
                    data=json.dumps({"username": "admin", "password": "password123", "display_name": "Admin"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req) as resp:
                    token = json.loads(resp.read().decode())["token"]
                hdrs = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

                # Create bank account with balance
                req = urllib.request.Request(
                    f"{base}/api/accounts",
                    data=json.dumps(
                        {
                            "name": "DBS Checking",
                            "institution": "DBS Bank",
                            "account_type": "bank",
                            "owner_type": "personal",
                            "identifier": "1111",
                            "current_balance": 7676.0,
                        }
                    ).encode(),
                    headers=hdrs,
                    method="POST",
                )
                with urllib.request.urlopen(req) as resp:
                    aid = json.loads(resp.read().decode())["id"]

                # Simulate an unmatched sender email processed by LLM -> flagged needs_review=1
                fake_llm = ParseResult(
                    kind="transaction",
                    transaction=ParsedTransaction(
                        txn_date="2026-12-31",
                        txn_time="11:00",
                        amount=500.0,
                        currency="INR",
                        direction="credit",
                        category_type="income",
                        category="Income",
                        merchant="NewBank",
                        description="Alert",
                        account_identifier="1111",
                        institution="NewBank",
                    ),
                    parse_method="llm",
                    llm_model="local-qwen",
                    llm_tokens=50,
                )
                with patch("hearthledger.imap_sync.parse_email_with_openrouter", return_value=fake_llm), patch(
                    "hearthledger.imap_sync.synthesize_regex_rule_with_openrouter", return_value=(None, "local-qwen", 0)
                ):
                    req = urllib.request.Request(
                        f"{base}/api/ingest/email",
                        data=json.dumps(
                            {
                                "sender": "alerts@newbank.example",
                                "subject": "NewBank Transfer Notice",
                                "body": "Special transfer notice INR 500.00 ref NB999111 for A/c 1111.",
                                "received_at": "2026-12-31",
                            }
                        ).encode(),
                        headers=hdrs,
                        method="POST",
                    )
                    with urllib.request.urlopen(req) as resp:
                        ing = json.loads(resp.read().decode())
                    log_id = ing["email_log_id"]

                # Verify flagged needs_review on /api/transactions (moved out of email log UI)
                req = urllib.request.Request(f"{base}/api/transactions?needs_review=1&month=2026-12", headers=hdrs)
                with urllib.request.urlopen(req) as resp:
                    txns_data = json.loads(resp.read().decode())
                self.assertEqual(txns_data["needs_review_count"], 1)
                self.assertEqual(txns_data["transactions"][0]["email_log_id"], log_id)

                # Admin reviews, corrects to debit/expense, and saves as sender example
                corrected = {
                    "kind": "transaction",
                    "transaction": {
                        "txn_date": "2026-12-31",
                        "txn_time": "11:00",
                        "amount": 500.0,
                        "currency": "INR",
                        "direction": "debit",
                        "category_type": "expense",
                        "category": "General",
                        "merchant": "Vendor X",
                        "description": "NewBank Transfer Notice",
                        "reference_id": "NB999111",
                        "account_identifier": "1111",
                        "institution": "NewBank",
                        "available_balance": 7176.0,
                    },
                }
                req = urllib.request.Request(
                    f"{base}/api/email-logs/{log_id}/review",
                    data=json.dumps(
                        {
                            "expected_json": corrected,
                            "apply_to_ledger": True,
                            "save_as_example": True,
                            "example_name": "NewBank Example",
                        }
                    ).encode(),
                    headers=hdrs,
                    method="POST",
                )
                with urllib.request.urlopen(req) as resp:
                    rev = json.loads(resp.read().decode())
                self.assertTrue(rev["ok"])
                self.assertIsNotNone(rev["saved_example"])

                # Confirm account balance updated and example persisted
                with db.read() as conn:
                    acct_row = conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (aid,)).fetchone()
                    self.assertEqual(acct_row["current_balance"], 7176.0)
                    txn_row = conn.execute(
                        "SELECT direction, merchant FROM transactions WHERE raw_email_id = ?", (log_id,)
                    ).fetchone()
                    self.assertEqual(txn_row["direction"], "debit")
                    self.assertEqual(txn_row["merchant"], "Vendor X")

                # Reprocess via LLM endpoint updates transaction cleanly and matches saved example
                fixed_re = ParseResult(
                    kind="transaction",
                    transaction=ParsedTransaction(
                        txn_date="2026-12-31",
                        txn_time="11:05",
                        amount=500.0,
                        currency="INR",
                        direction="debit",
                        category_type="expense",
                        category="Shopping",
                        merchant="Vendor X Fixed",
                        description="Reprocessed",
                        reference_id="NB999111",
                        account_identifier="1111",
                        institution="NewBank",
                        available_balance=7176.0,
                    ),
                    parse_method="llm",
                    llm_model="local-qwen",
                    llm_tokens=70,
                )
                with patch("hearthledger.imap_sync.parse_email_with_openrouter", return_value=fixed_re):
                    req = urllib.request.Request(
                        f"{base}/api/email-logs/{log_id}/reprocess",
                        data=b"{}",
                        headers=hdrs,
                        method="POST",
                    )
                    with urllib.request.urlopen(req) as resp:
                        rep = json.loads(resp.read().decode())
                self.assertTrue(rep["ok"])
                self.assertEqual(rep["action"], "updated")
                self.assertEqual(rep["example_matched_id"], rev["saved_example"]["id"])
                self.assertFalse(rep["needs_review"])
            finally:
                server.shutdown()
                server.server_close()
                db.close()

    def test_txn_type_flip_direction_edit_review_and_admin_logs(self):
        import logging

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            settings = _make_settings(tmp)
            db = Database(settings.db_path)
            seed_demo_data(db, settings)
            server = create_server(db, settings)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            port = server.server_address[1]
            base = f"http://127.0.0.1:{port}"
            try:
                login_req = urllib.request.Request(
                    f"{base}/api/auth/login",
                    data=json.dumps({"username": "user1", "password": "demo1234"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(login_req) as resp:
                    tok = json.loads(resp.read().decode())["token"]
                hdrs = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
                with db.read() as conn:
                    acct = conn.execute("SELECT id FROM accounts WHERE owner_type = 'personal' ORDER BY id ASC LIMIT 1").fetchone()
                    with db.write() as wconn:
                        log_id = wconn.execute(
                            "INSERT INTO email_logs(message_id, sender, subject, status, needs_review, review_reason, created_at) "
                            "VALUES ('rev-txn-1', 'alerts@bank.test', 'Credit alert', 'parsed_txn', 1, 'no_few_shot_example', '2026-12-20T00:00:00Z')"
                        ).lastrowid
                        tid = wconn.execute(
                            "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                            "category_type, category, merchant, dedup_hash, raw_email_id, created_at, updated_at) "
                            "VALUES (?, 1, '2026-12-20', 500.0, 'INR', 'credit', 'income', 'Income', 'RefundCo', 'dh-rev-1', ?, '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z')",
                            (acct["id"], log_id),
                        ).lastrowid

                # Income (credit) -> Expense MUST flip direction to debit & set generic category
                req = urllib.request.Request(
                    f"{base}/api/transactions/{tid}/category-type",
                    data=json.dumps({"category_type": "expense"}).encode(),
                    headers=hdrs,
                    method="POST",
                )
                with urllib.request.urlopen(req) as resp:
                    res = json.loads(resp.read().decode())
                self.assertEqual(res["direction"], "debit")
                self.assertEqual(res["category_type"], "expense")
                self.assertEqual(res["category"], "General")

                # Expense (debit) -> generic Credit flips direction to credit (NOT income)
                req = urllib.request.Request(
                    f"{base}/api/transactions/{tid}/category-type",
                    data=json.dumps({"category_type": "credit"}).encode(),
                    headers=hdrs,
                    method="POST",
                )
                with urllib.request.urlopen(req) as resp:
                    res2 = json.loads(resp.read().decode())
                self.assertEqual(res2["direction"], "credit")
                self.assertEqual(res2["category_type"], "credit")
                self.assertEqual(res2["category"], "Credit")

                # Needs-review filter in /api/transactions returns this transaction
                req = urllib.request.Request(f"{base}/api/transactions?needs_review=1&month=2026-12", headers=hdrs)
                with urllib.request.urlopen(req) as resp:
                    txns_res = json.loads(resp.read().decode())
                self.assertEqual(txns_res["needs_review_count"], 1)
                self.assertEqual(txns_res["transactions"][0]["id"], tid)

                # PUT /api/transactions/{id} updates fields + explicit direction override + clears review
                req = urllib.request.Request(
                    f"{base}/api/transactions/{tid}",
                    data=json.dumps({
                        "direction": "debit",
                        "category_type": "self_transfer",
                        "amount": 500.0,
                        "txn_date": "2026-12-20",
                        "merchant": "Own Account",
                        "category": "Transfer",
                        "notes": "Verified",
                        "clear_review": True,
                    }).encode(),
                    headers=hdrs,
                    method="PUT",
                )
                with urllib.request.urlopen(req) as resp:
                    put_res = json.loads(resp.read().decode())
                self.assertEqual(put_res["direction"], "debit")
                self.assertEqual(put_res["category_type"], "self_transfer")
                with db.read() as conn:
                    lr = conn.execute("SELECT needs_review FROM email_logs WHERE id = ?", (log_id,)).fetchone()
                self.assertEqual(lr["needs_review"], 0)

                # Admin logs endpoint returns buffered log lines & respects cap/filter
                logging.getLogger("hearthledger.test_log").warning("admin-log-sentinel-xyz")
                req = urllib.request.Request(f"{base}/api/admin/logs?limit=500&level=WARNING&q=sentinel-xyz", headers=hdrs)
                with urllib.request.urlopen(req) as resp:
                    logs_res = json.loads(resp.read().decode())
                self.assertEqual(logs_res["capacity"], 500)
                self.assertTrue(any("admin-log-sentinel-xyz" in line for line in logs_res["lines"]))
            finally:
                server.shutdown()
                server.server_close()
                db.close()

    def test_nuextract3_prompt_format_disables_thinking_and_skips_regex_synth(self):
        from hearthledger.llm import (
            is_nuextract_model,
            parse_email_with_openrouter,
            synthesize_regex_rule_with_openrouter,
        )

        self.assertTrue(is_nuextract_model("NuExtract3"))
        self.assertTrue(is_nuextract_model("numind/NuExtract3-GGUF"))
        self.assertFalse(is_nuextract_model("google/gemini-2.5-flash-lite"))

        with tempfile.TemporaryDirectory() as td:
            settings = _make_settings(Path(td))
            settings.openrouter_model = "NuExtract3"
            settings.openrouter_api_key = "local"
            captured: dict = {}

            class FakeResp:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self):
                    return json.dumps({
                        "model": "NuExtract3",
                        "usage": {"total_tokens": 90},
                        "choices": [{
                            "message": {
                                "content": json.dumps({
                                    "kind": "transaction",
                                    "reason": None,
                                    "transaction": {
                                        "txn_date": "2026-12-25",
                                        "txn_time": "14:15",
                                        "amount": 420.5,
                                        "currency": "INR",
                                        "direction": "credit",
                                        "category_type": "credit",
                                        "category": "Credit",
                                        "merchant": "Amazon",
                                        "description": "Order refund",
                                        "reference_id": "REF42",
                                        "account_identifier": "4321",
                                        "institution": "HDFC",
                                        "available_balance": 12000.0,
                                    },
                                    "bill": None,
                                }),
                            }
                        }],
                    }).encode("utf-8")

            def fake_urlopen(req, timeout=60):
                captured["payload"] = json.loads(req.data.decode("utf-8"))
                return FakeResp()

            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                res = parse_email_with_openrouter(
                    "alerts@hdfcbank.net",
                    "Refund Alert",
                    "Rs. 420.50 refunded by Amazon to A/c 4321",
                    settings,
                    fallback_date="2026-12-25",
                    few_shot_examples=[{
                        "sample_email": "Rs. 100 refunded",
                        "expected_json": '{"kind":"transaction"}',
                        "processing_context": "Prev bal: 500",
                    }],
                )
            self.assertEqual(res.kind, "transaction")
            self.assertEqual(res.transaction.category_type, "credit")
            self.assertEqual(res.transaction.direction, "credit")
            self.assertEqual(captured["payload"]["chat_template_kwargs"], {"enable_thinking": False})
            msgs = captured["payload"]["messages"]
            self.assertIn("NuExtract", msgs[0]["content"])
            self.assertIn("# Template:", msgs[1]["content"])
            self.assertIn("# Examples:", msgs[1]["content"])
            self.assertIn("# Context:", msgs[1]["content"])

            # Regex synthesis is skipped for NuExtract3 (no HTTP call)
            with patch("urllib.request.urlopen", side_effect=AssertionError("Should not call LLM for regex synth")):
                rule, model_used, toks = synthesize_regex_rule_with_openrouter(
                    "alerts@hdfcbank.net", "Refund Alert", "body", res, settings, model_override="NuExtract3"
                )
            self.assertIsNone(rule)
            self.assertEqual(model_used, "NuExtract3")
            self.assertEqual(toks, 0)

    def test_header_full_timestamp_keeps_txn_date_and_time_consistent(self):
        # Delayed DBS email: body says 31-Dec-2026 (no clock time),
        # header Date is 2027-01-01T03:06:39+08:00 (2027-01-01 00:36:39 IST).
        # Full timestamp fallback MUST align txn_date & txn_time together.
        with tempfile.TemporaryDirectory() as td:
            settings = _make_settings(Path(td))
            settings.openrouter_api_key = ""
            settings.email_start_date = "2026-12-01"
            db = Database(settings.db_path)
            seed_demo_data(db, settings)
            with patch.dict("os.environ", {"TZ": "Asia/Kolkata"}):
                res = process_email_message(
                    db,
                    settings,
                    sender="DBS Bank <dbsbank@dbs.com>",
                    subject="digibank alert – Funds transfer successful",
                    body=(
                        "Your funds transfer request for INR 1530.00 from Account Number "
                        "XXXXXXXX1111 has been completed on 31-Dec-2026 and the funds have "
                        "been credited to the beneficiary account. The available balance in "
                        "your account is INR 6710.36."
                    ),
                    received_at="2027-01-01T03:06:39+08:00",
                    owner_type="personal",
                    owner_user_id=1,
                    use_llm_fallback=False,
                )
            self.assertEqual(res["status"], "parsed_txn")
            with db.read() as conn:
                row = conn.execute(
                    "SELECT txn_date, txn_time, txn_ts FROM transactions WHERE id = ?",
                    (res["transaction_id"],),
                ).fetchone()
            self.assertEqual(row["txn_date"], "2027-01-01")
            self.assertEqual(row["txn_time"], "00:36")
            self.assertEqual(row["txn_ts"], "2026-12-31T19:06:39+00:00")
            db.close()

    def test_bookkeeping_rules_budgets_anomalies_recurring_trends_csv_fy_fx(self):
        with tempfile.TemporaryDirectory() as td:
            settings = _make_settings(Path(td))
            db = Database(settings.db_path)
            seed_demo_data(db, settings)
            server = create_server(db, settings)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{server.server_address[1]}"
            try:
                login_req = urllib.request.Request(
                    f"{base}/api/auth/login",
                    data=json.dumps({"username": "user1", "password": "demo1234"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(login_req) as resp:
                    u1_tok = json.loads(resp.read().decode())["token"]
                hdrs = {"Authorization": f"Bearer {u1_tok}", "Content-Type": "application/json"}

                def req_json(method, path, payload=None):
                    r = urllib.request.Request(
                        f"{base}{path}",
                        data=json.dumps(payload).encode() if payload is not None else None,
                        headers=hdrs,
                        method=method,
                    )
                    with urllib.request.urlopen(r) as resp:
                        return json.loads(resp.read().decode())

                with db.read() as conn:
                    u1_acct = conn.execute("SELECT id FROM accounts WHERE owner_type='personal' AND owner_user_id=1 LIMIT 1").fetchone()["id"]
                with db.write() as conn:
                    # Balance gap + duplicate + recurring + tags
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, description, available_balance, tags, dedup_hash, created_at, updated_at) "
                        "VALUES (?, 1, '2026-12-01', 100.0, 'INR', 'debit', 'expense', 'General', 'Netflix', 'Autopay', 900.0, '80C', 'bk-1', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')",
                        (u1_acct,),
                    )
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, description, available_balance, dedup_hash, created_at, updated_at) "
                        "VALUES (?, 1, '2026-12-02', 200.0, 'INR', 'debit', 'expense', 'General', 'GapShop', 'desc', 500.0, 'bk-2', '2026-12-02T00:00:00Z', '2026-12-02T00:00:00Z')",
                        (u1_acct,),
                    )
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, description, dedup_hash, created_at, updated_at) "
                        "VALUES (?, 1, '2026-12-02', 200.0, 'INR', 'debit', 'expense', 'General', 'GapShop', 'dup', 'bk-3', '2026-12-02T00:00:00Z', '2026-12-02T00:00:00Z')",
                        (u1_acct,),
                    )
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, description, dedup_hash, created_at, updated_at) "
                        "VALUES (?, 1, '2026-11-01', 100.0, 'INR', 'debit', 'expense', 'Subscriptions', 'Netflix', 'Autopay', 'bk-4', '2026-11-01T00:00:00Z', '2026-11-01T00:00:00Z')",
                        (u1_acct,),
                    )

                # Merchant auto-rule retroactive
                mr = req_json("POST", "/api/merchant-rules", {
                    "pattern": "GapShop",
                    "category": "Shopping",
                    "apply_existing": True,
                })
                self.assertEqual(mr["rule"]["applied_count"], 2)

                # Anomalies (balance gap + duplicate)
                txns = req_json("GET", "/api/transactions?month=2026-12")
                self.assertGreaterEqual(txns["anomaly_count"], 2)
                gap_types = {a["type"] for x in txns["transactions"] for a in x.get("anomalies", [])}
                self.assertIn("balance_gap", gap_types)
                self.assertIn("duplicate", gap_types)

                # Budgets
                req_json("POST", "/api/budgets", {"scope": "personal", "category": "Shopping", "monthly_limit": 300.0})
                b_res = req_json("GET", "/api/budgets?month=2026-12")
                shop_b = next(b for b in b_res["budgets"] if b["category"] == "Shopping")
                self.assertEqual(shop_b["status"], "over")
                self.assertGreaterEqual(shop_b["spent"], 400.0)

                # Recurring detection
                rec = req_json("GET", "/api/recurring")
                self.assertTrue(any(i["merchant"] == "Netflix" for i in rec["items"]))

                # Trends start from 2027-01 (Dec 2026 excluded from trend series, still accessible directly)
                req_json("POST", "/api/account-snapshots", {"account_id": u1_acct, "month": "2027-01", "balance": 50000.0})
                tr_dec = req_json("GET", "/api/trends?month=2026-12&months=6")
                self.assertEqual(tr_dec["start_month"], "2027-01")
                self.assertEqual(tr_dec["series"], [])
                tr_jan = req_json("GET", "/api/trends?month=2027-03&months=6")
                self.assertEqual([s["month"] for s in tr_jan["series"]], ["2027-01", "2027-02", "2027-03"])
                self.assertEqual(tr_jan["series"][0]["net_worth"], 50000.0)

                # Trends scope filtering (home vs personal vs all) without double-counting shared personal expenses
                with db.write() as conn:
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, is_shared, home_share_pct, dedup_hash, created_at, updated_at) "
                        "VALUES (?, 1, '2027-02-10', 1000.0, 'INR', 'debit', 'expense', 'Groceries', 'SharedMart', 1, 100.0, 'tr-sh-1', '2027-02-10T00:00:00Z', '2027-02-10T00:00:00Z')",
                        (u1_acct,),
                    )
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, is_shared, home_share_pct, dedup_hash, created_at, updated_at) "
                        "VALUES (?, 1, '2027-02-11', 400.0, 'INR', 'debit', 'expense', 'Coffee', 'SoloCafe', 0, 0.0, 'tr-pr-1', '2027-02-11T00:00:00Z', '2027-02-11T00:00:00Z')",
                        (u1_acct,),
                    )
                t_all = [s for s in req_json("GET", "/api/trends?month=2027-02&months=6&scope=all")["series"] if s["month"] == "2027-02"][0]
                t_home = [s for s in req_json("GET", "/api/trends?month=2027-02&months=6&scope=home")["series"] if s["month"] == "2027-02"][0]
                t_pers = [s for s in req_json("GET", "/api/trends?month=2027-02&months=6&scope=personal")["series"] if s["month"] == "2027-02"][0]
                self.assertAlmostEqual(t_home["net_spend"], 1000.0, places=2)
                self.assertAlmostEqual(t_pers["net_spend"], 400.0, places=2)
                self.assertAlmostEqual(t_all["net_spend"], 1400.0, places=2)

                # Budget threshold alerts (40 / 60 / 80 / 95%) fire once per threshold & respect privacy
                from hearthledger.bookkeeping import check_budget_alerts

                b_trip = req_json("POST", "/api/budgets", {"scope": "personal", "category": "Travel", "monthly_limit": 1000.0})["budget"]
                with db.write() as conn:
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, dedup_hash, created_at, updated_at) "
                        "VALUES (?, 1, '2027-01-05', 450.0, 'INR', 'debit', 'expense', 'Travel', 'Uber', 'bga-1', '2027-01-05T00:00:00Z', '2027-01-05T00:00:00Z')",
                        (u1_acct,),
                    )
                with patch("hearthledger.bookkeeping.deliver_user_alert", return_value="sent") as mock_send:
                    s1 = check_budget_alerts(db, settings, month="2027-01")
                    self.assertEqual([(x["threshold"], x["user_id"]) for x in s1], [(40, 1)])
                    # Calling again sends nothing (dedup)
                    self.assertEqual(check_budget_alerts(db, settings, month="2027-01"), [])
                    # Jump straight from 45% -> 85%: sends ONLY 80% (not both 60% and 80%)
                    with db.write() as conn:
                        conn.execute(
                            "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                            "category_type, category, merchant, dedup_hash, created_at, updated_at) "
                            "VALUES (?, 1, '2027-01-06', 400.0, 'INR', 'debit', 'expense', 'Travel', 'Flight', 'bga-2', '2027-01-06T00:00:00Z', '2027-01-06T00:00:00Z')",
                            (u1_acct,),
                        )
                    s2 = check_budget_alerts(db, settings, month="2027-01")
                    self.assertEqual([(x["threshold"], x["user_id"]) for x in s2], [(80, 1)])
                    # Push to 96%: sends 95%
                    with db.write() as conn:
                        conn.execute(
                            "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                            "category_type, category, merchant, dedup_hash, created_at, updated_at) "
                            "VALUES (?, 1, '2027-01-07', 110.0, 'INR', 'debit', 'expense', 'Travel', 'Cab', 'bga-3', '2027-01-07T00:00:00Z', '2027-01-07T00:00:00Z')",
                            (u1_acct,),
                        )
                    s3 = check_budget_alerts(db, settings, month="2027-01")
                    self.assertEqual([(x["threshold"], x["user_id"]) for x in s3], [(95, 1)])
                    self.assertEqual(mock_send.call_count, 3)
                    self.assertTrue(all(x["budget_id"] == b_trip["id"] for x in s1 + s2 + s3))

                # Budget dropdown categories: includes defaults + own visible expense/budget categories, hides partner private
                u1_cats = set(req_json("GET", "/api/budgets?month=2027-01")["available_categories"])
                self.assertIn("Groceries", u1_cats)
                self.assertIn("Coffee", u1_cats)
                self.assertIn("Travel", u1_cats)
                login_u2 = urllib.request.Request(
                    f"{base}/api/auth/login",
                    data=json.dumps({"username": "user2", "password": "demo1234"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(login_u2) as resp:
                    u2_tok = json.loads(resp.read().decode())["token"]
                u2_b_req = urllib.request.Request(
                    f"{base}/api/budgets?month=2027-01",
                    headers={"Authorization": f"Bearer {u2_tok}"},
                )
                with urllib.request.urlopen(u2_b_req) as resp:
                    u2_cats = set(json.loads(resp.read().decode())["available_categories"])
                self.assertIn("Groceries", u2_cats)
                self.assertNotIn("Coffee", u2_cats)
                self.assertNotIn("Travel", u2_cats)

                # Multi-category combined budget aggregates spend across categories and supports edit by id
                multi = req_json(
                    "POST",
                    "/api/budgets",
                    {
                        "scope": "personal",
                        "categories": ["Groceries", "Coffee"],
                        "monthly_limit": 2000.0,
                    },
                )["budget"]
                self.assertEqual(multi["category"], "Groceries + Coffee")
                self.assertEqual(multi["categories"], ["Groceries", "Coffee"])
                feb_b = req_json("GET", "/api/budgets?month=2027-02")["budgets"]
                mb = next(b for b in feb_b if b["id"] == multi["id"])
                self.assertEqual(mb["spent"], 1400.0)
                self.assertEqual(mb["txn_count"], 2)
                self.assertEqual({t["category"] for t in mb["transactions"]}, {"Groceries", "Coffee"})
                updated = req_json(
                    "POST",
                    "/api/budgets",
                    {
                        "id": multi["id"],
                        "scope": "personal",
                        "category": "Food & Drink",
                        "categories": ["Coffee"],
                        "monthly_limit": 500.0,
                    },
                )["budget"]
                self.assertEqual(updated["category"], "Food & Drink")
                self.assertEqual(updated["categories"], ["Coffee"])
                feb_b2 = next(b for b in req_json("GET", "/api/budgets?month=2027-02")["budgets"] if b["id"] == multi["id"])
                self.assertEqual(feb_b2["spent"], 400.0)
                # User 2 cannot overwrite user 1's personal budget by id
                u2_hijack = urllib.request.Request(
                    f"{base}/api/budgets",
                    data=json.dumps({
                        "id": multi["id"],
                        "scope": "personal",
                        "categories": ["Coffee"],
                        "monthly_limit": 100.0,
                    }).encode(),
                    headers={"Authorization": f"Bearer {u2_tok}", "Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                    urllib.request.urlopen(u2_hijack)
                self.assertEqual(ctx_err.exception.code, 404)
                req_json("DELETE", f"/api/budgets/{multi['id']}")

                # INDmoney portfolio sync (IN + US with FX conversion; token never persisted)
                def fake_ind_get(url, token, timeout=20):
                    if "api.indstocks.com/portfolio/holdings" in url:
                        return {"status": "success", "data": [
                            {"security_id": "3045", "symbol": "SBIN", "isin": "INE062A01020", "total_qty": 10, "avg_price": 700.0},
                        ]}
                    if "api.indstocks.com/market/quotes/ltp" in url:
                        return {"status": "success", "data": {"NSE_3045": {"last_price": 800.0}}}
                    if "api.indmoney.com/global/v1/portfolio" in url:
                        return {"status": "success", "data": {"holdings": [
                            {"security_id": "116532", "symbol": "VTI", "quantity": 1.0, "avg_price": 250.0, "invested_amount": 250.0},
                        ], "has_more": False}}
                    if "api.indmoney.com/global/v1/market/quotes/ltp" in url:
                        return {"status": "success", "data": {"116532": {"last_price": 300.0}}}
                    raise AssertionError(f"Unexpected URL: {url}")

                with patch("hearthledger.indmoney._http_get_json", side_effect=fake_ind_get):
                    sync_res = req_json("POST", "/api/indmoney/sync", {
                        "access_token": "SECRET_ONE_TIME_TOKEN_999",
                        "include_in": True,
                        "include_us": True,
                    })
                self.assertTrue(sync_res["ok"])
                self.assertEqual(sync_res["in_result"]["count"], 1)
                self.assertEqual(sync_res["us_result"]["count"], 1)
                pf = req_json("GET", "/api/indmoney/portfolio")
                self.assertEqual(pf["count"], 2)
                self.assertAlmostEqual(pf["in_total"], 8000.0, places=2)
                self.assertAlmostEqual(pf["us_total_usd"], 300.0, places=2)
                # Default FX USD=84 -> 300 * 84 = 25200 INR
                self.assertAlmostEqual(pf["us_total_base"], 25200.0, places=2)
                self.assertAlmostEqual(pf["total_current"], 33200.0, places=2)
                # Ensure token is NEVER stored anywhere in app_settings or portfolio_holdings
                with db.read() as conn:
                    all_settings = str([dict(r) for r in conn.execute("SELECT * FROM app_settings").fetchall()])
                self.assertNotIn("SECRET_ONE_TIME_TOKEN_999", all_settings)

                # Mutual funds paste via LLM (keeps IN + US holdings untouched!)
                with patch(
                    "hearthledger.indmoney._call_llm_extract_mf",
                    return_value=(
                        {
                            "total_invested": 200000.0,
                            "total_current_value": 250000.0,
                            "holdings": [
                                {"name": "Parag Parikh Flexi Cap", "invested_amount": 200000.0, "current_value": 250000.0, "units": 2500.0, "avg_nav": 80.0, "current_nav": 100.0}
                            ],
                        },
                        "NuExtract3",
                        120,
                    ),
                ):
                    mf_res = req_json("POST", "/api/indmoney/import-text", {"text": "Parag Parikh Flexi Cap Inv 2L Cur 2.5L"})
                self.assertTrue(mf_res["ok"])
                self.assertEqual(mf_res["count"], 1)
                self.assertEqual(mf_res["portfolio"]["count"], 3)
                self.assertAlmostEqual(mf_res["portfolio"]["total_current"], 283200.0, places=2)

                # Indian stocks paste via LLM (current value only, no buy price -> P&L = 0)
                with patch(
                    "hearthledger.indmoney._call_llm_extract_mf",
                    return_value=(
                        {
                            "total_invested": None,
                            "total_current_value": 15000.0,
                            "holdings": [
                                {"name": "TCS", "invested_amount": None, "current_value": 15000.0, "units": 4.0, "avg_nav": None, "current_nav": 3750.0}
                            ],
                        },
                        "NuExtract3",
                        95,
                    ),
                ):
                    in_paste = req_json("POST", "/api/indmoney/import-text", {"source": "indstocks", "text": "TCS 4 qty 15000"})
                self.assertTrue(in_paste["ok"])
                self.assertEqual(in_paste["source"], "indstocks")
                self.assertEqual(in_paste["currency"], "INR")
                self.assertAlmostEqual(in_paste["total_current"], 15000.0, places=2)
                self.assertAlmostEqual(in_paste["total_invested"], 15000.0, places=2)

                # Hourly live market price refresh (Yahoo + MFAPI) without any access token
                def fake_public_get(url, timeout=12):
                    if "query1.finance.yahoo.com" in url and "TCS.NS" in url:
                        return {"chart": {"result": [{"meta": {"regularMarketPrice": 4000.0}}]}}
                    if "query1.finance.yahoo.com" in url and "VTI" in url:
                        return {"chart": {"result": [{"meta": {"regularMarketPrice": 320.0}}]}}
                    if "api.mfapi.in/mf/search" in url:
                        return [{"schemeCode": 122639, "schemeName": "Parag Parikh Flexi Cap Fund - Direct Plan - Growth"}]
                    if "api.mfapi.in/mf/122639/latest" in url:
                        return {"data": [{"date": "01-01-2027", "nav": "105.00"}]}
                    raise AssertionError(f"Unexpected market URL: {url}")

                with patch("hearthledger.indmoney._public_get_json", side_effect=fake_public_get):
                    rp = req_json("POST", "/api/indmoney/refresh-prices", {})
                self.assertEqual(rp["updated"], 3)
                # TCS: 4 * 4000 = 16000, VTI: 1 * 320 * 84 = 26880, PPFC: 2500 * 105 = 262500
                self.assertAlmostEqual(rp["portfolio"]["total_current"], 305380.0, places=2)

                # FY summary + tag
                fy = req_json("GET", "/api/fy-summary?fy=2026")
                self.assertEqual(fy["fy"], "2026-27")
                self.assertTrue(any(x["tag"] == "80C" for x in fy["by_tag"]))

                # FX rate update
                fx = req_json("POST", "/api/fx-rates", {"currency": "SGD", "rate_to_base": 64.5})
                self.assertEqual(fx["rate"]["rate_to_base"], 64.5)

                # Auto FX refresh via open.er-api.com (inverted) + Yahoo fallback
                def fake_fx_get(url, timeout=12):
                    if "open.er-api.com" in url:
                        return {"result": "success", "rates": {"USD": 0.0119, "SGD": 0.0158}}
                    if "query1.finance.yahoo.com" in url and "EURINR=X" in url:
                        return {"chart": {"result": [{"meta": {"regularMarketPrice": 91.5}}]}}
                    raise RuntimeError("not mocked")

                with patch("hearthledger.bookkeeping._fx_get_json", side_effect=fake_fx_get):
                    fx_ref = req_json("POST", "/api/fx-rates/refresh", {})
                self.assertTrue(fx_ref["ok"])
                self.assertAlmostEqual(fx_ref["updated"]["USD"], round(1.0 / 0.0119, 6), places=4)
                self.assertAlmostEqual(fx_ref["updated"]["EUR"], 91.5, places=2)
                self.assertIn("open.er-api.com", fx_ref["source"])
                self.assertIn("yahoo", fx_ref["source"])

                # CSV export
                csv_req = urllib.request.Request(f"{base}/api/export/transactions.csv?month=2026-12", headers={"Authorization": f"Bearer {u1_tok}"})
                with urllib.request.urlopen(csv_req) as resp:
                    csv_txt = resp.read().decode("utf-8")
                self.assertIn("GapShop", csv_txt)
                self.assertIn("80C", csv_txt)

                # Statement CSV preview + commit
                sample_csv = "Date,Description,Withdrawal,Deposit,Balance\n2026-12-02,GapShop,200.00,,500.00\n2026-12-05,ATM Cash,1500.00,,3000.00\n"
                prev = req_json("POST", "/api/statement/preview", {"account_id": u1_acct, "csv_text": sample_csv})
                self.assertEqual(prev["matched_count"], 1)
                self.assertEqual(prev["missing_count"], 1)
                missing = [r for r in prev["rows"] if r["status"] == "missing"]
                com = req_json("POST", "/api/statement/commit", {"account_id": u1_acct, "rows": missing})
                self.assertEqual(com["inserted"], 1)

                # Last-week-of-month Indian salary counts in the following month (no double-counting)
                jan_before = req_json("GET", "/api/dashboard?month=2027-01")["personal"]["income"]
                with db.write() as conn:
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, dedup_hash, created_at, updated_at) "
                        "VALUES (?, 1, '2026-12-28', 100000.0, 'INR', 'credit', 'income', 'Salary', 'Acme Salary', 'sal-dec-28', '2026-12-28T00:00:00Z', '2026-12-28T00:00:00Z')",
                        (u1_acct,),
                    )
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, dedup_hash, created_at, updated_at) "
                        "VALUES (?, 1, '2026-12-10', 20000.0, 'INR', 'credit', 'income', 'Bonus', 'Mid Dec Bonus', 'sal-dec-10', '2026-12-10T00:00:00Z', '2026-12-10T00:00:00Z')",
                        (u1_acct,),
                    )
                d_dec = req_json("GET", "/api/dashboard?month=2026-12")
                d_jan = req_json("GET", "/api/dashboard?month=2027-01")
                self.assertEqual(d_dec["income_window"], {"start": "2026-11-24", "end": "2026-12-24"})
                self.assertEqual(d_jan["income_window"], {"start": "2026-12-25", "end": "2027-01-24"})
                self.assertAlmostEqual(d_dec["personal"]["income"], 20000.0, places=2)
                self.assertAlmostEqual(d_jan["personal"]["income"] - jan_before, 100000.0, places=2)
            finally:
                server.shutdown()
                server.server_close()
                db.close()

    def test_deposits_fd_rd_math_crud_and_privacy(self):
        import threading
        import urllib.error
        import urllib.request
        from datetime import date
        from http.cookiejar import CookieJar
        from hearthledger.deposits import compute_deposit_valuation
        from hearthledger.server import create_server

        # Pure math checks: 1-year FD @ 8% quarterly compounding
        fd_val = compute_deposit_valuation(
            {
                "deposit_type": "fd",
                "principal": 100000.0,
                "interest_rate": 8.0,
                "compounding": "quarterly",
                "start_date": "2026-01-01",
                "maturity_date": "2027-01-01",
            },
            as_of=date(2026, 7, 2),
        )
        self.assertEqual(fd_val["status"], "active")
        self.assertAlmostEqual(fd_val["maturity_value"], 108243.22, places=1)
        self.assertGreater(fd_val["current_value"], 103900.0)
        self.assertLess(fd_val["current_value"], 104200.0)

        # RD math: 12 monthly installments of 5000 @ 7% quarterly
        rd_val = compute_deposit_valuation(
            {
                "deposit_type": "rd",
                "principal": 5000.0,
                "interest_rate": 7.0,
                "compounding": "quarterly",
                "start_date": "2026-01-01",
                "maturity_date": "2027-01-01",
            },
            as_of=date(2026, 6, 15),
        )
        self.assertEqual(rd_val["installments_total"], 12)
        self.assertEqual(rd_val["installments_paid"], 6)
        self.assertAlmostEqual(rd_val["invested_amount"], 30000.0, places=2)
        self.assertAlmostEqual(rd_val["total_principal"], 60000.0, places=2)
        self.assertGreater(rd_val["maturity_value"], 62000.0)
        self.assertGreater(rd_val["current_value"], 30000.0)

        # API CRUD + strict privacy isolation between user1 and user2
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._make_settings(tmp)
            db = Database(settings.db_path)
            from hearthledger.demo import seed_demo_data

            seed_demo_data(db, settings)
            server = create_server(db, settings)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                def make_client():
                    jar = CookieJar()
                    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

                    def req_json(method, path, payload=None):
                        data = json.dumps(payload).encode() if payload is not None else None
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{port}{path}",
                            data=data,
                            method=method,
                            headers={"Content-Type": "application/json"} if data is not None else {},
                        )
                        try:
                            with opener.open(req) as resp:
                                return resp.status, json.loads(resp.read().decode())
                        except urllib.error.HTTPError as e:
                            return e.code, json.loads(e.read().decode() or "{}")

                    return req_json

                u1 = make_client()
                u2 = make_client()
                self.assertEqual(u1("POST", "/api/auth/login", {"username": "user1", "password": "demo1234"})[0], 200)
                self.assertEqual(u2("POST", "/api/auth/login", {"username": "user2", "password": "demo1234"})[0], 200)

                # Invalid maturity_date <= start_date returns 400
                st, _ = u1("POST", "/api/deposits", {
                    "deposit_type": "fd",
                    "bank_name": "HDFC",
                    "principal": 50000,
                    "interest_rate": 7.0,
                    "start_date": "2027-01-01",
                    "maturity_date": "2026-12-01",
                })
                self.assertEqual(st, 400)

                # Create FD + RD for user1
                st, fd_res = u1("POST", "/api/deposits", {
                    "deposit_type": "fd",
                    "bank_name": "HDFC Bank",
                    "label": "Emergency FD",
                    "principal": 100000,
                    "interest_rate": 7.25,
                    "compounding": "quarterly",
                    "start_date": "2026-06-01",
                    "maturity_date": "2027-06-01",
                    "auto_renew": True,
                })
                self.assertEqual(st, 201)
                fd_id = fd_res["deposit"]["id"]

                st, rd_res = u1("POST", "/api/deposits", {
                    "deposit_type": "rd",
                    "bank_name": "SBI",
                    "principal": 5000,
                    "interest_rate": 6.8,
                    "compounding": "quarterly",
                    "start_date": "2026-09-01",
                    "maturity_date": "2027-09-01",
                })
                self.assertEqual(st, 201)
                rd_id = rd_res["deposit"]["id"]

                st, u1_list = u1("GET", "/api/deposits")
                self.assertEqual(st, 200)
                self.assertEqual(u1_list["count"], 2)
                self.assertEqual(u1_list["fd_count"], 1)
                self.assertEqual(u1_list["rd_count"], 1)
                self.assertGreater(u1_list["total_maturity_value"], u1_list["total_current"])

                # user2 cannot see, edit, or delete user1's deposits
                st, u2_list = u2("GET", "/api/deposits")
                self.assertEqual(st, 200)
                self.assertEqual(u2_list["count"], 0)
                self.assertEqual(u2("PUT", f"/api/deposits/{fd_id}", {"interest_rate": 9.0})[0], 404)
                self.assertEqual(u2("DELETE", f"/api/deposits/{fd_id}")[0], 404)

                # user1 updates FD & deletes RD
                st, upd = u1("PUT", f"/api/deposits/{fd_id}", {"interest_rate": 7.75, "bank_name": "HDFC Bank Ltd"})
                self.assertEqual(st, 200)
                self.assertEqual(upd["deposit"]["bank_name"], "HDFC Bank Ltd")
                self.assertAlmostEqual(upd["deposit"]["interest_rate"], 7.75, places=2)
                self.assertEqual(u1("DELETE", f"/api/deposits/{rd_id}")[0], 200)
                self.assertEqual(u1("GET", "/api/deposits")[1]["count"], 1)

                with db.read() as conn:
                    u1_acct = conn.execute(
                        "SELECT id FROM accounts WHERE owner_user_id = 1 AND owner_type = 'personal' LIMIT 1"
                    ).fetchone()["id"]

                # Manual New Entry with explicit timestamp persists txn_time and UTC txn_ts
                st_man, man_res = u1("POST", "/api/transactions", {
                    "account_id": u1_acct,
                    "amount": 120.0,
                    "txn_date": "2027-01-01",
                    "txn_time": "14:35",
                    "category_type": "expense",
                    "direction": "debit",
                    "merchant": "TimedEntry",
                })
                self.assertEqual(st_man, 201)
                with db.read() as conn:
                    man_row = conn.execute("SELECT txn_time, txn_ts FROM transactions WHERE id = ?", (man_res["id"],)).fetchone()
                self.assertEqual(man_row["txn_time"], "14:35")
                self.assertTrue(bool(man_row["txn_ts"]))
                self.assertEqual(u1("PUT", f"/api/transactions/{man_res['id']}", {"txn_time": "09:15"})[0], 200)
                with db.read() as conn:
                    upd_row = conn.execute("SELECT txn_time, txn_ts FROM transactions WHERE id = ?", (man_res["id"],)).fetchone()
                self.assertEqual(upd_row["txn_time"], "09:15")
                self.assertNotEqual(upd_row["txn_ts"], man_row["txn_ts"])

                # Transaction delete: cross-user 404, owner delete clears linked pointers
                with db.write() as conn:
                    t1 = conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, dedup_hash, created_at, updated_at) "
                        "VALUES (?, 1, '2027-01-01', 250.0, 'INR', 'debit', 'expense', 'Misc', 'DelTest', 'del-t1', '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')",
                        (u1_acct,),
                    ).lastrowid
                    t2 = conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, transfer_pair_id, dedup_hash, created_at, updated_at) "
                        "VALUES (?, 1, '2027-01-01', 250.0, 'INR', 'credit', 'self_transfer', 'Transfer', 'DelPair', ?, 'del-t2', '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')",
                        (u1_acct, t1),
                    ).lastrowid
                self.assertEqual(u2("DELETE", f"/api/transactions/{t1}")[0], 404)
                self.assertEqual(u1("DELETE", f"/api/transactions/{t1}")[0], 200)
                with db.read() as conn:
                    self.assertIsNone(conn.execute("SELECT id FROM transactions WHERE id = ?", (t1,)).fetchone())
                    self.assertIsNone(conn.execute("SELECT transfer_pair_id FROM transactions WHERE id = ?", (t2,)).fetchone()["transfer_pair_id"])

                # Portfolio holding edit (MF -> IN clears cached security_id), duplicate guard, and privacy
                with db.write() as conn:
                    hid1 = conn.execute(
                        "INSERT INTO portfolio_holdings(user_id, source, security_id, symbol, quantity, avg_price, "
                        "invested_amount, ltp, current_value, pnl, pnl_pct, currency, synced_at) "
                        "VALUES (1, 'mutual_funds', '122639', 'RELIANCE', 10, 2500, 25000, 2800, 28000, 3000, 12.0, 'INR', '2027-01-01T00:00:00Z')"
                    ).lastrowid
                    conn.execute(
                        "INSERT INTO portfolio_holdings(user_id, source, security_id, symbol, quantity, avg_price, "
                        "invested_amount, ltp, current_value, pnl, pnl_pct, currency, synced_at) "
                        "VALUES (1, 'indstocks', '', 'TCS', 2, 3500, 7000, 4000, 8000, 1000, 14.29, 'INR', '2027-01-01T00:00:00Z')"
                    )
                self.assertEqual(u2("PUT", f"/api/indmoney/holdings/{hid1}", {"source": "indstocks"})[0], 404)
                self.assertEqual(u2("DELETE", f"/api/indmoney/holdings/{hid1}")[0], 404)
                self.assertEqual(u1("PUT", f"/api/indmoney/holdings/{hid1}", {"source": "indstocks", "symbol": "TCS"})[0], 400)
                st_h, h_upd = u1("PUT", f"/api/indmoney/holdings/{hid1}", {"source": "indstocks", "current_value": 30000})
                self.assertEqual(st_h, 200)
                self.assertEqual(h_upd["holding"]["source"], "indstocks")
                self.assertEqual(h_upd["holding"]["security_id"], "")
                self.assertAlmostEqual(h_upd["holding"]["pnl"], 5000.0, places=2)
                self.assertAlmostEqual(h_upd["holding"]["pnl_pct"], 20.0, places=2)

                # US holding P&L converted to INR using current FX rate + daily portfolio history endpoint
                with db.write() as conn:
                    conn.execute(
                        "INSERT INTO fx_rates(currency, rate_to_base, updated_at) VALUES ('USD', 85.0, '2027-01-01T00:00:00Z') "
                        "ON CONFLICT(currency) DO UPDATE SET rate_to_base = 85.0"
                    )
                    conn.execute(
                        "INSERT INTO portfolio_holdings(user_id, source, security_id, symbol, quantity, avg_price, "
                        "invested_amount, ltp, current_value, pnl, pnl_pct, currency, synced_at) "
                        "VALUES (1, 'indmoney_us', 'NVDA', 'NVDA', 2, 100, 200, 120, 240, 40, 20.0, 'USD', '2027-01-01T00:00:00Z')"
                    )
                pf_inr = u1("GET", "/api/indmoney/portfolio")[1]
                nvda = [x for x in pf_inr["holdings"] if x["symbol"] == "NVDA"][0]
                self.assertAlmostEqual(nvda["current_value_base"], 20400.0, places=2)
                self.assertAlmostEqual(nvda["pnl_base"], 3400.0, places=2)
                st_hist, hist_u1 = u1("GET", "/api/indmoney/history?days=30")
                self.assertEqual(st_hist, 200)
                self.assertGreaterEqual(len(hist_u1["series"]), 1)
                self.assertEqual(hist_u1["series"][-1]["us_value"], 20400.0)
                # Strict privacy: user2 sees empty history
                self.assertEqual(u2("GET", "/api/indmoney/history?days=30")[1]["series"], [])

                # Crypto holding tracked in crypto_total & daily snapshot history
                with db.write() as conn:
                    conn.execute(
                        "INSERT INTO portfolio_holdings(user_id, source, security_id, symbol, quantity, avg_price, "
                        "invested_amount, ltp, current_value, pnl, pnl_pct, currency, synced_at) "
                        "VALUES (1, 'crypto', 'BTC-INR', 'BTC', 0.01, 4000000, 40000, 4600000, 46000, 6000, 15.0, 'INR', '2027-01-01T00:00:00Z')"
                    )
                pf_c = u1("GET", "/api/indmoney/portfolio")[1]
                self.assertAlmostEqual(pf_c["crypto_total"], 46000.0, places=2)
                hist_c = u1("GET", "/api/indmoney/history?days=30")[1]
                self.assertAlmostEqual(hist_c["series"][-1]["crypto_value"], 46000.0, places=2)

                self.assertEqual(u1("DELETE", f"/api/indmoney/holdings/{hid1}")[0], 200)
            finally:
                server.shutdown()
                server.server_close()
                db.close()

    def test_llm_is_default_extractor_with_regex_fallback(self):
        from unittest.mock import patch
        from hearthledger.imap_sync import process_email_message
        from hearthledger.parser import ParseResult, ParsedTransaction

        with tempfile.TemporaryDirectory() as tmp:
            settings = self._make_settings(tmp)
            db = Database(settings.db_path)
            from hearthledger.demo import seed_demo_data

            seed_demo_data(db, settings)
            try:
                fake_llm_txn = ParseResult(
                    kind="transaction",
                    parse_method="llm",
                    llm_model="NuExtract3",
                    llm_tokens=95,
                    transaction=ParsedTransaction(
                        txn_date="2027-01-01",
                        amount=500.0,
                        currency="INR",
                        direction="debit",
                        category_type="expense",
                        category="Food",
                        merchant="Cafe LLM",
                        description="Card spend",
                        account_identifier="4321",
                        institution="HDFC Bank",
                        parse_method="llm",
                    ),
                )
                # Even though this email matches built-in regex, default mode calls LLM FIRST
                with patch("hearthledger.imap_sync.parse_email_with_openrouter", return_value=fake_llm_txn) as mock_llm:
                    r1 = process_email_message(
                        db,
                        settings,
                        sender="alerts@hdfcbank.net",
                        subject="HDFC Bank Alert",
                        body="Rs. 500.00 spent on your HDFC Bank Card XX4321 at Cafe Regex on 01-01-2027.",
                        received_at="2027-01-01T10:00:00+05:30",
                        owner_type="personal",
                        owner_user_id=1,
                    )
                self.assertTrue(mock_llm.called)
                self.assertEqual(r1["parse_method"], "llm")
                self.assertEqual(r1["status"], "parsed_txn")

                # If LLM errors, gracefully falls back to regex and still saves the transaction
                with patch("hearthledger.imap_sync.parse_email_with_openrouter", side_effect=RuntimeError("conn refused")):
                    r2 = process_email_message(
                        db,
                        settings,
                        sender="alerts@hdfcbank.net",
                        subject="HDFC Bank Alert",
                        body="Rs. 750.00 debited from A/c XX4321 to UPI-Bakery on 01-01-2027.",
                        received_at="2027-01-01T11:00:00+05:30",
                        owner_type="personal",
                        owner_user_id=1,
                    )
                self.assertEqual(r2["parse_method"], "regex")
                self.assertEqual(r2["status"], "parsed_txn")

                # When llm_default_extractor is disabled, regex runs first without calling LLM
                db.set_setting("llm_default_extractor", "0")
                with patch("hearthledger.imap_sync.parse_email_with_openrouter") as mock_llm_off:
                    r3 = process_email_message(
                        db,
                        settings,
                        sender="alerts@hdfcbank.net",
                        subject="HDFC Bank Alert",
                        body="Rs. 320.00 debited from A/c XX4321 to UPI-TeaShop on 01-01-2027.",
                        received_at="2027-01-01T12:00:00+05:30",
                        owner_type="personal",
                        owner_user_id=1,
                    )
                self.assertFalse(mock_llm_off.called)
                self.assertEqual(r3["parse_method"], "regex")
            finally:
                db.close()

    def test_autopay_quiet_window_low_balance_and_min_due_guard(self):
        from datetime import date
        from hearthledger.billing import evaluate_autopay_bill, run_daily_bill_reminders
        from hearthledger.llm import _build_llm_bill_result

        with tempfile.TemporaryDirectory() as td:
            settings = self._make_settings(td)
            db = Database(settings.db_path)
            try:
                seed_demo_data(db, settings)
                with db.read() as conn:
                    u1 = conn.execute("SELECT id FROM users WHERE username = 'user1'").fetchone()["id"]
                with db.write() as conn:
                    bank_id = conn.execute("SELECT id FROM accounts WHERE identifier = '4421'").fetchone()["id"]
                    conn.execute("UPDATE accounts SET current_balance = 500.0 WHERE id = ?", (bank_id,))
                    ap_bid = conn.execute(
                        "INSERT INTO bills(account_id, biller_name, bill_type, account_identifier, total_amount_due, paid_amount, "
                        "currency, due_date, autopay_date, assigned_to_user_id, is_shared, status, source, parse_method, "
                        "dedup_hash, created_at, updated_at) "
                        "VALUES (?, 'Google Clouds', 'subscription', '3171', 17.88, 0.0, 'INR', '2027-01-03', '2027-01-03', "
                        "?, 0, 'pending', 'email', 'llm', 'ap-quiet-test', '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')",
                        (bank_id, u1),
                    ).lastrowid

                # Hidden on Jan 2, Jan 3, and Jan 4 (within 1 day after autopay_date)
                for iso in ("2027-01-02", "2027-01-03", "2027-01-04"):
                    ev = evaluate_autopay_bill(
                        {"status": "pending", "autopay_date": "2027-01-03", "total_amount_due": 17.88, "paid_amount": 0.0, "currency": "INR"},
                        500.0,
                        today=date.fromisoformat(iso),
                    )
                    self.assertFalse(ev["actionable"], msg=f"Should be hidden on {iso}")
                    self.assertEqual(ev["state"], "scheduled")
                    sent = run_daily_bill_reminders(db, settings, force=True, today_str=iso)
                    self.assertNotIn(ap_bid, {s["bill_id"] for s in sent})

                # Surfaces beyond 1 day after autopay_date (Jan 5)
                ev_overdue = evaluate_autopay_bill(
                    {"status": "pending", "autopay_date": "2027-01-03", "total_amount_due": 17.88, "paid_amount": 0.0, "currency": "INR"},
                    500.0,
                    today=date(2027, 1, 5),
                )
                self.assertTrue(ev_overdue["actionable"])
                self.assertEqual(ev_overdue["state"], "autopay_overdue")
                sent_overdue = run_daily_bill_reminders(db, settings, force=True, today_str="2027-01-05")
                self.assertIn(ap_bid, {s["bill_id"] for s in sent_overdue})

                # Surfaces immediately when account balance < autopay amount
                with db.write() as conn:
                    conn.execute("UPDATE accounts SET current_balance = 10.0 WHERE id = ?", (bank_id,))
                ev_low = evaluate_autopay_bill(
                    {"status": "pending", "autopay_date": "2027-01-03", "total_amount_due": 17.88, "paid_amount": 0.0, "currency": "INR"},
                    10.0,
                    today=date(2027, 1, 2),
                )
                self.assertTrue(ev_low["actionable"])
                self.assertEqual(ev_low["state"], "low_balance")
                sent_low = run_daily_bill_reminders(db, settings, force=True, today_str="2027-01-02")
                self.assertIn(ap_bid, {s["bill_id"] for s in sent_low})

                # Guardrail clears hallucinated minimum_amount_due from Max Limit and populates autopay_date
                parsed = _build_llm_bill_result(
                    {
                        "biller_name": "Google Clouds",
                        "bill_type": "subscription",
                        "account_identifier": "3171",
                        "total_amount_due": 17.88,
                        "minimum_amount_due": 17.88,
                        "currency": "INR",
                        "due_date": "2027-01-03",
                    },
                    subject="Upcoming autopay transaction on your Axis Bank Card",
                    clean_body="Transaction Amount: INR 17.88 To Be Debited By: 03-01-2027 Max Limit: INR 17.88",
                    settings=settings,
                    model_used="NuExtract3",
                    tokens=120,
                )
                self.assertEqual(parsed.kind, "bill")
                self.assertIsNone(parsed.bill.minimum_amount_due)
                self.assertEqual(parsed.bill.autopay_date, "2027-01-03")
            finally:
                db.close()

    def test_unseen_card_alias_detection_linking_and_privacy(self):
        import urllib.request
        from hearthledger.imap_sync import _resolve_account_for_email
        from hearthledger.server import create_server

        with tempfile.TemporaryDirectory() as td:
            settings = _make_settings(Path(td), port=0)
            db = Database(settings.db_path)
            server = create_server(db, settings)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                seed_demo_data(db, settings)
                base = f"http://127.0.0.1:{server.server_port}"

                def _api(method, path, payload=None, token=""):
                    headers = {"Content-Type": "application/json"}
                    if token:
                        headers["Authorization"] = f"Bearer {token}"
                    data = json.dumps(payload).encode("utf-8") if payload is not None else None
                    req = urllib.request.Request(f"{base}{path}", data=data, method=method, headers=headers)
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                u1_tok = _api("POST", "/api/auth/login", {"username": "user1", "password": "demo1234"})["token"]
                u2_tok = _api("POST", "/api/auth/login", {"username": "user2", "password": "demo1234"})["token"]
                with db.read() as conn:
                    u1_id = conn.execute("SELECT id FROM users WHERE username = 'user1'").fetchone()["id"]
                    u1_card = conn.execute("SELECT id FROM accounts WHERE identifier = '1234'").fetchone()["id"]
                    u2_card = conn.execute("SELECT id FROM accounts WHERE identifier = '2345'").fetchone()["id"]

                # Unseen card 3171 arrives for user1
                _resolve_account_for_email(
                    db, None, "3171", "Axis Bank", u1_id, "personal", "INR",
                    hint_account_type="credit_card", sample_merchant="Google Clouds", sample_subject="Upcoming autopay",
                )

                # User1 sees 3171; User2 does NOT
                u1_aliases = _api("GET", "/api/card-aliases", token=u1_tok)["card_aliases"]
                u2_aliases = _api("GET", "/api/card-aliases", token=u2_tok)["card_aliases"]
                hit = next(a for a in u1_aliases if a["identifier"] == "3171")
                self.assertIsNone(hit["account_id"])
                self.assertFalse(any(a["identifier"] == "3171" for a in u2_aliases))

                # User2 gets 404 trying to link User1's alias
                with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                    _api("POST", f"/api/card-aliases/{hit['id']}/link", {"account_id": u2_card}, token=u2_tok)
                self.assertEqual(ctx_err.exception.code, 404)

                # User1 cannot link to User2's private card
                with self.assertRaises(urllib.error.HTTPError) as ctx_err2:
                    _api("POST", f"/api/card-aliases/{hit['id']}/link", {"account_id": u2_card}, token=u1_tok)
                self.assertEqual(ctx_err2.exception.code, 404)

                # Insert a bill using unseen 3171 with autopay_date tomorrow, link 3171 -> u1_card
                from datetime import date, timedelta
                tomorrow = (date.today() + timedelta(days=1)).isoformat()
                with db.write() as conn:
                    conn.execute("UPDATE accounts SET current_balance = 5000.0 WHERE id = ?", (u1_card,))
                    bid = conn.execute(
                        "INSERT INTO bills(account_id, biller_name, bill_type, account_identifier, total_amount_due, paid_amount, "
                        "currency, due_date, autopay_date, assigned_to_user_id, is_shared, status, source, parse_method, dedup_hash, created_at, updated_at) "
                        "VALUES (NULL, 'Google Clouds', 'subscription', '3171', 17.88, 0.0, 'INR', ?, ?, ?, 0, 'pending', "
                        "'email', 'llm', 'alias-bill-3171', '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')",
                        (tomorrow, tomorrow, u1_id),
                    ).lastrowid

                link_res = _api(
                    "POST", f"/api/card-aliases/{hit['id']}/link",
                    {"account_id": u1_card, "reassign_existing": True}, token=u1_tok,
                )
                self.assertEqual(link_res["account_id"], u1_card)
                self.assertEqual(link_res["reassigned_bills"], 1)

                # Future emails with 3171 resolve straight to u1_card
                resolved = _resolve_account_for_email(db, None, "3171", "Axis Bank", u1_id, "personal", "INR")
                self.assertEqual(resolved["id"], u1_card)

                # Scheduled autopay bill is hidden by default and visible with include_autopay=1
                bills_default = _api("GET", "/api/bills?status=active", token=u1_tok)
                self.assertFalse(any(b["id"] == bid for b in bills_default["bills"]))
                self.assertGreaterEqual(bills_default["hidden_autopay_count"], 1)
                bills_all = _api("GET", "/api/bills?status=active&include_autopay=1", token=u1_tok)
                self.assertTrue(any(b["id"] == bid and b["autopay_state"] == "scheduled" for b in bills_all["bills"]))

                # Clearing autopay_date via API makes it visible immediately
                _api("POST", f"/api/bills/{bid}/autopay", {"autopay_date": ""}, token=u1_tok)
                bills_after = _api("GET", "/api/bills?status=active", token=u1_tok)
                self.assertTrue(any(b["id"] == bid for b in bills_after["bills"]))
            finally:
                server.shutdown()
                server.server_close()
                db.close()

    def test_transactions_balance_after_maintained_and_unmaintained(self):
        import urllib.request
        from hearthledger.server import create_server

        with tempfile.TemporaryDirectory() as td:
            settings = _make_settings(Path(td), port=0)
            db = Database(settings.db_path)
            server = create_server(db, settings)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                seed_demo_data(db, settings)
                base = f"http://127.0.0.1:{server.server_port}"

                def _api(method, path, payload=None, token=""):
                    headers = {"Content-Type": "application/json"}
                    if token:
                        headers["Authorization"] = f"Bearer {token}"
                    data = json.dumps(payload).encode("utf-8") if payload is not None else None
                    req = urllib.request.Request(f"{base}{path}", data=data, method=method, headers=headers)
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                u1_tok = _api("POST", "/api/auth/login", {"username": "user1", "password": "demo1234"})["token"]
                with db.write() as conn:
                    u1_id = conn.execute("SELECT id FROM users WHERE username = 'user1'").fetchone()["id"]
                    bank_id = conn.execute("SELECT id FROM accounts WHERE identifier = '4421'").fetchone()["id"]
                    card_id = conn.execute("SELECT id FROM accounts WHERE identifier = '1234'").fetchone()["id"]
                    # Clean slate for bank_id so exact balances are deterministic
                    conn.execute("DELETE FROM transactions WHERE account_id = ?", (bank_id,))
                    conn.execute("UPDATE accounts SET current_balance = 8258.0 WHERE id = ?", (bank_id,))
                    conn.execute("UPDATE accounts SET current_balance = NULL WHERE id = ?", (card_id,))
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, txn_time, txn_ts, amount, currency, "
                        "direction, category_type, category, merchant, description, dedup_hash, is_shared, split_mode, "
                        "home_share_pct, source, parse_method, available_balance, balance_delta, created_at, updated_at) "
                        "VALUES (?, ?, '2026-12-31', '10:00', '2026-12-31T04:30:00+00:00', 100.0, 'INR', 'debit', "
                        "'expense', 'Dining', 'BalTestOld', 'old', 'bt-1', 0, 'joint_covered', 100.0, 'email', 'llm', NULL, -100.0, '2026-12-31T04:30:00Z', '2026-12-31T04:30:00Z')",
                        (bank_id, u1_id),
                    )
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, txn_time, txn_ts, amount, currency, "
                        "direction, category_type, category, merchant, description, dedup_hash, is_shared, split_mode, "
                        "home_share_pct, source, parse_method, available_balance, balance_delta, created_at, updated_at) "
                        "VALUES (?, ?, '2026-12-31', '12:00', '2026-12-31T06:30:00+00:00', 418.0, 'INR', 'debit', "
                        "'expense', 'Shopping', 'BalTestAnchor', 'anchor', 'bt-2', 0, 'joint_covered', 100.0, 'email', 'llm', 7258.0, -418.0, '2026-12-31T06:30:00Z', '2026-12-31T06:30:00Z')",
                        (bank_id, u1_id),
                    )
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, txn_time, txn_ts, amount, currency, "
                        "direction, category_type, category, merchant, description, dedup_hash, is_shared, split_mode, "
                        "home_share_pct, source, parse_method, available_balance, balance_delta, created_at, updated_at) "
                        "VALUES (?, ?, '2027-01-01', '09:00', '2027-01-01T03:30:00+00:00', 1000.0, 'INR', 'credit', "
                        "'credit', 'Credit', 'BalTestNew', 'new', 'bt-3', 0, 'joint_covered', 100.0, 'email', 'llm', NULL, 1000.0, '2027-01-01T03:30:00Z', '2027-01-01T03:30:00Z')",
                        (bank_id, u1_id),
                    )
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, txn_time, amount, currency, "
                        "direction, category_type, category, merchant, description, dedup_hash, is_shared, split_mode, "
                        "home_share_pct, source, parse_method, created_at, updated_at) "
                        "VALUES (?, ?, '2027-01-01', '08:00', 250.0, 'INR', 'debit', 'expense', 'Dining', "
                        "'NoBalCard', 'card', 'bt-4', 0, 'joint_covered', 100.0, 'email', 'llm', '2027-01-01T02:30:00Z', '2027-01-01T02:30:00Z')",
                        (card_id, u1_id),
                    )

                res = _api("GET", "/api/transactions?q=BalTest", token=u1_tok)["transactions"]
                by_m = {x["merchant"]: x for x in res}
                self.assertEqual(by_m["BalTestNew"]["balance_after"], 8258.0)
                self.assertEqual(by_m["BalTestNew"]["balance_after_source"], "computed")
                self.assertEqual(by_m["BalTestAnchor"]["balance_after"], 7258.0)
                self.assertEqual(by_m["BalTestAnchor"]["balance_after_source"], "email")
                self.assertEqual(by_m["BalTestOld"]["balance_after"], 7676.0)
                self.assertEqual(by_m["BalTestOld"]["balance_after_source"], "computed")

                # Filtered search for just oldest row still computes from full account history
                only_old = _api("GET", "/api/transactions?q=BalTestOld", token=u1_tok)["transactions"]
                self.assertEqual(only_old[0]["balance_after"], 7676.0)

                # Unmaintained account returns balance_after = None
                no_bal = _api("GET", "/api/transactions?q=NoBalCard", token=u1_tok)["transactions"]
                self.assertIsNone(no_bal[0]["balance_after"])
            finally:
                server.shutdown()
                server.server_close()
                db.close()

    def test_transactions_edit_delete_flip_mark_paid_and_timestamps_update_balances(self):
        import urllib.request
        from hearthledger.bookkeeping import commit_statement_import
        from hearthledger.imap_sync import (
            _correlate_balance_and_update_account,
            apply_admin_review_to_email_log,
            reprocess_email_log,
        )
        from hearthledger.parser import ParseResult, ParsedTransaction
        from hearthledger.server import create_server
        from hearthledger.timeline import parse_iso_timestamp
        from hearthledger.transfers import reconcile_internal_transfers

        with tempfile.TemporaryDirectory() as td:
            settings = _make_settings(Path(td), port=0)
            db = Database(settings.db_path)
            server = create_server(db, settings)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                seed_demo_data(db, settings)
                base = f"http://127.0.0.1:{server.server_port}"

                def _api(method, path, payload=None, token=""):
                    headers = {"Content-Type": "application/json"}
                    if token:
                        headers["Authorization"] = f"Bearer {token}"
                    data = json.dumps(payload).encode("utf-8") if payload is not None else None
                    req = urllib.request.Request(f"{base}{path}", data=data, method=method, headers=headers)
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                u1_tok = _api("POST", "/api/auth/login", {"username": "user1", "password": "demo1234"})["token"]
                with db.write() as conn:
                    bank_id = conn.execute("SELECT id FROM accounts WHERE identifier = '4421'").fetchone()["id"]
                    card_id = conn.execute("SELECT id FROM accounts WHERE identifier = '1234'").fetchone()["id"]
                    conn.execute(
                        "UPDATE accounts SET current_balance = 10000.0, balance_updated_at = '2026-12-30T10:00:00+00:00' WHERE id = ?",
                        (bank_id,),
                    )
                    conn.execute(
                        "UPDATE accounts SET current_balance = 50000.0, credit_limit = 100000.0, balance_updated_at = '2026-12-30T10:00:00+00:00' WHERE id = ?",
                        (card_id,),
                    )
                    # Add a historical row with balance_delta=None to ensure note-only edit doesn't alter balance
                    old_txn_id = conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, description, dedup_hash, is_shared, source, parse_method, "
                        "available_balance, balance_delta, created_at, updated_at) "
                        "VALUES (?, (SELECT id FROM users WHERE username='user1'), '2026-12-20', 500.0, 'INR', 'debit', "
                        "'expense', 'Dining', 'OldMeal', 'old', 'hist-null-1', 0, 'email', 'llm', NULL, NULL, "
                        "'2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z')",
                        (bank_id,),
                    ).lastrowid

                # 1) Renaming an account without changing current_balance MUST NOT bump balance_updated_at
                _api("PUT", f"/api/accounts/{bank_id}", {"name": "Renamed Bank", "current_balance": 10000.0}, token=u1_tok)
                with db.read() as conn:
                    b_ts = conn.execute("SELECT balance_updated_at FROM accounts WHERE id = ?", (bank_id,)).fetchone()["balance_updated_at"]
                self.assertEqual(b_ts, "2026-12-30T10:00:00+00:00")

                # 2) Note-only edit on a row with balance_delta=None MUST NOT change balance
                _api("PUT", f"/api/transactions/{old_txn_id}", {"notes": "lunch with team"}, token=u1_tok)
                with db.read() as conn:
                    self.assertEqual(conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (bank_id,)).fetchone()["current_balance"], 10000.0)

                # 3) Manual txn on 2026-12-31 updates balance and does NOT jump balance_updated_at to wall-clock now
                created = _api(
                    "POST",
                    "/api/transactions",
                    {
                        "account_id": bank_id,
                        "amount": 1000.0,
                        "txn_date": "2026-12-31",
                        "txn_time": "09:00",
                        "direction": "debit",
                        "category_type": "expense",
                        "merchant": "Grocer",
                    },
                    token=u1_tok,
                )
                tid = created["id"]
                with db.read() as conn:
                    acct = conn.execute("SELECT current_balance, balance_updated_at FROM accounts WHERE id = ?", (bank_id,)).fetchone()
                    txn_row = conn.execute("SELECT balance_delta FROM transactions WHERE id = ?", (tid,)).fetchone()
                self.assertEqual(acct["current_balance"], 9000.0)
                self.assertEqual(txn_row["balance_delta"], -1000.0)
                self.assertEqual(acct["balance_updated_at"], parse_iso_timestamp("2026-12-31T09:00:00")[0])

                # A delayed email later on 2026-12-31 (11:00 IST) MUST still update the balance!
                with db.read() as conn:
                    bank_dict = dict(conn.execute("SELECT * FROM accounts WHERE id = ?", (bank_id,)).fetchone())
                ts_iso, ts_ep = parse_iso_timestamp("2026-12-31T11:00:00+05:30")
                delayed = ParsedTransaction(txn_date="2026-12-31", amount=200.0, direction="debit", category_type="expense", merchant="Cafe")
                info_del = _correlate_balance_and_update_account(db, bank_dict, delayed, ts_iso, ts_ep)
                self.assertTrue(info_del["balance_updated"])
                self.assertEqual(bank_dict["current_balance"], 8800.0)

                # 4) PUT /api/transactions/{id}: changing amount (1000 -> 1500) updates balance 8800 -> 8300
                _api("PUT", f"/api/transactions/{tid}", {"amount": 1500.0}, token=u1_tok)
                with db.read() as conn:
                    self.assertEqual(conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (bank_id,)).fetchone()["current_balance"], 8300.0)
                    self.assertEqual(conn.execute("SELECT balance_delta FROM transactions WHERE id = ?", (tid,)).fetchone()["balance_delta"], -1500.0)

                # 5) PUT /api/transactions/{id}: flipping direction (debit -> credit) updates balance 8300 -> 11300
                _api("PUT", f"/api/transactions/{tid}", {"direction": "credit", "category_type": "credit"}, token=u1_tok)
                with db.read() as conn:
                    self.assertEqual(conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (bank_id,)).fetchone()["current_balance"], 11300.0)
                    self.assertEqual(conn.execute("SELECT balance_delta FROM transactions WHERE id = ?", (tid,)).fetchone()["balance_delta"], 1500.0)

                # 6) POST /api/transactions/{id}/category-type on credit card: expense (-500) -> bill_payment (+500) shifts +1000
                cc_tx = _api(
                    "POST",
                    "/api/transactions",
                    {
                        "account_id": card_id,
                        "amount": 500.0,
                        "txn_date": "2026-12-31",
                        "direction": "debit",
                        "category_type": "expense",
                        "merchant": "Shop",
                    },
                    token=u1_tok,
                )
                with db.read() as conn:
                    self.assertEqual(conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (card_id,)).fetchone()["current_balance"], 49500.0)
                _api("POST", f"/api/transactions/{cc_tx['id']}/category-type", {"category_type": "bill_payment"}, token=u1_tok)
                with db.read() as conn:
                    self.assertEqual(conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (card_id,)).fetchone()["current_balance"], 50500.0)
                    self.assertEqual(conn.execute("SELECT balance_delta FROM transactions WHERE id = ?", (cc_tx["id"],)).fetchone()["balance_delta"], 500.0)

                # 7) DELETE /api/transactions/{id} reverts balance_delta
                _api("DELETE", f"/api/transactions/{tid}", token=u1_tok)
                with db.read() as conn:
                    self.assertEqual(conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (bank_id,)).fetchone()["current_balance"], 9800.0)

                # Deleting historical row with balance_delta=None leaves balance untouched
                _api("DELETE", f"/api/transactions/{old_txn_id}", token=u1_tok)
                with db.read() as conn:
                    self.assertEqual(conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (bank_id,)).fetchone()["current_balance"], 9800.0)

                # 8) POST /api/accounts/{id}/mark-paid records balance_delta and respects paid_date
                mp = _api("POST", f"/api/accounts/{card_id}/mark-paid", {"paid_date": "2026-12-31", "amount": 2000.0}, token=u1_tok)
                with db.read() as conn:
                    self.assertEqual(conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (card_id,)).fetchone()["current_balance"], 52500.0)
                    self.assertEqual(conn.execute("SELECT balance_delta FROM transactions WHERE id = ?", (mp["transaction_id"],)).fetchone()["balance_delta"], 2000.0)
                    self.assertEqual(
                        conn.execute("SELECT balance_updated_at FROM accounts WHERE id = ?", (card_id,)).fetchone()["balance_updated_at"],
                        parse_iso_timestamp("2026-12-31T00:00:00")[0],
                    )

                # 9) reconcile_internal_transfers updates credit card balance when flipping payment ack debit/expense -> credit/card_payment
                with db.write() as conn:
                    u1_id = conn.execute("SELECT id FROM users WHERE username = 'user1'").fetchone()["id"]
                    conn.execute("UPDATE accounts SET current_balance = 9800.0 WHERE id = ?", (bank_id,))
                    conn.execute("UPDATE accounts SET current_balance = 49500.0 WHERE id = ?", (card_id,))
                    conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, description, dedup_hash, is_shared, source, parse_method, balance_delta, created_at, updated_at) "
                        "VALUES (?, ?, '2027-01-01', 3000.0, 'INR', 'debit', 'bill_payment', 'Bill Payment', 'Card Payment', 'CC bill paid', 'rc-b1', 0, 'email', 'llm', -3000.0, '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')",
                        (bank_id, u1_id),
                    )
                    rc_card_id = conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, description, dedup_hash, is_shared, source, parse_method, balance_delta, created_at, updated_at) "
                        "VALUES (?, ?, '2027-01-01', 3000.0, 'INR', 'debit', 'expense', 'General', 'Payment Received', 'Payment received on card', 'rc-c1', 0, 'email', 'llm', -3000.0, '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')",
                        (card_id, u1_id),
                    ).lastrowid
                reconcile_internal_transfers(db)
                with db.read() as conn:
                    self.assertEqual(conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (card_id,)).fetchone()["current_balance"], 55500.0)
                    self.assertEqual(conn.execute("SELECT balance_delta FROM transactions WHERE id = ?", (rc_card_id,)).fetchone()["balance_delta"], 3000.0)

                # 10) apply_admin_review_to_email_log adjusts balance when available_balance is None
                with db.write() as conn:
                    elog_id = conn.execute(
                        "INSERT INTO email_logs(message_id, sender, subject, body_preview, raw_body, status, parse_method, received_at, created_at) "
                        "VALUES ('msg-rev-1', 'alerts@example.com', 'Card Spend', 'Spent 400', 'Spent 400', 'parsed_txn', 'llm', '2027-01-01T10:00:00+05:30', '2027-01-01T04:30:00Z')"
                    ).lastrowid
                    rev_txn_id = conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, description, dedup_hash, is_shared, source, parse_method, balance_delta, raw_email_id, created_at, updated_at) "
                        "VALUES (?, ?, '2027-01-01', 400.0, 'INR', 'debit', 'expense', 'Dining', 'RevShop', 'Spent 400', 'rev-1', 0, 'email', 'llm', -400.0, ?, '2027-01-01T04:30:00Z', '2027-01-01T04:30:00Z')",
                        (bank_id, u1_id, elog_id),
                    ).lastrowid
                    conn.execute("UPDATE email_logs SET linked_txn_id = ? WHERE id = ?", (rev_txn_id, elog_id))
                    conn.execute("UPDATE accounts SET current_balance = 9400.0 WHERE id = ?", (bank_id,))
                apply_admin_review_to_email_log(
                    db,
                    settings,
                    int(elog_id),
                    expected_json={
                        "kind": "transaction",
                        "transaction": {
                            "txn_date": "2027-01-01",
                            "amount": 400.0,
                            "currency": "INR",
                            "direction": "credit",
                            "category_type": "credit",
                            "category": "Credit",
                            "merchant": "RevShop",
                        },
                    },
                    apply_to_ledger=True,
                    save_as_example=False,
                )
                with db.read() as conn:
                    self.assertEqual(conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (bank_id,)).fetchone()["current_balance"], 10200.0)
                    self.assertEqual(conn.execute("SELECT balance_delta FROM transactions WHERE id = ?", (rev_txn_id,)).fetchone()["balance_delta"], 400.0)

                # 11) reprocess_email_log reverts old account balance when account_id changes
                with db.write() as conn:
                    conn.execute("UPDATE accounts SET current_balance = 10200.0, balance_updated_at = '2027-01-01T00:00:00+00:00' WHERE id = ?", (bank_id,))
                    conn.execute("UPDATE accounts SET current_balance = 55500.0, balance_updated_at = '2027-01-01T00:00:00+00:00' WHERE id = ?", (card_id,))
                    mb_id = conn.execute(
                        "INSERT INTO mailboxes(label, owner_type, owner_user_id, imap_host, imap_port, imap_user, created_at) "
                        "VALUES ('Joint', 'joint', NULL, 'imap.example.com', 993, 'joint@example.com', '2027-01-01T00:00:00Z')"
                    ).lastrowid
                    elog2_id = conn.execute(
                        "INSERT INTO email_logs(mailbox_id, message_id, sender, subject, body_preview, raw_body, status, parse_method, received_at, created_at) "
                        "VALUES (?, 'msg-move-1', 'alerts@example.com', 'Reprocess Move', 'Spent 700', 'Spent 700', 'parsed_txn', 'llm', '2027-01-01T12:00:00+05:30', '2027-01-01T06:30:00Z')",
                        (mb_id,),
                    ).lastrowid
                    move_txn_id = conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, txn_time, txn_ts, amount, currency, direction, "
                        "category_type, category, merchant, description, dedup_hash, is_shared, source, parse_method, balance_delta, raw_email_id, created_at, updated_at) "
                        "VALUES (?, ?, '2027-01-01', '12:00', '2027-01-01T06:30:00+00:00', 700.0, 'INR', 'debit', 'expense', 'Shopping', 'MoveShop', 'Spent 700', 'move-1', 0, 'email', 'llm', -700.0, ?, '2027-01-01T06:30:00Z', '2027-01-01T06:30:00Z')",
                        (bank_id, u1_id, elog2_id),
                    ).lastrowid
                    conn.execute("UPDATE email_logs SET linked_txn_id = ? WHERE id = ?", (move_txn_id, elog2_id))
                    conn.execute("UPDATE accounts SET current_balance = 9500.0 WHERE id = ?", (bank_id,))

                fake_llm = ParseResult(
                    kind="transaction",
                    transaction=ParsedTransaction(
                        txn_date="2027-01-01",
                        txn_time="12:00",
                        amount=700.0,
                        currency="INR",
                        direction="debit",
                        category_type="expense",
                        category="Shopping",
                        merchant="MoveShop",
                        account_identifier="1234",
                    ),
                    parse_method="llm",
                    llm_model="mock-llm",
                )
                from unittest.mock import patch
                with patch("hearthledger.imap_sync.parse_email_with_openrouter", return_value=fake_llm):
                    reprocess_email_log(db, settings, int(elog2_id))
                with db.read() as conn:
                    self.assertEqual(conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (bank_id,)).fetchone()["current_balance"], 10200.0)
                    self.assertEqual(conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (card_id,)).fetchone()["current_balance"], 54800.0)

                # 12) commit_statement_import updates account balance & records balance_delta
                with db.write() as conn:
                    conn.execute("UPDATE accounts SET current_balance = 10000.0, balance_updated_at = '2027-01-01T00:00:00+00:00' WHERE id = ?", (bank_id,))
                commit_statement_import(
                    db,
                    u1_id,
                    account_id=bank_id,
                    rows=[
                        {"txn_date": "2027-01-02", "amount": 250.0, "direction": "debit", "merchant": "CsvCafe", "reference_id": "csv-r1"},
                        {"txn_date": "2027-01-02", "amount": 1000.0, "direction": "credit", "merchant": "CsvRefund", "reference_id": "csv-r2"},
                    ],
                )
                with db.read() as conn:
                    self.assertEqual(conn.execute("SELECT current_balance FROM accounts WHERE id = ?", (bank_id,)).fetchone()["current_balance"], 10750.0)
                    d1 = conn.execute("SELECT balance_delta FROM transactions WHERE reference_id = 'csv-r1'").fetchone()["balance_delta"]
                    d2 = conn.execute("SELECT balance_delta FROM transactions WHERE reference_id = 'csv-r2'").fetchone()["balance_delta"]
                self.assertEqual(d1, -250.0)
                self.assertEqual(d2, 1000.0)
            finally:
                server.shutdown()
                server.server_close()
                db.close()


class GamificationTests(unittest.TestCase):
    def _setup_db(self, tmpdir: str):
        settings = _make_settings(Path(tmpdir))
        db = Database(settings.db_path)
        with db.write() as conn:
            u1_id = int(
                conn.execute(
                    "INSERT INTO users(username, display_name, email, password_hash, role, created_at) "
                    "VALUES ('user1', 'User One', 'user1@example.com', 'hash1', 'admin', '2027-01-01T00:00:00Z')"
                ).lastrowid
            )
            u2_id = int(
                conn.execute(
                    "INSERT INTO users(username, display_name, email, password_hash, role, created_at) "
                    "VALUES ('user2', 'User Two', 'user2@example.com', 'hash2', 'member', '2027-01-01T00:00:00Z')"
                ).lastrowid
            )
            joint_id = int(
                conn.execute(
                    "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, is_active, created_at) "
                    "VALUES ('Joint Bank', 'BankA', 'bank', 'joint', NULL, '1111', 'INR', 1, '2027-01-01T00:00:00Z')"
                ).lastrowid
            )
            p1_id = int(
                conn.execute(
                    "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, is_active, created_at) "
                    "VALUES ('U1 Bank', 'BankA', 'bank', 'personal', ?, '2222', 'INR', 1, '2027-01-01T00:00:00Z')",
                    (u1_id,),
                ).lastrowid
            )
        return db, u1_id, u2_id, joint_id, p1_id

    def test_level_curve_and_titles(self):
        from hearthledger.gamification import compute_level

        cases = [
            (0, 1, "Ledger Rookie", 0, 100, 0.0),
            (50, 1, "Ledger Rookie", 0, 100, 50.0),
            (100, 2, "Pulse Starter", 100, 400, 0.0),
            (250, 2, "Pulse Starter", 100, 400, 50.0),
            (400, 3, "Smart Saver", 400, 900, 0.0),
            (1600, 5, "Budget Tactician", 1600, 2500, 0.0),
            (8100, 10, "Wealth Architect", 8100, 10000, 0.0),
            (19600, 15, "Household CFO", 19600, 22500, 0.0),
        ]
        for xp, expected_level, expected_title, floor_xp, next_xp, pct in cases:
            info = compute_level(xp)
            self.assertEqual(info["level"], expected_level, f"xp={xp}")
            self.assertEqual(info["title"], expected_title, f"xp={xp}")
            self.assertEqual(info["total_xp"], xp)
            self.assertEqual(info["level_floor_xp"], floor_xp, f"xp={xp}")
            self.assertEqual(info["next_level_xp"], next_xp, f"xp={xp}")
            self.assertEqual(info["progress_pct"], pct, f"xp={xp}")

    def test_checkin_idempotent_streak_and_reset(self):
        from hearthledger.gamification import claim_daily_checkin

        with tempfile.TemporaryDirectory() as td:
            db, u1_id, _, _, _ = self._setup_db(td)
            try:
                d1 = date(2027, 1, 1)
                r1 = claim_daily_checkin(db, u1_id, today=d1)
                self.assertFalse(r1["already_checked_in"])
                self.assertEqual(r1["gamification"]["streaks"]["checkin"], 1)
                checkin_xp = sum(e["xp"] for e in r1["delta"]["events"] if e["event_type"] == "checkin")
                self.assertEqual(checkin_xp, 10)
                first_xp = r1["gamification"]["state"]["total_xp"]

                # Repeat same day -> idempotent
                r1_dup = claim_daily_checkin(db, u1_id, today=d1)
                self.assertTrue(r1_dup["already_checked_in"])
                self.assertEqual(r1_dup["gamification"]["state"]["total_xp"], first_xp)

                # Consecutive day 2
                r2 = claim_daily_checkin(db, u1_id, today=date(2027, 1, 2))
                self.assertEqual(r2["gamification"]["streaks"]["checkin"], 2)

                # Skip day 3, claim day 4 -> streak resets to 1
                r4 = claim_daily_checkin(db, u1_id, today=date(2027, 1, 4))
                self.assertEqual(r4["gamification"]["streaks"]["checkin"], 1)

                # 7 consecutive days starting Jan 10 -> Jan 16 gives +15 (10 + 5 bonus) and streak_7 badge
                last_res = None
                for offset in range(7):
                    last_res = claim_daily_checkin(db, u1_id, today=date(2027, 1, 10) + timedelta(days=offset))
                assert last_res is not None
                day7_checkin_xp = sum(e["xp"] for e in last_res["delta"]["events"] if e["event_type"] == "checkin")
                self.assertEqual(day7_checkin_xp, 15)
                self.assertEqual(last_res["gamification"]["streaks"]["checkin"], 7)
                unlocked = {b["key"] for b in last_res["gamification"]["badges"] if b["unlocked"]}
                self.assertIn("streak_7", unlocked)
                self.assertIn("first_checkin", unlocked)
            finally:
                db.close()

    def test_bill_partial_vs_full_and_ontime_streak(self):
        from hearthledger.gamification import get_gamification_snapshot, record_action

        with tempfile.TemporaryDirectory() as td:
            db, u1_id, _, joint_id, _ = self._setup_db(td)
            try:
                with db.write() as conn:
                    b_partial = int(
                        conn.execute(
                            "INSERT INTO bills(account_id, biller_name, total_amount_due, paid_amount, due_date, "
                            "assigned_to_user_id, is_shared, status, dedup_hash, created_at, updated_at) "
                            "VALUES (?, 'Power Co', 2000, 500, '2027-01-10', ?, 1, 'partial', 'bp-1', '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')",
                            (joint_id, u1_id),
                        ).lastrowid
                    )
                    b_ontime = int(
                        conn.execute(
                            "INSERT INTO bills(account_id, biller_name, total_amount_due, paid_amount, due_date, "
                            "assigned_to_user_id, is_shared, status, dedup_hash, created_at, updated_at) "
                            "VALUES (?, 'Fiber Net', 1000, 1000, '2027-01-10', ?, 1, 'paid', 'bo-1', '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')",
                            (joint_id, u1_id),
                        ).lastrowid
                    )
                    b_late = int(
                        conn.execute(
                            "INSERT INTO bills(account_id, biller_name, total_amount_due, paid_amount, due_date, "
                            "assigned_to_user_id, is_shared, status, dedup_hash, created_at, updated_at) "
                            "VALUES (?, 'Gas Bill', 800, 800, '2027-01-05', ?, 1, 'paid', 'bl-1', '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')",
                            (joint_id, u1_id),
                        ).lastrowid
                    )

                # Missing/deleted bill_id fails closed (0 XP, streak unchanged)
                d_missing = record_action(
                    db, u1_id, "bill_paid", entity_id=999999,
                    bill_due_date="2027-01-10", paid_date="2027-01-08", today=date(2027, 1, 8),
                )
                self.assertEqual(d_missing["xp_gained"], 0)
                self.assertEqual(get_gamification_snapshot(db, u1_id, today=date(2027, 1, 8))["streaks"]["ontime_bills"], 0)

                # Partial bill must not award XP or increment streak
                dp = record_action(
                    db, u1_id, "bill_paid", entity_id=b_partial,
                    bill_due_date="2027-01-10", paid_date="2027-01-08", today=date(2027, 1, 8),
                )
                self.assertEqual(dp["xp_gained"], 0)
                self.assertEqual(get_gamification_snapshot(db, u1_id, today=date(2027, 1, 8))["streaks"]["ontime_bills"], 0)

                # Full on-time bill awards bill_paid (+25) + bill_ontime (+15)
                do = record_action(
                    db, u1_id, "bill_paid", entity_id=b_ontime,
                    bill_due_date="2027-01-10", paid_date="2027-01-08", today=date(2027, 1, 8),
                )
                by_type = {e["event_type"]: e["xp"] for e in do["events"]}
                self.assertEqual(by_type.get("bill_paid"), 25)
                self.assertEqual(by_type.get("bill_ontime"), 15)
                snap = get_gamification_snapshot(db, u1_id, today=date(2027, 1, 8))
                self.assertEqual(snap["streaks"]["ontime_bills"], 1)

                # Duplicate call for same bill_id awards 0
                d_dup = record_action(
                    db, u1_id, "bill_paid", entity_id=b_ontime,
                    bill_due_date="2027-01-10", paid_date="2027-01-08", today=date(2027, 1, 8),
                )
                self.assertEqual(d_dup["xp_gained"], 0)

                # Late bill resets ontime_bill_streak to 0
                record_action(
                    db, u1_id, "bill_paid", entity_id=b_late,
                    bill_due_date="2027-01-05", paid_date="2027-01-09", today=date(2027, 1, 9),
                )
                snap_late = get_gamification_snapshot(db, u1_id, today=date(2027, 1, 9))
                self.assertEqual(snap_late["streaks"]["ontime_bills"], 0)
            finally:
                db.close()

    def test_review_zero_requires_positive_to_zero_transition(self):
        from hearthledger.gamification import get_gamification_snapshot, record_action

        with tempfile.TemporaryDirectory() as td:
            db, u1_id, _, _, _ = self._setup_db(td)
            try:
                # When prev_review_count=0, must NOT award review_zero
                d0 = record_action(db, u1_id, "review_item", entity_id=1, prev_review_count=0, today=date(2027, 1, 5))
                types0 = {e["event_type"] for e in d0["events"]}
                self.assertIn("review_item", types0)
                self.assertNotIn("review_zero", types0)

                # When prev_review_count=1 and visible review count is now 0, awards review_item + review_zero + zero_inbox
                d1 = record_action(db, u1_id, "review_item", entity_id=2, prev_review_count=1, today=date(2027, 1, 5))
                by_type = {e["event_type"]: e["xp"] for e in d1["events"]}
                self.assertEqual(by_type.get("review_item"), 10)
                self.assertEqual(by_type.get("review_zero"), 30)
                unlocked = {b["key"] for b in get_gamification_snapshot(db, u1_id, today=date(2027, 1, 5))["badges"] if b["unlocked"]}
                self.assertIn("zero_inbox", unlocked)
            finally:
                db.close()

    def test_month_end_budget_and_home_spend_cap_never_award_on_day_1(self):
        from hearthledger.gamification import get_gamification_snapshot, upsert_home_challenge

        with tempfile.TemporaryDirectory() as td:
            db, u1_id, _, _, _ = self._setup_db(td)
            try:
                with db.write() as conn:
                    conn.execute(
                        "INSERT INTO budgets(owner_user_id, scope, category, categories, monthly_limit, currency, created_at, updated_at) "
                        "VALUES (NULL, 'home', 'Groceries', '[\"Groceries\"]', 10000, 'INR', '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')"
                    )
                upsert_home_challenge(
                    db,
                    u1_id,
                    {
                        "month": "2027-01",
                        "title": "Keep Home Spend Under 25k",
                        "metric": "home_spend_cap",
                        "target_value": 25000,
                        "reward_xp": 9999,  # must be ignored by server
                    },
                )

                # Day 1 of active month -> status "on_track", NOT completed, 0 XP
                snap_day1 = get_gamification_snapshot(db, u1_id, month="2027-01", today=date(2027, 1, 1))
                self.assertEqual(snap_day1["state"]["total_xp"], 0)
                ch_day1 = snap_day1["challenges"][0]
                self.assertEqual(ch_day1["status"], "on_track")
                self.assertEqual(ch_day1["is_completed"], 0)
                self.assertEqual(ch_day1["reward_xp"], 75)

                # First read in next month (2027-02-01) -> closes 2027-01, awards challenge (75 XP), budget quest (50 XP), budget_keeper badge (+35 XP)
                snap_m2 = get_gamification_snapshot(db, u1_id, month="2027-01", today=date(2027, 2, 1))
                self.assertEqual(snap_m2["challenges"][0]["is_completed"], 1)
                self.assertEqual(snap_m2["streaks"]["under_budget"], 1)
                challenge_events = [e for e in snap_m2["recent_events"] if e["event_type"] == "challenge_complete"]
                self.assertEqual(len(challenge_events), 1)
                self.assertEqual(challenge_events[0]["xp"], 75)
                self.assertGreaterEqual(snap_m2["state"]["total_xp"], 75)
            finally:
                db.close()

    def test_challenge_delete_recreate_cannot_farm_xp(self):
        from hearthledger.gamification import (
            delete_home_challenge,
            get_gamification_snapshot,
            upsert_home_challenge,
        )

        with tempfile.TemporaryDirectory() as td:
            db, u1_id, _, joint_id, _ = self._setup_db(td)
            try:
                with db.write() as conn:
                    conn.execute(
                        "INSERT INTO bills(account_id, biller_name, total_amount_due, paid_amount, due_date, "
                        "paid_at, assigned_to_user_id, is_shared, status, dedup_hash, created_at, updated_at) "
                        "VALUES (?, 'Water', 500, 500, '2027-01-10', '2027-01-05T10:00:00Z', ?, 1, 'paid', 'wb-1', '2027-01-01T00:00:00Z', '2027-01-05T10:00:00Z')",
                        (joint_id, u1_id),
                    )
                c1 = upsert_home_challenge(
                    db, u1_id,
                    {"month": "2027-01", "title": "Pay 1 Shared Bill", "metric": "shared_bills_paid", "target_value": 1},
                )
                s1 = get_gamification_snapshot(db, u1_id, month="2027-01", today=date(2027, 1, 6))
                self.assertEqual(s1["challenges"][0]["is_completed"], 1)
                xp_after_first = s1["state"]["total_xp"]
                self.assertEqual(xp_after_first, 75)

                # Delete and recreate same metric in same month -> no duplicate 75 XP
                self.assertTrue(delete_home_challenge(db, int(c1["id"])))
                # Non-finite target_value (NaN / Inf) must raise ValueError
                for bad_val in (float("nan"), float("inf"), float("-inf")):
                    with self.assertRaises(ValueError):
                        upsert_home_challenge(
                            db, u1_id,
                            {"month": "2027-01", "title": "Bad Target", "metric": "shared_bills_paid", "target_value": bad_val},
                        )
                upsert_home_challenge(
                    db, u1_id,
                    {"month": "2027-01", "title": "Pay 1 Shared Bill Again", "metric": "shared_bills_paid", "target_value": 1},
                )
                s2 = get_gamification_snapshot(db, u1_id, month="2027-01", today=date(2027, 1, 6))
                self.assertEqual(s2["state"]["total_xp"], xp_after_first)
            finally:
                db.close()

    def test_silent_baseline_badges_and_safe_hook_isolation(self):
        from hearthledger.gamification import get_gamification_snapshot, safe_record_gamification

        with tempfile.TemporaryDirectory() as td:
            db, u1_id, _, _, _ = self._setup_db(td)
            try:
                with db.write() as conn:
                    conn.execute(
                        "INSERT INTO portfolio_holdings(user_id, source, symbol, quantity, avg_price, invested_amount, current_value, synced_at) "
                        "VALUES (?, 'indstocks', 'AMC-SILVERETF', 10, 100, 1000, 1100, '2027-01-01T00:00:00Z')",
                        (u1_id,),
                    )
                    conn.execute(
                        "INSERT INTO deposits(user_id, deposit_type, bank_name, principal, interest_rate, start_date, maturity_date, created_at, updated_at) "
                        "VALUES (?, 'fd', 'BankA', 50000, 7.0, '2027-01-01', '2028-01-01', '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')",
                        (u1_id,),
                    )
                snap = get_gamification_snapshot(db, u1_id, today=date(2027, 1, 2))
                unlocked = {b["key"] for b in snap["badges"] if b["unlocked"]}
                self.assertIn("portfolio_starter", unlocked)
                self.assertIn("fd_builder", unlocked)
                # Baseline badges seeded silently without badge_unlock XP events / popup noise
                self.assertEqual(snap["recent_events"], [])
                self.assertEqual(snap["state"]["total_xp"], 0)

                # safe_record_gamification catches exceptions and returns None
                with patch("hearthledger.gamification.record_action", side_effect=RuntimeError("boom")):
                    res = safe_record_gamification(db, u1_id, "snapshot", entity_id=1)
                self.assertIsNone(res)
            finally:
                db.close()

    def test_gamification_api_hooks_and_strict_privacy(self):
        from http.cookiejar import CookieJar
        from hearthledger.auth import hash_password
        from hearthledger.billing import match_transaction_to_bills
        from hearthledger.gamification import local_today, record_action

        today_dt = local_today()
        today_iso = today_dt.isoformat()
        month_iso = today_iso[:7]
        future_due = (today_dt + timedelta(days=5)).isoformat()

        with tempfile.TemporaryDirectory() as td:
            settings = _make_settings(Path(td))
            db = Database(settings.db_path)
            pw_hash = hash_password("demo1234")
            with db.write() as conn:
                u1_id = int(conn.execute(
                    "INSERT INTO users(username, display_name, email, password_hash, role, created_at) "
                    "VALUES ('user1', 'User One', 'user1@example.com', ?, 'admin', '2027-01-01T00:00:00Z')",
                    (pw_hash,),
                ).lastrowid)
                u2_id = int(conn.execute(
                    "INSERT INTO users(username, display_name, email, password_hash, role, created_at) "
                    "VALUES ('user2', 'User Two', 'user2@example.com', ?, 'member', '2027-01-01T00:00:00Z')",
                    (pw_hash,),
                ).lastrowid)
                joint_acct = int(conn.execute(
                    "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, is_active, created_at) "
                    "VALUES ('Joint Bank', 'BankA', 'bank', 'joint', NULL, '1111', 'INR', 1, '2027-01-01T00:00:00Z')"
                ).lastrowid)
                u1_acct = int(conn.execute(
                    "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, is_active, created_at) "
                    "VALUES ('U1 Bank', 'BankA', 'bank', 'personal', ?, '2222', 'INR', 1, '2027-01-01T00:00:00Z')",
                    (u1_id,),
                ).lastrowid)
                u2_acct = int(conn.execute(
                    "INSERT INTO accounts(name, institution, account_type, owner_type, owner_user_id, identifier, currency, is_active, created_at) "
                    "VALUES ('U2 Bank', 'BankA', 'bank', 'personal', ?, '3333', 'INR', 1, '2027-01-01T00:00:00Z')",
                    (u2_id,),
                ).lastrowid)
            server = create_server(db, settings)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                def make_client():
                    jar = CookieJar()
                    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

                    def req_json(method, path, payload=None):
                        data = json.dumps(payload).encode() if payload is not None else None
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{port}{path}",
                            data=data,
                            method=method,
                            headers={"Content-Type": "application/json"} if data is not None else {},
                        )
                        try:
                            with opener.open(req) as resp:
                                return resp.status, json.loads(resp.read().decode())
                        except urllib.error.HTTPError as e:
                            return e.code, json.loads(e.read().decode() or "{}")

                    return req_json

                anon = make_client()
                u1 = make_client()
                u2 = make_client()

                # Unauthenticated GET /api/gamification -> 401
                self.assertEqual(anon("GET", "/api/gamification")[0], 401)
                self.assertEqual(anon("POST", "/api/gamification/checkin", {})[0], 401)

                self.assertEqual(u1("POST", "/api/auth/login", {"username": "user1", "password": "demo1234"})[0], 200)
                self.assertEqual(u2("POST", "/api/auth/login", {"username": "user2", "password": "demo1234"})[0], 200)

                # Invalid month query -> 400
                self.assertEqual(u1("GET", "/api/gamification?month=bad-month")[0], 400)

                # Invalid preference -> 400
                self.assertEqual(u1("POST", "/api/gamification/preferences", {"motion_mode": "turbo"})[0], 400)
                self.assertEqual(u1("POST", "/api/gamification/preferences", {"sound_enabled": "maybe"})[0], 400)
                self.assertEqual(u1("POST", "/api/gamification/preferences", {"sound_enabled": 1})[0], 400)
                self.assertEqual(u1("POST", "/api/gamification/preferences", {"sound_enabled": []})[0], 400)
                st, p_str_false = u1("POST", "/api/gamification/preferences", {"sound_enabled": "false"})
                self.assertEqual(st, 200)
                self.assertFalse(p_str_false["preferences"]["sound_enabled"])
                st, p_str_zero = u1("POST", "/api/gamification/preferences", {"sound_enabled": "0"})
                self.assertEqual(st, 200)
                self.assertFalse(p_str_zero["preferences"]["sound_enabled"])
                st, p_str_true = u1("POST", "/api/gamification/preferences", {"sound_enabled": "true"})
                self.assertEqual(st, 200)
                self.assertTrue(p_str_true["preferences"]["sound_enabled"])

                # user1 claims daily check-in, repeats idempotently, updates preferences
                st, ci1 = u1("POST", "/api/gamification/checkin", {})
                self.assertEqual(st, 200)
                self.assertTrue(ci1["ok"])
                self.assertFalse(ci1["already_checked_in"])
                self.assertGreater(ci1["delta"]["xp_gained"], 0)
                xp_after_ci = ci1["gamification"]["state"]["total_xp"]

                st, ci2 = u1("POST", "/api/gamification/checkin", {})
                self.assertEqual(st, 200)
                self.assertTrue(ci2["already_checked_in"])
                self.assertEqual(ci2["delta"]["xp_gained"], 0)
                self.assertEqual(ci2["gamification"]["state"]["total_xp"], xp_after_ci)

                st, pref = u1("POST", "/api/gamification/preferences", {"motion_mode": "reduced", "sound_enabled": True})
                self.assertEqual(st, 200)
                self.assertEqual(pref["preferences"]["motion_mode"], "reduced")
                self.assertTrue(pref["preferences"]["sound_enabled"])

                # user1 creates a private unshared transaction + private unpaid bill
                st, p_tx = u1("POST", "/api/transactions", {
                    "account_id": u1_acct,
                    "amount": 12345.0,
                    "txn_date": today_iso,
                    "category_type": "expense",
                    "direction": "debit",
                    "merchant": "PrivateGadget",
                })
                self.assertEqual(st, 201)

                st, bill_res = u1("POST", "/api/bills", {
                    "biller_name": "Private Club Bill",
                    "total_amount_due": 1000.0,
                    "due_date": future_due,
                    "account_id": u1_acct,
                    "is_shared": False,
                    "assigned_to_user_id": u1_id,
                })
                self.assertEqual(st, 201)
                bill_id = int(bill_res["id"])

                # Partial payment must NOT award bill_paid XP
                st, mp_partial = u1("POST", f"/api/bills/{bill_id}/mark-paid", {"amount": 400.0})
                self.assertEqual(st, 200)
                self.assertEqual(mp_partial["status"], "partial")
                self.assertIsNone(mp_partial["gamification"])

                # Full remaining payment transitions partial -> paid and awards XP
                st, mp_full = u1("POST", f"/api/bills/{bill_id}/mark-paid", {"amount": 600.0})
                self.assertEqual(st, 200)
                self.assertEqual(mp_full["status"], "paid")
                self.assertIsNotNone(mp_full["gamification"])
                self.assertGreater(mp_full["gamification"]["xp_gained"], 0)
                self.assertTrue(any(e["event_type"] == "bill_paid" for e in mp_full["gamification"]["events"]))

                # Calling mark-paid again on an already-paid bill must NOT re-award XP
                st, mp_dup = u1("POST", f"/api/bills/{bill_id}/mark-paid", {"amount": 10.0})
                self.assertEqual(st, 200)
                self.assertIsNone(mp_dup["gamification"])

                # Shared Home Challenge CRUD + validation + privacy-safe aggregation
                self.assertEqual(u1("POST", "/api/gamification/challenges", {"month": "2027-01", "title": "", "metric": "home_spend_cap", "target_value": 100})[0], 400)
                self.assertEqual(u1("POST", "/api/gamification/challenges", {"month": month_iso, "title": "Bad", "metric": "home_spend_cap", "target_value": -5})[0], 400)
                self.assertEqual(u1("POST", "/api/gamification/challenges", {"id": "not-an-int", "month": month_iso, "title": "Bad", "metric": "home_spend_cap", "target_value": 100})[0], 400)
                self.assertEqual(u1("POST", "/api/gamification/challenges", {"id": True, "month": month_iso, "title": "BoolId", "metric": "home_spend_cap", "target_value": 100})[0], 400)
                self.assertEqual(u1("DELETE", "/api/gamification/challenges/999999")[0], 404)

                st, ch_create = u1("POST", "/api/gamification/challenges", {
                    "month": month_iso,
                    "title": "Home Cap",
                    "metric": "home_spend_cap",
                    "target_value": 50000,
                    "reward_xp": 9999,
                })
                self.assertEqual(st, 201)
                ch_id = int(ch_create["challenge"]["id"])
                self.assertEqual(ch_create["challenge"]["reward_xp"], 75)

                # Update returns 200
                st, ch_upd = u1("POST", "/api/gamification/challenges", {
                    "id": ch_id,
                    "month": month_iso,
                    "title": "Home Cap Tight",
                    "metric": "home_spend_cap",
                    "target_value": 40000,
                })
                self.assertEqual(st, 200)
                self.assertEqual(ch_upd["challenge"]["title"], "Home Cap Tight")

                # Strict privacy: user2 has 0 XP, empty events, default prefs, and challenge excludes user1's private 12345 expense
                st, u2_gam = u2("GET", f"/api/gamification?month={month_iso}")
                self.assertEqual(st, 200)
                self.assertTrue(u2_gam["ok"])
                self.assertEqual(u2_gam["state"]["total_xp"], 0)
                self.assertEqual(u2_gam["recent_events"], [])
                self.assertEqual(u2_gam["preferences"]["motion_mode"], "full")
                self.assertFalse(u2_gam["preferences"]["sound_enabled"])
                u2_ch = next(c for c in u2_gam["challenges"] if int(c["id"]) == ch_id)
                self.assertLess(u2_ch["current_value"], 12345.0)

                # Both users see the challenge; user1 can delete it
                st, u1_gam = u1("GET", f"/api/gamification?month={month_iso}")
                self.assertEqual(st, 200)
                self.assertTrue(any(int(c["id"]) == ch_id for c in u1_gam["challenges"]))

                # Editing target_value on a completed challenge resets is_completed=0 and completed_at=NULL
                with db.write() as conn:
                    conn.execute(
                        "UPDATE home_challenges SET is_completed = 1, completed_at = '2027-01-01T12:00:00Z' WHERE id = ?",
                        (ch_id,),
                    )
                st, ch_reset = u1("POST", "/api/gamification/challenges", {
                    "id": ch_id,
                    "month": month_iso,
                    "title": "Home Cap Tight",
                    "metric": "home_spend_cap",
                    "target_value": 35000,
                })
                self.assertEqual(st, 200)
                self.assertEqual(int(ch_reset["challenge"]["is_completed"]), 0)
                self.assertIsNone(ch_reset["challenge"]["completed_at"])

                self.assertEqual(u1("DELETE", f"/api/gamification/challenges/{ch_id}")[0], 200)
                self.assertEqual(u1("DELETE", f"/api/gamification/challenges/{ch_id}")[0], 404)

                # Split settled transition rules (0->1 awards +20, un-settle + re-settle does NOT double-award, invalid id returns empty)
                st, jtx = u1("POST", "/api/transactions", {
                    "account_id": joint_acct,
                    "amount": 500.0,
                    "txn_date": today_iso,
                    "category_type": "expense",
                    "direction": "debit",
                    "merchant": "SplitDinner",
                })
                self.assertEqual(st, 201)
                st, sp = u1("POST", f"/api/transactions/{jtx['id']}/split", {
                    "split_type": "equal_50_50",
                    "paid_by_user_id": u1_id,
                    "participants": [{"user_id": u1_id, "value": 50}, {"user_id": u2_id, "value": 50}],
                })
                self.assertEqual(st, 200)

                st, set1 = u1("POST", f"/api/transactions/{jtx['id']}/split/settle", {"is_settled": True})
                self.assertEqual(st, 200)
                self.assertIsNotNone(set1["gamification"])
                split_events = [e for e in set1["gamification"]["events"] if e["event_type"] == "split_settled"]
                self.assertEqual(len(split_events), 1)
                self.assertEqual(split_events[0]["xp"], 20)

                # Un-settle (1 -> 0) and re-settle (0 -> 1) must NOT double-award XP
                st, unset1 = u1("POST", f"/api/transactions/{jtx['id']}/split/settle", {"is_settled": False})
                self.assertEqual(st, 200)
                self.assertIsNone(unset1["gamification"])
                st, set2 = u1("POST", f"/api/transactions/{jtx['id']}/split/settle", {"is_settled": True})
                self.assertEqual(st, 200)
                self.assertIsNotNone(set2["gamification"])
                self.assertEqual(set2["gamification"]["xp_gained"], 0)

                # Non-existent split_id returns empty delta
                empty_sp = record_action(db, u1_id, "split_settled", entity_id=999999)
                self.assertEqual(empty_sp["xp_gained"], 0)

                # Non-admin member (user2) clearing clear_review via PUT /api/transactions/{id} awards review_item + review_zero
                with db.write() as conn:
                    u2_log_id = int(conn.execute(
                        "INSERT INTO email_logs(message_id, sender, subject, body_preview, status, needs_review, review_reason, created_at) "
                        "VALUES ('msg-u2-rev-1', 'alerts@bank.example', 'U2 Txn', 'body', 'transaction', 1, 'Low confidence', '2027-01-01T00:00:00Z')"
                    ).lastrowid)
                    u2_rev_txn = int(conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, dedup_hash, raw_email_id, created_at, updated_at) "
                        "VALUES (?, ?, ?, 300.0, 'INR', 'debit', 'expense', 'Misc', 'RevMerchant', 'rev-u2-1', ?, '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')",
                        (u2_acct, u2_id, today_iso, u2_log_id),
                    ).lastrowid)
                    conn.execute("UPDATE email_logs SET linked_txn_id = ? WHERE id = ?", (u2_rev_txn, u2_log_id))

                st, u2_put = u2("PUT", f"/api/transactions/{u2_rev_txn}", {"clear_review": True, "notes": "Checked"})
                self.assertEqual(st, 200)
                self.assertIsNotNone(u2_put["gamification"])
                ev_types = {e["event_type"] for e in u2_put["gamification"]["events"]}
                self.assertIn("review_item", ev_types)
                self.assertIn("review_zero", ev_types)

                # Editing the already-cleared txn does NOT re-award review_item XP
                st, u2_put2 = u2("PUT", f"/api/transactions/{u2_rev_txn}", {"clear_review": True, "notes": "Checked again"})
                self.assertEqual(st, 200)
                self.assertIsNone(u2_put2["gamification"])

                # Member POST /api/account-snapshots and POST /api/indmoney/refresh-prices award XP
                st, snap_res = u2("POST", "/api/account-snapshots", {"account_id": u2_acct, "month": month_iso, "balance": 15000.0})
                self.assertEqual(st, 201)
                self.assertIsNotNone(snap_res["gamification"])
                self.assertTrue(any(e["event_type"] == "snapshot" for e in snap_res["gamification"]["events"]))

                with patch("hearthledger.server.refresh_user_market_prices", return_value={"ok": True, "updated": 0}):
                    st, rp_res = u2("POST", "/api/indmoney/refresh-prices", {})
                self.assertEqual(st, 200)
                self.assertIsNotNone(rp_res["gamification"])
                self.assertTrue(any(e["event_type"] == "market_sync" for e in rp_res["gamification"]["events"]))

                # Admin POST /api/fx-rates/refresh awards market_sync XP
                with patch("hearthledger.server.refresh_fx_rates", return_value={"ok": True, "updated": {}}):
                    st, fx_res = u1("POST", "/api/fx-rates/refresh", {})
                self.assertEqual(st, 200)
                self.assertIsNotNone(fx_res["gamification"])
                self.assertTrue(any(e["event_type"] == "market_sync" for e in fx_res["gamification"]["events"]))

                # Account mark-paid transitions pending bill tied to account -> awards bill_paid
                st, card_res = u1("POST", "/api/accounts", {
                    "name": "Gamify Card",
                    "institution": "BankZ",
                    "account_type": "credit_card",
                    "owner_type": "personal",
                    "identifier": "4455",
                    "currency": "INR",
                })
                self.assertEqual(st, 201)
                card_id = int(card_res["id"])
                st, cb_res = u1("POST", "/api/bills", {
                    "biller_name": "Gamify Card Bill",
                    "total_amount_due": 2000.0,
                    "due_date": future_due,
                    "account_id": card_id,
                    "bill_type": "credit_card",
                    "is_shared": False,
                    "assigned_to_user_id": u1_id,
                })
                self.assertEqual(st, 201)
                st, amp = u1("POST", f"/api/accounts/{card_id}/mark-paid", {"paid_date": today_iso, "amount": 2000.0})
                self.assertEqual(st, 201)
                self.assertIsNotNone(amp["gamification"])
                self.assertTrue(any(e["event_type"] == "bill_paid" for e in amp["gamification"]["events"]))

                # Auto-match in billing.py match_transaction_to_bills triggers safe_record_gamification
                with db.write() as conn:
                    am_bill_id = int(conn.execute(
                        "INSERT INTO bills(account_id, biller_name, account_identifier, bill_type, total_amount_due, "
                        "paid_amount, due_date, assigned_to_user_id, is_shared, status, dedup_hash, created_at, updated_at) "
                        "VALUES (?, 'AcmeFiber', '7788', 'utility', 999.0, 0.0, ?, ?, 0, 'pending', 'am-bill-1', '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')",
                        (u2_acct, future_due, u2_id),
                    ).lastrowid)
                    am_txn_id = int(conn.execute(
                        "INSERT INTO transactions(account_id, owner_user_id, txn_date, amount, currency, direction, "
                        "category_type, category, merchant, description, dedup_hash, created_at, updated_at) "
                        "VALUES (?, ?, ?, 999.0, 'INR', 'debit', 'bill_payment', 'Bill Payment', 'AcmeFiber Broadband', 'Bill paid AcmeFiber 7788', 'am-tx-1', '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')",
                        (u2_acct, u2_id, today_iso),
                    ).lastrowid)
                matched = match_transaction_to_bills(db, am_txn_id, settings)
                self.assertTrue(any(m["bill_id"] == am_bill_id and m["status"] == "paid" for m in matched))
                u2_after_am = u2("GET", "/api/gamification")[1]
                self.assertTrue(any(e["event_type"] == "bill_paid" for e in u2_after_am["recent_events"]))

                # Admin POST /api/email-logs/{id}/review awards review_item
                with db.write() as conn:
                    adm_log_id = int(conn.execute(
                        "INSERT INTO email_logs(message_id, sender, subject, body_preview, status, needs_review, review_reason, created_at) "
                        "VALUES ('msg-adm-rev-1', 'alerts@bank.example', 'Adm Alert', 'body', 'transaction', 1, 'Check', '2027-01-01T00:00:00Z')"
                    ).lastrowid)
                st, rev_res = u1("POST", f"/api/email-logs/{adm_log_id}/review", {
                    "expected_json": {
                        "kind": "transaction",
                        "transaction": {
                            "txn_date": today_iso,
                            "amount": 100.0,
                            "currency": "INR",
                            "direction": "debit",
                            "category_type": "expense",
                            "category": "Misc",
                            "merchant": "CheckShop",
                            "description": "Checked",
                        },
                    },
                    "apply_to_ledger": False,
                })
                self.assertEqual(st, 200)
                self.assertIsNotNone(rev_res["gamification"])
                self.assertTrue(any(e["event_type"] == "review_item" for e in rev_res["gamification"]["events"]))

                # Cross-user bill-pay: user1 pays a shared bill assigned to user2 -> user1 delta withheld, user2 credited
                st, sb_res = u1("POST", "/api/bills", {
                    "biller_name": "Shared Water Bill",
                    "total_amount_due": 500.0,
                    "due_date": future_due,
                    "account_id": joint_acct,
                    "is_shared": True,
                    "assigned_to_user_id": u2_id,
                })
                self.assertEqual(st, 201)
                shared_bill_id = int(sb_res["id"])
                st, sb_paid = u1("POST", f"/api/bills/{shared_bill_id}/mark-paid", {"amount": 500.0})
                self.assertEqual(st, 200)
                self.assertEqual(sb_paid["status"], "paid")
                self.assertIsNone(sb_paid["gamification"])
                with db.read() as conn:
                    u2_bp_row = conn.execute(
                        "SELECT 1 FROM gamification_events WHERE user_id = ? AND dedup_key = ?",
                        (u2_id, f"bill_paid:{u2_id}:{shared_bill_id}"),
                    ).fetchone()
                self.assertIsNotNone(u2_bp_row)

                # UTC vs local IST month boundary: 2026-12-31T20:00:00+00:00 == 2027-01-01 01:30 IST -> 2027-01
                import os
                from hearthledger.gamification import _compute_challenge_current, _utc_to_local_month, get_gamification_snapshot

                with patch.dict(os.environ, {"TZ": "Asia/Kolkata"}):
                    self.assertEqual(_utc_to_local_month("2026-12-31T20:00:00+00:00"), "2027-01")
                    with db.write() as conn:
                        conn.execute(
                            "INSERT INTO bills(account_id, biller_name, account_identifier, bill_type, total_amount_due, "
                            "paid_amount, due_date, assigned_to_user_id, is_shared, status, paid_at, dedup_hash, created_at, updated_at) "
                            "VALUES (?, 'IST Boundary Utility', '8899', 'utility', 750.0, 750.0, '2026-12-28', ?, 1, 'paid', "
                            "'2026-12-31T20:00:00+00:00', 'ist-bill-1', '2026-12-20T00:00:00Z', '2026-12-31T20:00:00+00:00')",
                            (joint_acct, u1_id),
                        )
                        conn.execute(
                            "INSERT INTO budgets(category, monthly_limit, scope, owner_user_id, created_at, updated_at) "
                            "VALUES ('ISTBoundaryCat', 1000.0, 'personal', ?, '2026-12-31T20:00:00+00:00', '2026-12-31T20:00:00+00:00')",
                            (u2_id,),
                        )
                        conn.execute("UPDATE gamification_state SET last_budget_eval_month = NULL WHERE user_id = ?", (u2_id,))
                    # shared_bills_paid maps paid_at 2026-12-31T20:00:00+00:00 to IST 2027-01 (not 2026-12)
                    self.assertGreaterEqual(_compute_challenge_current(db, u1_id, "2027-01", "shared_bills_paid", {}), 1.0)
                    self.assertEqual(_compute_challenge_current(db, u1_id, "2026-12", "shared_bills_paid", {}), 0.0)
                    # Budget created at 2026-12-31T20:00:00+00:00 (2027-01 IST) must NOT trigger Budget Guardian for closed 2026-12
                    get_gamification_snapshot(db, u2_id, month="2027-01", today=date(2027, 1, 2))
                    with db.read() as conn:
                        bg_ev = conn.execute(
                            "SELECT 1 FROM gamification_events WHERE user_id = ? AND dedup_key = ?",
                            (u2_id, f"quest:{u2_id}:budget_guardian:2026-12"),
                        ).fetchone()
                    self.assertIsNone(bg_ev)
            finally:
                server.shutdown()
                server.server_close()
                db.close()


if __name__ == "__main__":
    unittest.main()
