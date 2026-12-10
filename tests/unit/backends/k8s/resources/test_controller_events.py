"""Exercise the standalone controller emitter without SDK credential discovery."""

import datetime
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

_EVENTS_PATH = Path(__file__).resolve().parents[5] / "src/seekr_chain/backends/k8s/resources/controller/events.py"
_SPEC = importlib.util.spec_from_file_location("controller_events_under_test", _EVENTS_PATH)
events = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(events)


class EventRecorder:
    def __init__(self):
        self.events = []

    def create_namespaced_event(self, *, namespace, body):
        self.events.append(body)


class FixedClock:
    def __init__(self, now):
        self._now = now

    def now(self, tz):
        return self._now.astimezone(tz)


class TestControllerEvents:
    @pytest.mark.parametrize("reason", ["StepSucceeded", "WorkflowSucceeded"])
    @pytest.mark.parametrize(
        ("microsecond", "expected"),
        [
            (0, "2026-12-09T21:48:15.000000Z"),
            (123456, "2026-12-09T21:48:15.123456Z"),
        ],
    )
    def test_success_events_always_include_six_fractional_digits(self, monkeypatch, reason, microsecond, expected):
        api = EventRecorder()
        now = datetime.datetime(2026, 12, 9, 21, 48, 15, microsecond, tzinfo=datetime.timezone.utc)
        monkeypatch.setattr(
            events,
            "datetime",
            SimpleNamespace(datetime=FixedClock(now), timezone=datetime.timezone),
        )

        events.emit_event(
            api,
            namespace="synthetic-namespace",
            workflow_id="synthetic-workflow",
            job_uid="synthetic-uid",
            reason=reason,
            message="Synthetic completion",
        )

        assert len(api.events) == 1
        assert api.events[0]["eventTime"] == expected
        assert api.events[0]["reason"] == reason
