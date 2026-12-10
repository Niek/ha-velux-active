"""Tests for local Netcom pairing and APK-compatible mDNS gateway discovery."""

from __future__ import annotations

import base64
import hashlib
import socket
import struct
import sys
import threading
import time
import types
from collections.abc import Callable

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import x25519
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from velux_active import pairing


def _pack(frame_type: int, payload: bytes = b"") -> bytes:
    return struct.pack("<HH", frame_type, len(payload)) + payload


def _recv_exact(conn: socket.socket, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        chunk = conn.recv(size - len(buf))
        if not chunk:
            raise EOFError("Client closed connection")
        buf.extend(chunk)
    return bytes(buf)


def _recv_frame(conn: socket.socket) -> tuple[int, bytes]:
    frame_type, size = struct.unpack("<HH", _recv_exact(conn, 4))
    return frame_type, _recv_exact(conn, size)


class _FakeGateway:
    """Loopback Netcom gateway server implementing the VELUX pairing protocol."""

    def __init__(
        self,
        *,
        gateway_key: bytes = bytes(range(32)),
        key_result: int = 0,
        challenge_result: int = 0,
        fragment: bool = False,
        send_close_ack: bool = True,
        ecdh_prefix: bool = False,
    ) -> None:
        self.gateway_key = gateway_key
        self.key_result = key_result
        self.challenge_result = challenge_result
        self.fragment = fragment
        self.send_close_ack = send_close_ack
        self.ecdh_prefix = ecdh_prefix
        self.connections = 0
        self.received_close = False
        self.received_key_id: bytes | None = None
        self.errors: list[Exception] = []

        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(5)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self) -> _FakeGateway:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._sock.close()
        self._thread.join(timeout=2.0)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            self.connections += 1
            with conn:
                conn.settimeout(2.0)
                try:
                    self._handle(conn)
                except Exception as err:  # pragma: no cover
                    self.errors.append(err)

    def _handle(self, conn: socket.socket) -> None:
        assert _recv_frame(conn) == (pairing.FRAME_PING, b"")
        conn.sendall(_pack(pairing.FRAME_PONG))

        ft, payload = _recv_frame(conn)
        assert (
            ft == pairing.FRAME_ECDH_REQUEST and len(payload) == 33 and payload[0] == 1
        )
        client_pub = x25519.X25519PublicKey.from_public_bytes(payload[1:])
        gw_priv = x25519.X25519PrivateKey.generate()
        gw_pub = gw_priv.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        conn.sendall(
            _pack(
                pairing.FRAME_ECDH_RESPONSE,
                (b"\x01" + gw_pub) if self.ecdh_prefix else gw_pub,
            )
        )

        aead = ChaCha20Poly1305(
            hashlib.sha512(gw_priv.exchange(client_pub)).digest()[:32]
        )
        tx = rx = 0

        def send_sec(inner: bytes, outer: int = pairing.FRAME_SECURE) -> None:
            nonlocal tx
            conn.sendall(
                _pack(
                    outer, aead.encrypt(bytes(4) + tx.to_bytes(8, "big"), inner, None)
                )
            )
            tx += 1

        def recv_sec() -> tuple[int, bytes]:
            nonlocal rx
            outer_ft, enc = _recv_frame(conn)
            assert outer_ft == pairing.FRAME_SECURE
            dec = aead.decrypt(bytes(4) + rx.to_bytes(8, "big"), enc, None)
            rx += 1
            inner_ft, inner_sz = struct.unpack_from("<HH", dec)
            assert len(dec) == 4 + inner_sz
            return inner_ft, dec[4:]

        ft, payload = recv_sec()
        assert (
            ft == pairing.FRAME_END_TO_END_KEY_REQUEST
            and len(payload) == 17
            and payload[0] == 0
        )
        key_id = self.received_key_id = payload[1:]

        if self.key_result != 0:
            send_sec(
                _pack(pairing.FRAME_END_TO_END_KEY_RESPONSE, bytes([self.key_result]))
            )
            return

        key_resp = _pack(
            pairing.FRAME_END_TO_END_KEY_RESPONSE, b"\x00" + self.gateway_key
        )
        if self.fragment:
            send_sec(key_resp[:10], pairing.FRAME_SECURE)
            send_sec(key_resp[10:], pairing.FRAME_SECURE_FRAG)
        else:
            send_sec(key_resp)

        assert recv_sec() == (pairing.FRAME_END_TO_END_NONCE_REQUEST, b"\x00")
        gw_nonce = bytes(range(16, 32))
        send_sec(_pack(pairing.FRAME_END_TO_END_NONCE_RESPONSE, gw_nonce))

        ft, payload = recv_sec()
        assert ft == pairing.FRAME_END_TO_END_CHALLENGE_REQUEST
        assert (
            payload
            == key_id + hashlib.sha512(key_id + self.gateway_key + gw_nonce).digest()
        )
        send_sec(
            _pack(
                pairing.FRAME_END_TO_END_CHALLENGE_RESPONSE,
                bytes([self.challenge_result]),
            )
        )
        if self.challenge_result != 0:
            return

        assert recv_sec() == (pairing.FRAME_CLOSE, b"")
        self.received_close = True
        if self.send_close_ack:
            send_sec(_pack(pairing.FRAME_CLOSE_ACK))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"gateway_key": bytes(range(32, 64))},
        {"fragment": True, "ecdh_prefix": True, "send_close_ack": False},
    ],
)
def test_retrieve_signing_key_success_variants(kwargs):
    with _FakeGateway(**kwargs) as gw:
        result = pairing.retrieve_signing_key(
            host="127.0.0.1", port=gw.port, timeout=5, socket_timeout=2.0
        )

    assert not gw.errors and gw.connections == 1 and gw.received_close
    assert gw.received_key_id is not None
    assert result.sign_key_id == base64.urlsafe_b64encode(gw.received_key_id).decode()
    assert result.hash_sign_key == base64.urlsafe_b64encode(gw.gateway_key).decode()


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [({"key_result": 3}, "key table full"), ({"challenge_result": 1}, "NOK")],
)
def test_retrieve_signing_key_never_retries_after_connect(kwargs, match):
    with _FakeGateway(**kwargs) as gw:
        started = time.monotonic()
        with pytest.raises(pairing.VeluxPairingError, match=match):
            pairing.retrieve_signing_key(
                host="127.0.0.1", port=gw.port, timeout=15, socket_timeout=2.0
            )
        elapsed = time.monotonic() - started

    assert not gw.errors and gw.connections == 1 and elapsed < 2.0


