"""Shared test fixtures."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from adapters.mock import MockBackend
from config.settings import Settings
from core.bootstrap import System, build_system


class SystemTestCase(unittest.IsolatedAsyncioTestCase):
    """Builds a fully wired system on a MockBackend with a temp logs directory."""

    settings_overrides: dict = {}

    def make_system(self, approval_handler=None, backend=None, **overrides) -> System:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        kwargs = dict(logs_dir=Path(self._tmp.name), action_delay=0.0, move_duration=0.0,
                      type_interval=0.0, approval_timeout=2.0)
        kwargs.update(self.settings_overrides)
        kwargs.update(overrides)
        self.system = build_system(
            Settings(**kwargs), backend or MockBackend(), approval_handler=approval_handler
        )
        self.backend: MockBackend = self.system.backend  # type: ignore[assignment]
        return self.system
