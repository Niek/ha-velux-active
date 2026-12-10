"""Local Netcom pairing and mDNS discovery for VELUX ACTIVE gateways."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import socket
import struct
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import x25519
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

_LOGGER = logging.getLogger(__name__)

FRAME_PING = 0x0000
FRAME_PONG = 0x0001
FRAME_CLOSE = 0x0008
FRAME_CLOSE_ACK = 0x0009
FRAME_SECURE = 0x0200
FRAME_ECDH_REQUEST = 0x0201
FRAME_ECDH_RESPONSE = 0x0202
FRAME_SECURE_FRAG = 0x0203
FRAME_END_TO_END_NONCE_REQUEST = 0x020A
FRAME_END_TO_END_NONCE_RESPONSE = 0x020B
FRAME_END_TO_END_CHALLENGE_REQUEST = 0x020C
FRAME_END_TO_END_CHALLENGE_RESPONSE = 0x020D
FRAME_END_TO_END_KEY_REQUEST = 0x020E
FRAME_END_TO_END_KEY_RESPONSE = 0x020F

_SECURE_FRAME_TYPES = frozenset({FRAME_SECURE, FRAME_SECURE_FRAG})
NETCOM_PORT = 25050
MDNS_SERVICE_NETCOM = "_netcom._tcp.local."
MDNS_SERVICE_HAP = "_hap._tcp.local."


class VeluxPairingError(Exception):
    """Raised when local gateway pairing fails."""


@dataclass(slots=True)
class SigningKey:
    """VELUX gateway signing key pair."""

    sign_key_id: str
    hash_sign_key: str


class _NetcomSession:
    """Single TCP Netcom session with optional ChaCha20-Poly1305 framing."""

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._aead: ChaCha20Poly1305 | None = None
        self._tx = 0
        self._rx = 0

    def __enter__(self) -> _NetcomSession:
        return self

    def __exit__(self, *_: object) -> None:
        self._sock.close()

    def enable_encryption(self, shared_key: bytes) -> None:
        self._aead = ChaCha20Poly1305(shared_key)
        self._tx = self._rx = 0

    def send_frame(
        self, frame_type: int, payload: bytes = b"", *, secure: bool = False
    ) -> None:
        raw = _pack_frame(frame_type, payload)
        if secure:
            assert self._aead is not None
            enc = self._aead.encrypt(_nonce(self._tx), raw, None)
            self._tx += 1
            raw = _pack_frame(FRAME_SECURE, enc)
        self._sock.sendall(raw)

    def recv_frame(self, expected: frozenset[int], label: str) -> bytes:
        frame_type, size = struct.unpack("<HH", self._recv_exact(4))
        payload = self._recv_exact(size)
        if frame_type not in expected:
            raise VeluxPairingError(f"Expected {label}, got frame 0x{frame_type:04x}")
        return payload

    def recv_secure(self, expected_type: int, label: str) -> bytes:
        assert self._aead is not None
        buf = bytearray()
        inner_type = expected_total = None
        while True:
            enc = self.recv_frame(_SECURE_FRAME_TYPES, f"secure {label}")
            buf.extend(self._aead.decrypt(_nonce(self._rx), enc, None))
            self._rx += 1
            if expected_total is None:
                if len(buf) < 4:
                    raise VeluxPairingError(f"Decrypted {label} was too short")
                inner_type, size = struct.unpack_from("<HH", buf)
                expected_total = 4 + size
            if len(buf) > expected_total:
                raise VeluxPairingError(f"Decrypted {label} size mismatch")
            if len(buf) == expected_total:
                break
        if inner_type != expected_type:
            raise VeluxPairingError(
                f"Gateway returned unexpected {label} frame 0x{inner_type:04x}"
            )
        return bytes(buf[4:])

    def close_gracefully(self) -> None:
        try:
            self.send_frame(FRAME_CLOSE, secure=True)
            self._sock.settimeout(2.0)
            self.recv_secure(FRAME_CLOSE_ACK, "close ack")
        except Exception as err:
            _LOGGER.debug("Ignoring error waiting for Netcom CloseAck: %s", err)

    def _recv_exact(self, count: int) -> bytes:
        buf = bytearray()
        while len(buf) < count:
            chunk = self._sock.recv(count - len(buf))
            if not chunk:
                raise VeluxPairingError("Connection closed by gateway")
            buf.extend(chunk)
        return bytes(buf)


def matches_na_tkn(mac_address: str, token: str) -> bool:
    """Match a HomeKit ``na_tkn`` TXT value against ``mac_address`` (APK ``cz0``)."""
    mac = _parse_mac(mac_address)
    target = token.strip().lower()
    if mac is None or len(target) != 12:
        return False
    return any(
        hashlib.sha1(mac + bytes([i])).digest()[:6].hex() == target
        for i in range(1, 256)
    )


def match_mdns_service(
    service_type: str,
    properties: Mapping[str, str | None],
    gateway_id: str,
    port: int,
) -> int | None:
    """Return the Netcom port if an mDNS service matches ``gateway_id`` (APK ``or9``)."""
    target = gateway_id.strip().lower()
    if port <= 0 or not target:
        return None

    svc = service_type.rstrip(".").lower()
    if svc.startswith("_netcom._tcp"):
        if (properties.get("mac_address") or "").strip().lower() != target:
            return None
        if (properties.get("auth_version") or "").strip() == "2":
            _LOGGER.debug("Skipping SPAKE2+ Netcom service for %s", gateway_id)
            return None
        return port

    if svc.startswith("_hap._tcp") and "na_cfg" in properties:
        na_tkn = (properties.get("na_tkn") or "").strip()
        hap_id = (properties.get("id") or "").strip().lower()
        if (na_tkn and matches_na_tkn(target, na_tkn)) or hap_id == target:
            return NETCOM_PORT
    return None


async def async_discover_gateway(
    zeroconf_instance: Any, gateway_id: str, *, timeout: float = 5.0
) -> tuple[str, int] | None:
    """Discover a VELUX gateway's local IP and Netcom port via mDNS."""
    from zeroconf import ServiceStateChange
    from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo

    loop = asyncio.get_running_loop()
    result: asyncio.Future[tuple[str, int]] = loop.create_future()
    tasks: set[asyncio.Task[None]] = set()

    async def _resolve(service_type: str, name: str) -> None:
        info = AsyncServiceInfo(service_type, name)
        if not await info.async_request(zeroconf_instance, 3000):
            return
        port = match_mdns_service(
            service_type, info.decoded_properties, gateway_id, info.port or 0
        )
        if port is None:
            return
        addrs = info.parsed_scoped_addresses()
        host = next((a for a in addrs if ":" not in a), addrs[0] if addrs else None)
        if host and not result.done():
            _LOGGER.debug(
                "Discovered gateway %s via %s at %s:%d",
                gateway_id,
                service_type,
                host,
                port,
            )
            result.set_result((host, port))

    def _on_change(
        zeroconf: Any, service_type: str, name: str, state_change: Any
    ) -> None:
        if state_change in (ServiceStateChange.Added, ServiceStateChange.Updated):
            task = loop.create_task(_resolve(service_type, name))
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    browser = AsyncServiceBrowser(
        zeroconf_instance,
        [MDNS_SERVICE_NETCOM, MDNS_SERVICE_HAP],
        handlers=[_on_change],
    )
    try:
        return await asyncio.wait_for(result, timeout=timeout)
    except TimeoutError:
        return None
    finally:
        await browser.async_cancel()
        for task in list(tasks):
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def retrieve_signing_key(
    *,
    host: str,
    port: int = NETCOM_PORT,
    timeout: int = 30,
    socket_timeout: float = 10.0,
) -> SigningKey:
    """Wait for the local Netcom listener and retrieve a signing key."""
    sock = _connect_with_retry(host, port, timeout, socket_timeout)
    try:
        return _request_signing_key(sock)
    except VeluxPairingError:
        raise
    except Exception as err:
        raise VeluxPairingError(str(err) or type(err).__name__) from err


