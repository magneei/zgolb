"""Run with .venv/bin/python -m unittest (needs influxdb-client and icecream)."""

import unittest
from unittest import mock

from influxdb_client.rest import ApiException
from urllib3.exceptions import MaxRetryError, ProtocolError, ReadTimeoutError

import retry


class RetryTest(unittest.TestCase):
    def setUp(self):
        for target in ("retry.time.sleep", "retry.ic"):
            patcher = mock.patch(target)
            setattr(self, target.split(".")[-1], patcher.start())
            self.addCleanup(patcher.stop)

    def slept(self):
        return [c.args[0] for c in self.sleep.call_args_list]

    def test_success_is_called_once_without_waiting(self):
        func = mock.Mock(return_value=12.5)
        self.assertEqual(retry.call(func), 12.5)
        self.assertEqual(func.call_count, 1)
        self.assertEqual(self.slept(), [])

    def test_none_result_is_returned_not_retried(self):
        # avg_measurement relies on "no data" staying "no data" (6 A failsafe)
        func = mock.Mock(return_value=None)
        self.assertIsNone(retry.call(func))
        self.assertEqual(func.call_count, 1)

    def test_recovers_from_503_and_dropped_connection(self):
        func = mock.Mock(side_effect=[ApiException(status=503), ProtocolError("reset"), 7.0])
        self.assertEqual(retry.call(func), 7.0)
        self.assertEqual(self.slept(), [1, 3])

    def test_lasting_outage_raises_the_original_error(self):
        errors = [ApiException(status=503) for _ in range(3)]
        func = mock.Mock(side_effect=errors)
        with self.assertRaises(ApiException) as caught:
            retry.call(func)
        self.assertIs(caught.exception, errors[-1])
        self.assertEqual(func.call_count, 3)

    def test_other_errors_are_raised_at_once(self):
        for error in (ApiException(status=401), ApiException(status=400), ApiException(status=0),
                      ReadTimeoutError(None, "/", "slow"), MaxRetryError(None, "/"), ValueError("bug")):
            func = mock.Mock(side_effect=error)
            with self.assertRaises(type(error)):
                retry.call(func)
            self.assertEqual(func.call_count, 1, error)
        self.assertEqual(self.slept(), [])


if __name__ == "__main__":
    unittest.main()
