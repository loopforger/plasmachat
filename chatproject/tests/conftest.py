"""Shared pytest fixtures and state cleanup for REST and WebSocket tests."""
import pytest

from chat.consumers import _message_rate_limiter
from chat.presence import reset_presence_backend


@pytest.fixture(autouse=True)
def _reset_inmemory_state():
    """Ensure rate-limiter buckets and in-memory presence counters do not leak across tests."""
    _message_rate_limiter._hits.clear()
    reset_presence_backend()
    yield
    _message_rate_limiter._hits.clear()
    reset_presence_backend()
