"""TSI over SPI through an FTDI chip."""

import sys
from contextlib import suppress
from os import PathLike
from time import monotonic

from pyftdi.spi import SpiController
from pyftdi.usbtools import UsbTools, UsbToolsError
from pyuartsi import (
    UARTTSI,
    Command,
    ProtocolError,
    TransportError,
    TransportTimeoutError,
)
from pyuartsi.uart_tsi import _HEADER, DEFAULT_CACHE_FLUSH_ADDRESS, WORD_BYTES

DEFAULT_FREQUENCY = 10e6
MAX_DATA_BYTES = 4096  # The FPGA buffers this much per frame (SPIToSerial maxBytes)
REPLY_MARKER = 0x88
POLL_BYTES = 64


class _SPITransport:
    """Send each PyUARTSI command as one SPI frame."""

    def __init__(self, timeout: float) -> None:
        """Prepare the transport before opening USB."""
        if not timeout > 0:
            raise ValueError("the timeout must be positive")
        self._timeout = timeout
        self._frame = b""
        self._reply = b""
        self._controller = SpiController()

    def open(self, url: str, frequency: float) -> None:
        """Open an FTDI interface as an SPI controller."""
        try:
            self._controller.configure(url, frequency=frequency)
            self._port = self._controller.get_port(cs=0, mode=0)
        except (OSError, UsbToolsError, ValueError) as error:
            ftdi = self._controller.ftdi
            # PyFtdi needs a port number to close and can fail while releasing it.
            if ftdi.is_connected and ftdi.port_index is not None:
                with suppress(OSError):
                    self._controller.close(freeze=True)
            if ftdi.is_connected:
                with suppress(OSError):
                    UsbTools.release_device(ftdi.usb_dev)
            raise TransportError(f"could not open {url!r}: {error}") from error

    def write_all(self, data: bytes) -> None:
        """Collect one header and its data, then send them as one frame."""
        self._frame += data
        if len(self._frame) < _HEADER.size:
            return
        command, _, last_word = _HEADER.unpack_from(self._frame)
        size = (last_word + 1) * WORD_BYTES
        if command not in (Command.READ, Command.WRITE):
            raise ProtocolError(f"unknown TSI command {command}")
        is_write = command == Command.WRITE
        expected = _HEADER.size + (size if is_write else 0)
        if size > MAX_DATA_BYTES or len(self._frame) > expected:
            raise ProtocolError("an SPI frame is one command of at most 4 KiB")
        if len(self._frame) == expected:
            self._reply = self._transfer(self._frame, 0 if is_write else size)
            self._frame = b""

    def read_exact(self, size: int) -> bytes:
        """Return the reply of the last frame, which must have ``size`` bytes."""
        reply, self._reply = self._reply, b""
        if len(reply) != size:
            raise ProtocolError(f"the reply has {len(reply)} bytes, not {size}")
        return reply

    def close(self) -> None:
        """Close the FTDI interface, which also releases CS.

        An error here is dropped if it would hide the one that led here.
        """
        earlier = sys.exc_info()[1]
        try:
            self._controller.close()
        except OSError as error:
            if earlier is None:
                raise TransportError(f"could not close the port: {error}") from error

    def _transfer(self, frame: bytes, size: int) -> bytes:
        """Send a frame with CS held low and return its ``size`` reply bytes."""
        try:
            deadline = monotonic() + self._timeout
            reply = b""
            while not reply:
                reply = self._clock(POLL_BYTES, frame).lstrip(b"\0")
                frame = b""
                if not reply and monotonic() > deadline:
                    raise TransportTimeoutError("timed out waiting for the SPI reply")
            if reply[0] != REPLY_MARKER:
                raise TransportError(f"SPI reply starts with {reply[0]:#x}, not 0x88")
            # PyFtdi needs at least one byte to send the command that releases CS.
            reply += self._clock(max(1 + size - len(reply), 1), stop=True)
            return reply[1 : 1 + size]
        except BaseException as error:
            self.close()
            if isinstance(error, (OSError, TransportError)):
                message = f"{error}, program the FPGA again"
                if isinstance(error, TimeoutError):
                    raise TransportTimeoutError(message) from error
                raise TransportError(message) from error
            raise

    def _clock(self, size: int, frame: bytes = b"", stop: bool = False) -> bytes:
        data = self._port.exchange(frame, size, start=bool(frame), stop=stop)
        if len(data) != size:
            raise TransportError(f"short SPI read, {len(data)} of {size} bytes")
        return bytes(data)


class SPITSI(UARTTSI):
    """Access device memory through SPI TSI."""

    def __init__(
        self,
        url: str,
        frequency: float = DEFAULT_FREQUENCY,
        cflush_addr: int | str = DEFAULT_CACHE_FLUSH_ADDRESS,
        timeout: float = 10.0,
    ) -> None:
        """Open the FTDI interface at a PyFtdi ``url``."""
        self._spi = _SPITransport(timeout)
        super().__init__(url, 0, cflush_addr, timeout, transport=self._spi)
        self._spi.open(url, frequency)

    def _write_header(self, command: Command, address: int, size: int) -> None:
        # A new header could become data for an interrupted write.
        if self._spi._frame:
            raise TransportError("an earlier command failed, program the FPGA again")
        super()._write_header(command, address, size)

    def _read_bytes(self, address: int, size: int) -> bytes:
        skip = address % WORD_BYTES
        end = address + size
        data = bytearray()
        for start in range(address - skip, end, MAX_DATA_BYTES):
            data += super()._read_bytes(start, min(end - start, MAX_DATA_BYTES))
        return bytes(data[skip:])

    def _write_bytes(self, address: int, data: bytes) -> None:
        if address % WORD_BYTES:
            raise ValueError("a write must start on a word boundary")
        for offset in range(0, len(data), MAX_DATA_BYTES):
            chunk = data[offset : offset + MAX_DATA_BYTES]
            super()._write_bytes(address + offset, chunk)

    def load_elf(
        self,
        filename: str | PathLike[str],
        check: bool = False,
        show_progress: bool = False,
        chunk_size: int = MAX_DATA_BYTES,
    ) -> None:
        """Load an ELF file as PyUARTSI does, in pieces of one whole frame."""
        super().load_elf(filename, check, show_progress, chunk_size)