def _connect_with_retry(
    host: str, port: int, timeout: int, socket_timeout: float
) -> socket.socket:
    """Retry only TCP connect until the gateway opens its Netcom listener."""
    deadline = time.monotonic() + timeout
    last_error: OSError | None = None
    attempt = 0

    _LOGGER.debug("Waiting for VELUX gateway pairing listener at %s:%d", host, port)
    while (remaining := deadline - time.monotonic()) > 0:
        attempt += 1
        try:
            sock = socket.create_connection(
                (host, port), timeout=min(socket_timeout, 2.0, remaining)
            )
            sock.settimeout(socket_timeout)
            return sock
        except OSError as err:
            last_error = err
            _LOGGER.debug(
                "VELUX gateway connect attempt %d failed: %s: %s",
                attempt,
                type(err).__name__,
                err,
            )
        if (sleep_for := min(1.0, deadline - time.monotonic())) > 0:
            time.sleep(sleep_for)

    if last_error:
        raise VeluxPairingError(
            str(last_error) or type(last_error).__name__
        ) from last_error
    raise VeluxPairingError(f"Local Netcom listener did not appear on {host}:{port}")


def _request_signing_key(sock: socket.socket) -> SigningKey:
    key_id = uuid.uuid4().bytes
    with _NetcomSession(sock) as session:
        _perform_ecdh(session)
        gateway_key = _exchange_end_to_end_key(session, key_id)
        session.close_gracefully()
    return SigningKey(_b64(key_id), _b64(gateway_key))


