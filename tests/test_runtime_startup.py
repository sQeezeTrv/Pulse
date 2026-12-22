"""Regression tests for libobs startup rollback."""

import pytest

pytest.importorskip("pylibobs")

import pulse.engine.runtime as runtime_module


class PartiallyStartedContext:
    def __init__(self, **_kwargs):
        self.shutdown_called = False
        self.failed_modules = []

    def startup(self):
        # Simulate obs_startup() succeeding before a later startup step fails.
        raise RuntimeError("startup failed after partial initialization")

    def shutdown(self):
        self.shutdown_called = True


def test_startup_failure_attempts_context_shutdown_and_clears_reference(monkeypatch):
    context = PartiallyStartedContext()
    monkeypatch.setattr(runtime_module, "OBSContext", lambda **kwargs: context)
    monkeypatch.setattr(runtime_module.paths, "libobs_config_dir", lambda: "/tmp/pulse-test")

    runtime = runtime_module.ObsRuntime.__new__(runtime_module.ObsRuntime)
    runtime.config = object()
    runtime.context = None
    runtime._started = False

    with pytest.raises(RuntimeError, match="startup failed after partial initialization"):
        runtime.start()

    assert context.shutdown_called
    assert runtime.context is None
    assert not runtime.started
