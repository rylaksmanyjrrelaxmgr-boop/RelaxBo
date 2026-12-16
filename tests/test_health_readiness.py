import unittest

from health_state import is_ready, set_ready


class HealthReadinessTests(unittest.TestCase):
    def setUp(self):
        set_ready(False)

    def tearDown(self):
        set_ready(False)

    def test_process_starts_not_ready(self):
        self.assertFalse(is_ready())

    def test_ready_only_after_explicit_transition(self):
        set_ready(True)
        self.assertTrue(is_ready())

    def test_shutdown_clears_readiness(self):
        set_ready(True)
        set_ready(False)
        self.assertFalse(is_ready())


if __name__ == "__main__":
    unittest.main()
