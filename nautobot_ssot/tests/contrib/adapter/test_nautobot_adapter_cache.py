"""Tests for the ORMCache used by contrib.NautobotAdapter."""

from unittest import TestCase
from unittest.mock import MagicMock

from nautobot_ssot.jobs.examples import ExampleDataSource
from nautobot_ssot.tests.contrib.adapter.test_nautobot_adapter_logging import DemoAdapter
from nautobot_ssot.utils.cache import ORMCache


class TestNautobotAdapterCache(TestCase):
    """Unittests for the `cache` argument of `nautobot_ssot.contrib.adapter.NautobotAdapter`."""

    def test_creates_cache_when_not_given(self):
        adapter = DemoAdapter(job=ExampleDataSource(), sync=MagicMock())
        self.assertIsInstance(adapter.cache, ORMCache)

    def test_uses_given_cache(self):
        cache = ORMCache()
        adapter = DemoAdapter(job=ExampleDataSource(), sync=MagicMock(), cache=cache)
        self.assertIs(adapter.cache, cache)

    def test_adapters_can_share_a_cache(self):
        cache = ORMCache()
        first = DemoAdapter(job=ExampleDataSource(), sync=MagicMock(), cache=cache)
        second = DemoAdapter(job=ExampleDataSource(), sync=MagicMock(), cache=cache)
        self.assertIs(first.cache, second.cache)
