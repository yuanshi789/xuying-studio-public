"""Run-scoped breaker for an explicit Gemini account-exhaustion response."""
from __future__ import annotations

import copy
import pathlib
import sys
import threading
import unittest
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from native_gemini_video_transport import NativeProviderHttpError
from safe_provider_error import provider_has_no_available_accounts
from server import Control, WorkflowContext
from run_store import RunnerError


CAPTURE = {
    'profile': 'bounded-json-provider-error-v1',
    'httpStatus': 503,
    'capture': 'projected',
    'error': {'message': 'No available Gemini accounts: no available accounts'},
}


class _Store:
    def __init__(self):
        self.state = {'status': 'running', 'stopRequested': False, 'modelCalls': 0}

    def update(self, _run_id, mutate, execution_id=None):
        mutate(self.state)
        return copy.deepcopy(self.state)


class ProviderUnavailableCircuitTests(unittest.TestCase):
    def test_only_explicit_no_available_gemini_accounts_trips(self):
        self.assertTrue(provider_has_no_available_accounts(CAPTURE))
        for status, message in ((503, 'service unavailable'), (502, 'bad gateway'),
                                (503, 'No available channel')):
            capture = {**CAPTURE, 'httpStatus': status,
                       'error': {'message': message}}
            self.assertFalse(provider_has_no_available_accounts(capture))

    def test_native_error_carries_safe_breaker_signal(self):
        error = NativeProviderHttpError(503, CAPTURE)
        self.assertEqual(error.code, 'MODEL_ERROR')
        self.assertTrue(error.provider_unavailable)
        self.assertLessEqual(len(error.message), 320)
        ordinary = NativeProviderHttpError(503, {**CAPTURE, 'error': {'message': 'temporary outage'}})
        self.assertFalse(ordinary.provider_unavailable)

    def test_breaker_blocks_only_future_model_reservations(self):
        control = Control()
        context = SimpleNamespace(control=control, store=_Store(), run_id='run',
                                  execution_id='execution', request={'maxModelCalls': 3})
        WorkflowContext.reserve_model_call(context)
        self.assertEqual(context.store.state['modelCalls'], 1)
        error = NativeProviderHttpError(503, CAPTURE)
        self.assertTrue(WorkflowContext.trip_provider_breaker(context, error))
        self.assertEqual(error.code, 'PROVIDER_UNAVAILABLE')
        self.assertEqual(str(error), error.message)
        with self.assertRaises(RunnerError) as caught:
            WorkflowContext.reserve_model_call(context)
        self.assertEqual(caught.exception.code, 'PROVIDER_UNAVAILABLE')
        self.assertEqual(context.store.state['modelCalls'], 1)

    def test_in_flight_request_is_not_cancelled_by_breaker(self):
        control = Control()
        entered, release = threading.Event(), threading.Event()

        def in_flight():
            entered.set()
            release.wait(1)
            return True

        thread = threading.Thread(target=in_flight)
        thread.start()
        self.assertTrue(entered.wait(1))
        control.trip_provider_breaker(SimpleNamespace(provider_unavailable=True))
        self.assertTrue(thread.is_alive())
        release.set()
        thread.join(1)
        self.assertFalse(thread.is_alive())


if __name__ == '__main__':
    unittest.main()
