from collections import defaultdict
from collections.abc import Iterator
from itertools import count, repeat

import pytest

import pyspitsi.spi_tsi
from pyspitsi import SPITSI

HEADER_BYTES = 20
BUFFER_BYTES = 4096


class FakeFPGA:
    """Stand in for PyFtdi's controller and port, with testchipip's SPIToSerial behind.

    Like the FPGA, it ignores the low address bits of a write, and it stays silent after
    a frame that is too long or that CS cuts off before the whole reply is out.
    """

    def __init__(self) -> None:
        self.memory: defaultdict[int, int] = defaultdict(int)
        self.frames: list[tuple[int, int, int]] = []
        self.pending = b""
        self.selected = False
        self.is_open = False
        self.silent = False
        self.delay = 0  # zero bytes before each marker
        self.marker = 0x88
        self.flip: int | None = None  # address whose reads come back wrong
        self.short_reads: Iterator[int] = repeat(0)  # bytes missing
        self.error: BaseException | None = None

    def configure(self, url: str, frequency: float) -> None:
        self.url, self.frequency = url, frequency
        self.is_open = True

    def get_port(self, cs: int, mode: int) -> "FakeFPGA":
        assert (cs, mode) == (0, 0)
        return self

    def close(self) -> None:
        self.silent |= self.selected
        self.is_open = self.selected = False
        self.pending = b""

    def exchange(self, out: bytes, readlen: int, start: bool, stop: bool) -> bytes:
        if not self.is_open:
            raise OSError("FTDI controller not initialized")
        if self.error:
            raise self.error
        assert start != self.selected, "every frame holds CS low from start to stop"
        assert not stop or readlen > 0, "PyFtdi needs a byte to release CS"
        self.selected = not stop
        if start:
            self.pending += self.answer(out)
        reply, self.pending = self.pending[:readlen], self.pending[readlen:]
        self.silent |= stop and bool(self.pending)
        if self.silent:
            reply = b""
        return reply.ljust(readlen, b"\0")[: readlen - next(self.short_reads)]

    def answer(self, frame: bytes) -> bytes:
        command = int.from_bytes(frame[:4], "little")
        address = int.from_bytes(frame[4:12], "little")
        size = 4 * (int.from_bytes(frame[12:20], "little") + 1)
        self.frames.append((command, address, size))
        self.silent |= size > BUFFER_BYTES
        reply = b""
        if command:
            assert len(frame) == HEADER_BYTES + size
            self.memory.update(enumerate(frame[HEADER_BYTES:], address & ~3))
        else:
            assert address % 4 == 0 and len(frame) == HEADER_BYTES
            reply = bytes(
                self.memory[a] ^ (a == self.flip)
                for a in range(address, address + size)
            )
        return bytes(self.delay) + bytes([self.marker]) + reply

    def dump(self, address: int, size: int) -> bytes:
        return bytes(self.memory[a] for a in range(address, address + size))

    def fill(self, address: int, data: bytes) -> None:
        self.memory.update(enumerate(data, address))


@pytest.fixture
def fpga(monkeypatch: pytest.MonkeyPatch) -> FakeFPGA:
    fake = FakeFPGA()
    monkeypatch.setattr(pyspitsi.spi_tsi, "SpiController", lambda: fake)
    ticks = count(step=0.001)
    monkeypatch.setattr(pyspitsi.spi_tsi, "monotonic", lambda: next(ticks))
    return fake


@pytest.fixture
def tsi(fpga: FakeFPGA) -> SPITSI:
    return SPITSI("ftdi:///1", timeout=0.05)
