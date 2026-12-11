"""
Unit tests verifying handle_breach uses in-memory state_map without opening DB connections.
"""

import pytest
from unittest.mock import patch
from app.services import evaluator as ev_mod
from app.services.evaluator import AlertEvaluatorService


@pytest.mark.asyncio
async def test_breach_uses_in_memory_state_map_without_db_query():
    svc = AlertEvaluatorService()
    ft = 1700000000000
    state_map = {
        ("BTCUSDT", "neg", ft): {"status": "breached", "last_rate": -2.5}
    }

    db_called = False

    def fail_if_called(_):
        nonlocal db_called
        db_called = True
        raise AssertionError("Should not open DB read connection when state_map is provided")

    with patch.object(ev_mod, "get_read_conn", fail_if_called):
        await svc.handle_breach(
            "BTCUSDT", -2.5, "neg", ft, 8, False,
            {"neg_threshold": -2.0, "tg_enabled": 0, "flashduty_enabled": 0},
            state_map,
        )

    assert db_called is False
