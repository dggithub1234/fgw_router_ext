"""Raw Telnet connection client for Altice / MEO FiberGateway with auto-retry logic."""

import asyncio
import logging
import re

_LOGGER = logging.getLogger(__name__)


class CannotConnect(Exception):
    """Raised when the router cannot be reached or returns no data."""


# Matches: | name | MAC | IP | expiry | port | ACTIVE
# Columns are restricted to a single line ([^|\r\n]) so a match can never
# span two table rows.
_DHCP_REGEX = re.compile(
    r"\|[^|\r\n]*\|\s*(?P<mac>(?:[0-9A-F]{2}[:-]){5}[0-9A-F]{2})\s*\|"
    r"[^|\r\n]*\|[^|\r\n]*\|\s*(?P<port>[^|\s]+)\s*\|\s*(?P<active>TRUE|FALSE)\b",
    re.IGNORECASE,
)


async def _read_until(reader, expect_bytes: bytes, timeout: int = 15) -> bytes:
    """Read from the stream until the expected sequence appears (case-insensitive)."""
    buffer = bytearray()
    expect_lower = expect_bytes.lower()

    while True:
        if expect_lower in buffer.lower():
            break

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

        # Step 3: password -> CLI prompt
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

        # Step 5: quit gracefully
        writer.write(b"quit\r\n")
        await writer.drain()
        return output

    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass


async def fetch_fgw_data(
    host, port, username, password, max_attempts: int = 5
) -> set[str]:
    """Return the set of active MAC addresses (AA:BB:CC:DD:EE:FF).

    Raises CannotConnect if no data could be fetched, so callers can tell
    "router unreachable" apart from "router reachable, no active devices".
    """
    output: bytes | None = None
    last_err: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            _LOGGER.debug(
                "Fetching FGW DHCP leases - attempt %d of %d", attempt, max_attempts
            )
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
        raise CannotConnect(
            f"No data from router after {max_attempts} attempt(s): {last_err}"
        )

    decoded = output.decode("utf-8", errors="ignore")
    _LOGGER.debug("Parsed data table response: %s", decoded)

    return {
        match.group("mac").upper().replace("-", ":")
        for match in _DHCP_REGEX.finditer(decoded)
        if match.group("active").lower() == "true"
    }
