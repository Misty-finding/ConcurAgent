import unittest

from calc import clamp


class ClampTest(unittest.TestCase):
    def test_negative(self) -> None:
        self.assertEqual(clamp(-3), 0)

    def test_nonnegative(self) -> None:
        self.assertEqual(clamp(0), 0)
        self.assertEqual(clamp(5), 5)
