"""Run-time limits for the background shop/story tasks."""
import unittest

import run_limit


class RunLimitTests(unittest.TestCase):
    def test_zero_and_blank_mean_unlimited(self):
        for value in (0, '0', None, ''):
            with self.subTest(value=value):
                self.assertEqual(run_limit.minutes(value), 0)

    def test_minutes_are_validated(self):
        self.assertEqual(run_limit.minutes('45'), 45)
        with self.assertRaisesRegex(ValueError, '整数'):
            run_limit.minutes('abc')
        with self.assertRaisesRegex(ValueError, '0–1440'):
            run_limit.minutes(-1)
        with self.assertRaisesRegex(ValueError, '0–1440'):
            run_limit.minutes(run_limit.MAX_MINUTES + 1)

    def test_seconds_and_description(self):
        self.assertEqual(run_limit.seconds(30), 1800)
        self.assertEqual(run_limit.describe(0), '不限')
        self.assertEqual(run_limit.describe(30), '30 分钟')

    def test_expiry_uses_the_whole_budget(self):
        self.assertFalse(run_limit.expired(100, 0, now=10_000))
        self.assertFalse(run_limit.expired(100, 60, now=159.9))
        self.assertTrue(run_limit.expired(100, 60, now=160))
        self.assertTrue(run_limit.expired(100, 60, now=500))


if __name__ == '__main__':
    unittest.main()
