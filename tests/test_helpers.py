import unittest
from datetime import date, timedelta
from decimal import Decimal

from app import amount, summarize_plans, valid_iso_date


class FinanceHelperTests(unittest.TestCase):
    def test_amount_accepts_positive_values(self):
        self.assertEqual(amount("125.50"), Decimal("125.50"))

    def test_amount_rejects_zero_and_invalid_values(self):
        for value in ("0", "-2", "not-a-number", ""):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    amount(value)

    def test_valid_iso_date_returns_date(self):
        self.assertEqual(valid_iso_date("2026-12-07"), date(2026, 12, 7))

    def test_valid_iso_date_rejects_invalid_date(self):
        with self.assertRaises(ValueError):
            valid_iso_date("2026-02-30")

    def test_summarize_plans_skips_completed_and_sums_open_goals(self):
        today = date.today()
        plans = [
            {"id": 1, "goal": "Laptop", "target_amount": "1000", "target_date": (today + timedelta(days=10)).isoformat(), "is_completed": False},
            {"id": 2, "goal": "Trip", "target_amount": "500", "target_date": (today + timedelta(days=20)).isoformat(), "is_completed": True},
        ]

        upcoming, total = summarize_plans(plans, Decimal("250"))

        self.assertEqual(total, Decimal("1000"))
        self.assertEqual(len(upcoming), 1)
        self.assertEqual(upcoming[0]["goal"], "Laptop")
        self.assertEqual(upcoming[0]["coverage"], 25)


if __name__ == "__main__":
    unittest.main()
