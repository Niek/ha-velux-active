"""Regression tests for the shared gateway-pairing flow."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from velux_active import config_flow
from velux_active.api import VeluxActiveCannotConnect
from velux_active.pairing import NETCOM_PORT, SigningKey, VeluxPairingError

HOMESDATA = {
    "body": {
        "homes": [
            {
                "id": "home1",
                "name": "Home",
                "modules": [
                    {"id": "70:ee:50:12:34:56", "name": "Gateway", "type": "NXG"}
                ],
            }
        ]
    }
}


async def test_initial_flow_selects_sole_gateway():
    flow = config_flow.VeluxActiveConfigFlow()
    flow._client = SimpleNamespace(
        async_get_raw_homesdata=AsyncMock(return_value=HOMESDATA)
    )
    flow.async_step_pair = AsyncMock(return_value={"step_id": "pair"})

    result = await flow.async_step_select_gateway()

    assert result == {"step_id": "pair"}
    assert flow._pair_home_id == "home1"
    assert flow._pair_gateway_id == "70:ee:50:12:34:56"


async def test_options_flow_selects_sole_gateway(monkeypatch: pytest.MonkeyPatch):
    client = SimpleNamespace(async_get_raw_homesdata=AsyncMock(return_value=HOMESDATA))
    monkeypatch.setattr(
        config_flow, "VeluxActiveClient", lambda *args, **kwargs: client
    )

    flow = config_flow.VeluxActiveOptionsFlow()
    flow.hass = SimpleNamespace(session=object())
    flow.config_entry = SimpleNamespace(
        data={"username": "user", "password": "pass"},
        options={},
    )
    flow.async_step_pair = AsyncMock(return_value={"step_id": "pair"})

    result = await flow.async_step_select_gateway()

    assert result == {"step_id": "pair"}
    assert flow._pair_home_id == "home1"
    assert flow._pair_gateway_id == "70:ee:50:12:34:56"


async def test_pairing_connection_error_is_reported():
    flow = config_flow.VeluxActiveConfigFlow()
    flow._client = SimpleNamespace(
        async_get_raw_homesdata=AsyncMock(
            side_effect=VeluxActiveCannotConnect("offline")
        )
    )

    result = await flow.async_step_select_gateway()

    assert result["step_id"] == "select_gateway"
    assert result["errors"] == {"base": "pairing_failed"}


async def test_pair_step_auto_triggers_and_prefills_mdns_host():
    client = SimpleNamespace(async_trigger_retrieve_key=AsyncMock())
    flow = config_flow.VeluxActiveConfigFlow()
    flow._client = client
    flow._pair_home_id = "home1"
    flow._pair_gateway_id = "70:ee:50:12:34:56"
    flow._async_discover_pairing_gateway = AsyncMock(
        return_value=("192.0.2.50", NETCOM_PORT)
    )

    result = await flow.async_step_pair()

    client.async_trigger_retrieve_key.assert_awaited_once_with(
        "home1", "70:ee:50:12:34:56"
    )
    assert result["step_id"] == "pair"
    assert result["errors"] == {}
    assert flow._pair_triggered is True
    assert flow._pair_gateway_host == "192.0.2.50"


async def test_pair_step_discovers_gateway_on_submit_when_host_blank():
    flow = config_flow.VeluxActiveConfigFlow()
    flow._username = "user"
    flow._entry_data = {"username": "user", "password": "pass"}
    flow._pair_home_id = "home1"
    flow._pair_gateway_id = "70:ee:50:12:34:56"
    flow._pair_gateway_host = (
        "192.0.2.10"  # Clearing suggested host forces rediscovery.
    )
    flow._pair_triggered = True
    flow._async_discover_pairing_gateway = AsyncMock(return_value=("192.0.2.99", 25055))
    flow._async_retrieve_pairing_key = AsyncMock(
        return_value=SigningKey(sign_key_id="key-id", hash_sign_key="hash-key")
    )

    result = await flow.async_step_pair({})

    flow._async_discover_pairing_gateway.assert_awaited_once()
    flow._async_retrieve_pairing_key.assert_awaited_once_with("192.0.2.99", 25055)
    assert result == {
        "type": "create_entry",
        "title": "user",
        "data": {
            "username": "user",
            "password": "pass",
            "hash_sign_key": "hash-key",
            "sign_key_id": "key-id",
            "sign_key_gateway_id": "70:ee:50:12:34:56",
        },
    }


async def test_pair_step_reports_gateway_not_found_when_mdns_misses():
    flow = config_flow.VeluxActiveConfigFlow()
    flow._pair_home_id = "home1"
    flow._pair_gateway_id = "70:ee:50:12:34:56"
    flow._pair_triggered = True
    flow._async_discover_pairing_gateway = AsyncMock(return_value=None)

    result = await flow.async_step_pair({"gateway_host": ""})

    assert result["step_id"] == "pair"
    assert result["errors"] == {"base": "gateway_not_found"}


async def test_pair_step_supports_manual_host_and_resend_trigger():
    client = SimpleNamespace(async_trigger_retrieve_key=AsyncMock())
    flow = config_flow.VeluxActiveConfigFlow()
    flow._client = client
    flow._username = "user"
    flow._entry_data = {"username": "user", "password": "pass"}
    flow._pair_home_id = "home1"
    flow._pair_gateway_id = "70:ee:50:12:34:56"
    flow._pair_triggered = True
    flow._async_retrieve_pairing_key = AsyncMock(
        side_effect=VeluxPairingError("timeout")
    )

    failed = await flow.async_step_pair({"gateway_host": " 192.0.2.1 "})
    assert failed["step_id"] == "pair"
    assert failed["errors"] == {"base": "pairing_failed"}
    flow._async_retrieve_pairing_key.assert_awaited_once_with("192.0.2.1", NETCOM_PORT)

    # User checks resend_trigger on retry to re-trigger cloud pairing mode.
    retriggered = await flow.async_step_pair(
        {"gateway_host": "192.0.2.1", "resend_trigger": True}
    )
    assert retriggered["step_id"] == "pair"
    assert retriggered["errors"] == {}
    client.async_trigger_retrieve_key.assert_awaited_once_with(
        "home1", "70:ee:50:12:34:56"
    )


async def test_pairing_key_retrieval_passes_host_and_port_by_keyword(
    monkeypatch: pytest.MonkeyPatch,
):
    signing_key = SigningKey(sign_key_id="key-id", hash_sign_key="hash-key")
    retrieved: list[tuple[str, int]] = []

    def retrieve_signing_key(*, host: str, port: int):
        retrieved.append((host, port))
        return signing_key

    async def async_add_executor_job(target, *args):
        return target(*args)

    monkeypatch.setattr(config_flow, "retrieve_signing_key", retrieve_signing_key)
    flow = config_flow.VeluxActiveConfigFlow()
    flow.hass = SimpleNamespace(async_add_executor_job=async_add_executor_job)

    result = await flow._async_retrieve_pairing_key("192.0.2.1", 25055)

    assert result == signing_key
    assert retrieved == [("192.0.2.1", 25055)]


async def test_options_flow_returns_automatically_retrieved_keys():
    flow = config_flow.VeluxActiveOptionsFlow()
    flow._pair_home_id = "home1"
    flow._pair_gateway_id = "70:ee:50:12:34:56"
    flow._pair_triggered = True
    flow._async_retrieve_pairing_key = AsyncMock(
        return_value=SigningKey(sign_key_id="key-id", hash_sign_key="hash-key")
    )

    result = await flow.async_step_pair({"gateway_host": "192.0.2.1"})

    assert result == {
        "type": "create_entry",
        "title": "",
        "data": {
            "hash_sign_key": "hash-key",
            "sign_key_id": "key-id",
            "sign_key_gateway_id": "70:ee:50:12:34:56",
        },
    }


async def test_options_keys_step_prefers_options_over_empty_data():
    flow = config_flow.VeluxActiveOptionsFlow()
    flow.config_entry = SimpleNamespace(
        data={"hash_sign_key": "", "sign_key_id": ""},
        options={"hash_sign_key": "opt-key", "sign_key_id": "opt-id"},
    )

    result = await flow.async_step_keys()

    assert result["step_id"] == "keys"
    defaults = result["data_schema"]({})
    assert defaults == {"hash_sign_key": "opt-key", "sign_key_id": "opt-id"}


async def test_options_skip_clears_gateway_binding():
    flow = config_flow.VeluxActiveOptionsFlow()

    result = await flow.async_step_init(
        {"pairing_method": config_flow.PAIRING_METHOD_SKIP}
    )

    assert result == {
        "type": "create_entry",
        "title": "",
        "data": {
            "hash_sign_key": "",
            "sign_key_id": "",
            "sign_key_gateway_id": "",
        },
    }