def _perform_ecdh(session: _NetcomSession) -> None:
    session.send_frame(FRAME_PING)
    if session.recv_frame(frozenset({FRAME_PONG}), "pong"):
        raise VeluxPairingError("Pong had unexpected payload")

    private_key = x25519.X25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    session.send_frame(FRAME_ECDH_REQUEST, b"\x01" + public_key)
    gateway_pub = session.recv_frame(frozenset({FRAME_ECDH_RESPONSE}), "ECDH response")
    if len(gateway_pub) == 33 and gateway_pub[0] in (0, 1):
        gateway_pub = gateway_pub[1:]
    if len(gateway_pub) != 32:
        raise VeluxPairingError("ECDH response did not contain a 32-byte public key")

    secret = private_key.exchange(x25519.X25519PublicKey.from_public_bytes(gateway_pub))
    session.enable_encryption(hashlib.sha512(secret).digest()[:32])


def _exchange_end_to_end_key(session: _NetcomSession, key_id: bytes) -> bytes:
    session.send_frame(FRAME_END_TO_END_KEY_REQUEST, b"\x00" + key_id, secure=True)
    key_resp = session.recv_secure(FRAME_END_TO_END_KEY_RESPONSE, "key response")
    if not key_resp:
        raise VeluxPairingError("Gateway returned an empty key response")
    if key_resp[0] != 0:
        meanings = {1: "NOK", 2: "bad key id", 3: "key table full"}
        raise VeluxPairingError(
            f"Gateway rejected key request: {meanings.get(key_resp[0], f'code {key_resp[0]}')}"
        )
    if len(key_resp) != 33:
        raise VeluxPairingError("Gateway returned an unexpected key length")
    gateway_key = key_resp[1:]

    session.send_frame(FRAME_END_TO_END_NONCE_REQUEST, b"\x00", secure=True)
    nonce = session.recv_secure(FRAME_END_TO_END_NONCE_RESPONSE, "nonce response")
    if len(nonce) != 16:
        raise VeluxPairingError(
            f"Gateway returned unexpected nonce length ({len(nonce)})"
        )

    challenge = hashlib.sha512(key_id + gateway_key + nonce).digest()
    session.send_frame(
        FRAME_END_TO_END_CHALLENGE_REQUEST, key_id + challenge, secure=True
    )
    resp = session.recv_secure(
        FRAME_END_TO_END_CHALLENGE_RESPONSE, "challenge response"
    )
    if not resp:
        raise VeluxPairingError("Gateway returned an empty challenge response")
    if resp[0] != 0:
        meanings = {1: "NOK", 2: "bad key id"}
        raise VeluxPairingError(
            f"Gateway rejected key challenge: {meanings.get(resp[0], f'code {resp[0]}')}"
        )
    return gateway_key


def _pack_frame(frame_type: int, payload: bytes = b"") -> bytes:
    return struct.pack("<HH", frame_type, len(payload)) + payload


def _nonce(counter: int) -> bytes:
    return bytes(4) + counter.to_bytes(8, "big")


def _parse_mac(mac_address: str) -> bytes | None:
    parts = mac_address.strip().split(":")
    if len(parts) != 6 or any(len(p) != 2 for p in parts):
        return None
    try:
        return bytes.fromhex("".join(parts))
    except ValueError:
        return None


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii")
