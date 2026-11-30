"""Raw Telnet connection client for Altice / MEO FiberGateway with auto-retry logic."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import re

_LOGGER = logging.getLogger(__name__)


class CannotConnect(Exception):
    """The router could not be reached or returned no data."""


class InvalidAuth(CannotConnect):
    """The router rejected the username/password."""


class _LoginRejected(ConnectionError):
    """Internal: the router answered 'Login incorrect'."""


@dataclass(frozen=True, slots=True)
class FGWDevice:
    """One active entry of the router's DHCP table."""

    mac: str
    hostname: str = ""
    ip: str = ""
    port: str = ""


# Row layout: | Hostname | MAC | IPv4 | Expires | Port | Active | Type |
# Every column is limited to a single line so a match can never span two rows.
_DHCP_REGEX = re.compile(
    r"\|(?P<host>[^|\r\n]*)\|\s*(?P<mac>(?:[0-9A-F]{2}[:-]){5}[0-9A-F]{2})\s*\|"
    r"\s*(?P<ip>[^|\r\n]*?)\s*\|[^|\r\n]*\|\s*(?P<port>[^|\s]+)\s*\|"
    r"\s*(?P<active>TRUE|FALSE)\b",
    re.IGNORECASE,
)


def _parse_leases(text: str) -> dict[str, FGWDevice]:
    """Return active devices from the 'lan/dhcp/show' table, keyed by MAC."""
    devices: dict[str, FGWDevice] = {}
    for match in _DHCP_REGEX.finditer(text):
        if match.group("active").lower() != "true":
            continue
        mac = match.group("mac").upper().replace("-", ":")
        hostname = match.group("host").strip()
        previous = devices.get(mac)
        if previous and previous.hostname and not hostname:
            continue  # keep the entry that has a hostname
        devices[mac] = FGWDevice(
            mac=mac,
            hostname=hostname,
            ip=match.group("ip").strip(),
            port=match.group("port").strip(),
        )
    return devices


async def _read_until(reader, expect_bytes: bytes, timeout: int = 15) -> bytes:
    """Read until the expected sequence appears (case-insensitive)."""
    buffer = bytearray()
    expect_lower = expect_bytes.lower()

    while True:
        lowered = buffer.lower()
        if expect_lower in lowered:
            break
        if b"login incorrect" in lowered:
            # The router went back to "login:"; waiting for the CLI prompt is pointless.
            raise _LoginRejected("Router answered 'Login incorrect'.")

        try:
            chunk = await asyncio.wait_for(reader.read(4096), timeout=timeout)
        except asyncio.TimeoutError:
            _LOGGER.warning(
                "Telnet timeout while waiting for %s. Raw buffer so far:\n%s",
                expect_bytes,
                buffer.decode("utf-8", errors="ignore"),
            )
            raise ConnectionError("Timeout waiting for router terminal prompt.") from None

        if not chunk:
            _LOGGER.debug("Telnet stream closed prematurely by remote host.")
            raise ConnectionError("Telnet connection lost before expected prompt was found.")
        buffer.extend(chunk)

    return bytes(buffer)


async def _execute_dhcp_fetch(host, port, username, password) -> bytes | None:
    """Run a single telnet conversation that fetches the DHCP lease table."""
    connect = asyncio.open_connection(host, port)
    reader, writer = await asyncio.wait_for(connect, timeout=15)

    try:
        # Step 1: login prompt
        await _read_until(reader, b"login:")

        # Step 2: username -> password prompt
        writer.write(f"{username}\r\n".encode("utf-8"))
        await writer.drain()
        await _read_until(reader, b"password:")

        # Step 3: password -> CLI prompt (or "Login incorrect")
        writer.write(f"{password}\r\n".encode("utf-8"))
        await writer.drain()
        await _read_until(reader, b"cli> ")

        # Disable terminal paging for this session
        writer.write(b"system/terminal/pagesize --size=0\r\n")
        await writer.drain()
        await _read_until(reader, b"cli> ")

        # Step 4: retrieve leases
        writer.write(b"lan/dhcp/show\r\n")
        await writer.drain()
        output = await _read_until(reader, b"/cli> ")

        # Step 5: quit, then give the router a moment to close the session itself
        writer.write(b"quit\r\n")
        await writer.drain()
        try:
            await asyncio.wait_for(reader.read(), timeout=3)
        except Exception:  # noqa: BLE001
            pass
        return output

    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass


async def fetch_fgw_data(
    host, port, username, password, max_attempts: int = 5
) -> dict[str, FGWDevice]:
    """Return the active devices keyed by MAC (AA:BB:CC:DD:EE:FF).

    Raises InvalidAuth if the last attempt was a rejected login, and CannotConnect
    for any other failure, so callers can tell "router unreachable" apart from
    "router reachable, no active devices" (which returns an empty dict).
    """
    output: bytes | None = None
    last_err: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            _LOGGER.debug("Fetching FGW DHCP leases - attempt %d of %d", attempt, max_attempts)
            output = await _execute_dhcp_fetch(host, port, username, password)
            if output:
                break
        except Exception as err:  # noqa: BLE001
            last_err = err
            _LOGGER.debug("FGW fetch attempt %d/%d failed: %s", attempt, max_attempts, err)

        if attempt < max_attempts:
            # Let the router reset its internal connection state table
            await asyncio.sleep(3)

    if not output:
        if isinstance(last_err, _LoginRejected):
            raise InvalidAuth("Router rejected the login (check username and password).")
        raise CannotConnect(
            f"No data from router after {max_attempts} attempt(s): {last_err}"
        )

    decoded = output.decode("utf-8", errors="ignore")
    _LOGGER.debug("Parsed data table response: %s", decoded)
    return _parse_leases(decoded)