def test_connect_with_retry_waits_for_listener(monkeypatch: pytest.MonkeyPatch):
    attempts = 0
    fake_sock = types.SimpleNamespace(settimeout=lambda _: None)

    def fake_create_connection(_addr: object, timeout: float = 0) -> object:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise ConnectionRefusedError("listener not ready")
        return fake_sock

    monkeypatch.setattr(pairing.socket, "create_connection", fake_create_connection)
    monkeypatch.setattr(pairing.time, "sleep", lambda _: None)
    assert pairing._connect_with_retry("127.0.0.1", 25050, 5, 10.0) is fake_sock
    assert attempts == 3


_MAC = "70:ee:50:12:34:56"
_TOKEN = hashlib.sha1(bytes.fromhex("70ee50123456") + bytes([42])).digest()[:6].hex()


@pytest.mark.parametrize(
    ("svc", "props", "port", "expected"),
    [
        ("_netcom._tcp.local.", {"mac_address": _MAC.upper()}, 25055, 25055),
        (
            "_netcom._tcp.local.",
            {"mac_address": _MAC, "auth_version": "2"},
            25050,
            None,
        ),
        ("_netcom._tcp.local.", {"mac_address": "70:ee:50:aa:bb:cc"}, 25050, None),
        ("_hap._tcp.local.", {"na_cfg": "0", "na_tkn": _TOKEN}, 5001, 25050),
        ("_hap._tcp.local.", {"na_cfg": "", "id": _MAC.upper()}, 5001, 25050),
        ("_hap._tcp.local.", {"na_cfg": "1"}, 5001, None),
        ("_hap._tcp.local.", {"id": _MAC}, 5001, None),
        ("_hap._tcp.local.", {"na_cfg": "1", "id": _MAC}, 0, None),
    ],
)
def test_match_mdns_service_follows_apk_rules(svc, props, port, expected):
    assert pairing.match_mdns_service(svc, props, _MAC, port) == expected


async def test_async_discover_gateway_keyword_handler_and_ipv4(
    monkeypatch: pytest.MonkeyPatch,
):
    class _State:
        Added, Updated, Removed = "added", "updated", "removed"

    class _Info:
        def __init__(self, _svc: str, _name: str) -> None:
            self.port = 5001
            self.decoded_properties = {"na_cfg": "0", "id": _MAC}

        async def async_request(self, _zc: object, _timeout: int) -> bool:
            return True

        def parsed_scoped_addresses(self) -> list[str]:
            return ["fe80::1", "192.168.1.42"]

    class _Browser:
        def __init__(
            self, zc: object, _svcs: list[str], handlers: list[Callable[..., None]]
        ) -> None:
            handlers[0](
                zeroconf=zc,
                service_type="_hap._tcp.local.",
                name="VELUX._hap._tcp.local.",
                state_change="added",
            )

        async def async_cancel(self) -> None:
            pass

    zc_mod = types.ModuleType("zeroconf")
    zc_mod.ServiceStateChange = _State  # type: ignore[attr-defined]
    zc_async = types.ModuleType("zeroconf.asyncio")
    zc_async.AsyncServiceBrowser = _Browser  # type: ignore[attr-defined]
    zc_async.AsyncServiceInfo = _Info  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "zeroconf", zc_mod)
    monkeypatch.setitem(sys.modules, "zeroconf.asyncio", zc_async)

    assert await pairing.async_discover_gateway(object(), _MAC, timeout=1.0) == (
        "192.168.1.42",
        25050,
    )
