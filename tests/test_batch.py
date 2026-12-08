"""Tests for the asynchronous batch sender."""

import asyncio

import aiohttp
import pytest
from velux_active import batch
from velux_active.const import DEFAULT_TIMEOUT

KEY = "AAAAAAAAAAAAAAAAAAAAAA=="


class _Resp:
    def __init__(self, status=200, text='{"body":{}}'):
        self.status = status
        self.ok = 200 <= status < 300
        self._text = text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def text(self):
        return self._text


class _Session:
    def __init__(self, resp=None):
        self.payloads = []
        self.timeouts = []
        self._resp = resp or _Resp()

    def post(self, url, json=None, headers=None, timeout=None):
        self.payloads.append(json)
        self.timeouts.append(timeout)
        return self._resp


def _mgr(session, token_getter):
    m = batch.BatchCommandManager()
    m.setup(
        home_id="home1",
        bridge_id="bridge1",
        session=session,
        access_token_getter=token_getter,
        hash_sign_key=KEY,
        sign_key_id="kid",
        timezone="UTC",
    )
    return m


async def _token():
    return "tok"


async def test_command_queued_during_inflight_send_is_not_stranded():
    session = _Session()
    gate = asyncio.Event()

    async def slow_token():
        await gate.wait()  # hold the first send mid-flight
        return "tok"

    m = _mgr(session, slow_token)
    f1 = m.queue("m1", 100)
    await asyncio.sleep(0.16)  # first _send_batch is now blocked on slow_token
    f2 = m.queue("m2", 50)  # queued while the send is in flight
    gate.set()
    await asyncio.wait_for(asyncio.gather(f1, f2), timeout=2)  # both must resolve
    assert len(session.payloads) == 2


async def test_nonces_never_collide_across_two_sends_in_same_second():
    session = _Session()
    m = _mgr(session, _token)
    await asyncio.wait_for(m.queue("m1", 100), timeout=2)
    await asyncio.wait_for(m.queue("m2", 50), timeout=2)
    pairs = [
        (mod["timestamp"], mod["nonce"])
        for payload in session.payloads
        for mod in payload["home"]["modules"]
    ]
    assert len(set(pairs)) == len(pairs), pairs


async def test_force_flag_is_always_in_module_payload():
    session = _Session()
    m = _mgr(session, _token)
    await asyncio.wait_for(m.queue("m1", 50), timeout=2)
    module = session.payloads[0]["home"]["modules"][0]
    assert module["force"] is True


async def test_body_errors_propagate_as_batch_error():
    session = _Session(_Resp(text='{"body":{"errors":[{"code":28}]}}'))
    m = _mgr(session, _token)
    with pytest.raises(batch.BatchCommandError):
        await asyncio.wait_for(m.queue("m1", 100), timeout=2)


async def test_invalid_signing_key_resolves_future_instead_of_hanging():
    # An un-decodable Base64 key raises during payload build; the queued future
    # must still resolve (as BatchCommandError), not hang the service call.
    m = batch.BatchCommandManager()
    m.setup(
        home_id="h",
        bridge_id="b",
        session=_Session(),
        access_token_getter=_token,
        hash_sign_key="!!!not-base64!!!",
        sign_key_id="kid",
        timezone="UTC",
    )
    with pytest.raises(batch.BatchCommandError):
        await asyncio.wait_for(m.queue("m1", 100), timeout=2)


async def test_duplicate_module_command_resolves_superseded_future():
    session = _Session()
    m = _mgr(session, _token)
    f1 = m.queue("m1", 100)
    f2 = m.queue("m1", 50)
    await asyncio.wait_for(asyncio.gather(f1, f2), timeout=2)
    assert len(session.payloads) == 1
    assert session.payloads[0]["home"]["modules"][0]["target_position"] == 50
    assert isinstance(session.timeouts[0], aiohttp.ClientTimeout)
    assert session.timeouts[0].total == DEFAULT_TIMEOUT


async def test_async_cancel_fails_pending_futures_and_cancels_task():
    session = _Session()
    m = _mgr(session, _token)
    future = m.queue("m1", 100)
    await m.async_cancel()
    with pytest.raises(batch.BatchCommandError, match="integration unloaded"):
        await future
    assert m._task is None
    assert session.payloads == []


async def test_async_cancel_fails_inflight_batch_futures():
    session = _Session()
    in_flight = asyncio.Event()
    gate = asyncio.Event()

    async def slow_token():
        in_flight.set()
        await gate.wait()
        return "tok"

    m = _mgr(session, slow_token)
    future = m.queue("m1", 100)
    await asyncio.wait_for(in_flight.wait(), timeout=2)
    await m.async_cancel()
    with pytest.raises(batch.BatchCommandError, match="integration unloaded"):
        await future


async def test_timeout_error_has_readable_message():
    async def timed_out_token():
        raise TimeoutError()

    m = _mgr(_Session(), timed_out_token)
    with pytest.raises(batch.BatchCommandError, match="timed out"):
        await asyncio.wait_for(m.queue("m1", 100), timeout=2)
