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
from hearthledger.imap_sync import process_email_message
from hearthledger.parser import parse_email_regex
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
