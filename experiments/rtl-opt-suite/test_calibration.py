"""Small regression tests for calibration scoring, independent of EDA installs."""
import unittest
from decimal import Decimal as D

from calibration_report import accepts, changes, compare, score, winner
from calibrate import steps


def point(area, delay, power, slack=0):
    return dict(area=D(area), delay=D(delay), power=D(power), slack=D(slack))


class CalibrationTests(unittest.TestCase):
    def test_tie_is_not_reverse(self):
        self.assertEqual(compare('↓=↑', '↓↑↑'), ('持平差', [False,False,False]))
        self.assertEqual(compare('↓=↑', '↑↑↓'), ('反向', [True,False,True]))
        self.assertEqual(compare('===', '===')[0], '一致')

    def test_acceptance_and_dominance_differ(self):
        self.assertTrue(accepts('↓=↑'))
        self.assertFalse(accepts('=↓↓'))
        self.assertEqual(winner('↓=↑'), '取舍')
        self.assertEqual(winner('=↓↓'), '候选')
        self.assertEqual(winner('==='), '相同')

    def test_relative_threshold_and_slack(self):
        x = point(100, 100, 100, -10)
        y = point(98, 102, 97, -5)
        self.assertEqual(changes(x,y), '↓↑↓')
        self.assertEqual(changes(x,y,tol=2), '==↓')
        self.assertEqual(changes(x,y,slack=True), '↓↓↓')

    def test_denominators_and_decision_matrix(self):
        base = point(10,10,10)
        better = [base, point(9,9,9)]
        worse = [base, point(11,11,11)]
        rows = [dict(dc=x,local=y) for x in (better,worse) for y in (better,worse)]
        s=score(rows)
        self.assertEqual((s['n'],s['反向'],s['反向项'],s['同向项']),(4,2,6,6))
        self.assertEqual([s[k] for k in ('漏掉','误收','都接受','都拒绝')],[1,1,1,1])
        self.assertEqual(s['占优相反'],2)

    def test_only_big_divider_gets_fast_exception(self):
        self.assertIn('abc -fast -D 100',steps('divider_32bit','timed'))
        self.assertNotIn('abc -fast',steps('divider_32bit_ref','timed'))
        self.assertNotIn('-D 100',steps('add_sub','default'))
        self.assertIn('-flatten -noabc',steps('add_sub','full'))


if __name__ == '__main__':
    unittest.main()
