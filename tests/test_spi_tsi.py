import random
from itertools import chain, repeat
from unittest.mock import Mock

import pytest
from conftest import FakeFPGA
from pyftdi.ftdi import Ftdi
from pyftdi.usbtools import UsbTools
from pyuartsi import (
    Command,
    ProtocolError,
    TransportError,
    TransportTimeoutError,
)
from usb.core import Device  # type: ignore[import-untyped]

from pyspitsi import SPITSI

BASE = 0x80000000
SIZES = [1, 4, 43, 44, 48, 4092, 4095, 4096, 4097, 4100, 3 * 4096 + 5]


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("skip", [0, 1, 3, 4, 4093])
def test_reads(fpga: FakeFPGA, tsi: SPITSI, skip: int, size: int) -> None:
    data = random.Random(size).randbytes(size)
    fpga.fill(BASE + skip, data)
    assert tsi.read_bytes(BASE + skip, size) == data


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("skip", [0, 4, 4092])
def test_writes(fpga: FakeFPGA, tsi: SPITSI, skip: int, size: int) -> None:
    data = random.Random(size).randbytes(size)
    fpga.fill(BASE + skip - 4, b"\x55" * (size + 11))
    tsi.write_bytes(BASE + skip, data)
    padded = data + b"\xff" * (-size % 4)
    expected = b"\x55" * 4 + padded + b"\x55" * 4
    assert fpga.dump(BASE + skip - 4, len(expected)) == expected


def test_frames_are_filled_from_the_start(fpga: FakeFPGA, tsi: SPITSI) -> None:
    tsi.write_bytes(BASE + 4092, bytes(4104))
    tsi.read_bytes(BASE + 4095, 4098)
    pieces = [(BASE + 4092, 4096), (BASE + 8188, 8)]
    assert fpga.frames == [(c, *piece) for c in (1, 0) for piece in pieces]


def test_unaligned_write_is_refused(fpga: FakeFPGA, tsi: SPITSI) -> None:
    with pytest.raises(ValueError, match="word boundary"):
        tsi.write_bytes(BASE + 1, b"abc")
    assert not fpga.frames


@pytest.mark.parametrize("command", [0, 1])
def test_frame_over_4_kib_is_refused(fpga: FakeFPGA, tsi: SPITSI, command: int) -> None:
    header = command.to_bytes(4, "little") + BASE.to_bytes(8, "little")
    with pytest.raises(ProtocolError, match="at most 4 KiB"):
        tsi._spi.write_all(header + (1024).to_bytes(8, "little"))
    assert not fpga.frames


def test_overlong_write_is_refused(fpga: FakeFPGA, tsi: SPITSI) -> None:
    read_word = bytes(4) + BASE.to_bytes(8, "little") + bytes(8)
    for _ in range(2):
        with pytest.raises(ProtocolError, match="one command"):
            tsi._spi.write_all(read_word + b"more")
    assert not fpga.frames


def test_unknown_command_is_refused(fpga: FakeFPGA, tsi: SPITSI) -> None:
    with pytest.raises(ProtocolError, match="unknown TSI command 2"):
        tsi._spi.write_all((2).to_bytes(4, "little") + bytes(16))
    assert not fpga.frames


def test_read_exact_needs_the_whole_reply(tsi: SPITSI) -> None:
    tsi._spi.write_all(bytes(4) + BASE.to_bytes(8, "little") + bytes(8))
    with pytest.raises(ProtocolError, match="4 bytes, not 8"):
        tsi._spi.read_exact(8)


@pytest.mark.parametrize("delay", [1, 63, 64, 1000])
def test_late_reply(fpga: FakeFPGA, tsi: SPITSI, delay: int) -> None:
    fpga.delay = delay
    data = b"\0\x88" * 50
    tsi.write_bytes(BASE, data)
    assert tsi.read_bytes(BASE, 100) == data


def test_reply_after_the_timeout(fpga: FakeFPGA, tsi: SPITSI) -> None:
    fpga.delay = 1 << 20
    with pytest.raises(TransportTimeoutError, match="program the FPGA again"):
        tsi.read_word(BASE)


def test_reply_in_the_last_poll(
    fpga: FakeFPGA, tsi: SPITSI, monkeypatch: pytest.MonkeyPatch
) -> None:
    fpga.delay = 64
    fpga.fill(BASE, b"\x01")
    monkeypatch.setattr("pyspitsi.spi_tsi.monotonic", Mock(side_effect=[0, 0.05, 0.06]))
    assert tsi.read_word(BASE) == 1


@pytest.mark.parametrize("timeout", [0, -1, float("nan")])
def test_wrong_timeout(fpga: FakeFPGA, timeout: float) -> None:
    with pytest.raises(ValueError, match="must be positive"):
        SPITSI("ftdi:///1", timeout=timeout)


def test_cut_frame_leaves_the_port_silent(fpga: FakeFPGA, tsi: SPITSI) -> None:
    fpga.delay = 1 << 20
    with pytest.raises(TransportTimeoutError):
        tsi.read_word(BASE)
    assert not fpga.is_open
    fpga.delay = 0
    with pytest.raises(TransportTimeoutError):
        SPITSI("ftdi:///1", timeout=0.05).read_word(BASE)


@pytest.mark.parametrize("before", [0, 1, 2])
def test_short_read(fpga: FakeFPGA, tsi: SPITSI, before: int) -> None:
    fpga.delay = 64
    fpga.short_reads = chain(repeat(0, before), [1], repeat(0))
    with pytest.raises(TransportError, match="short SPI read"):
        tsi.read_bytes(BASE, 4096)
    assert not fpga.is_open


def test_wrong_marker(fpga: FakeFPGA, tsi: SPITSI) -> None:
    fpga.marker = 0x80
    fpga.fill(BASE, b"\x88\x01\x02\x03")
    with pytest.raises(TransportError, match="starts with 0x80"):
        tsi.read_word(BASE)
    assert not fpga.is_open


@pytest.mark.parametrize("error", [OSError("USB error"), KeyboardInterrupt()])
def test_failure_closes_the_port(
    fpga: FakeFPGA, tsi: SPITSI, error: BaseException
) -> None:
    fpga.error = error
    kind = TransportError if isinstance(error, OSError) else KeyboardInterrupt
    with pytest.raises(kind):
        tsi.write_word(BASE, 1)
    assert not fpga.is_open


def test_no_frame_after_a_failed_close(
    fpga: FakeFPGA, tsi: SPITSI, monkeypatch: pytest.MonkeyPatch
) -> None:
    fpga.delay = 1 << 20
    monkeypatch.setattr(fpga, "close", Mock(side_effect=OSError("close failed")))
    with pytest.raises(TransportTimeoutError):
        tsi.read_word(BASE)
    fpga.pending, fpga.selected = b"\x88late", False
    with pytest.raises(TransportError, match="an earlier command failed"):
        tsi.read_word(BASE)
    assert len(fpga.frames) == 1


@pytest.mark.parametrize("error", [KeyboardInterrupt, ProtocolError])
def test_failed_close_hides_nothing(
    fpga: FakeFPGA,
    tsi: SPITSI,
    monkeypatch: pytest.MonkeyPatch,
    error: type[BaseException],
) -> None:
    monkeypatch.setattr(fpga, "close", Mock(side_effect=OSError("close failed")))
    with pytest.raises(error), tsi:
        raise error


def test_failed_close_is_reported(
    fpga: FakeFPGA, tsi: SPITSI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fpga, "close", Mock(side_effect=OSError("close failed")))
    with pytest.raises(TransportError, match="close failed"), tsi:
        tsi.write_word(BASE, 1)


def test_interruption_between_header_and_data(
    fpga: FakeFPGA, tsi: SPITSI, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_header = tsi._write_header

    def interrupted(command: Command, address: int, size: int) -> None:
        write_header(command, address, size)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(tsi, "_write_header", interrupted)
        with pytest.raises(KeyboardInterrupt):
            tsi.write_bytes(BASE, bytes(20))
    with pytest.raises(TransportError, match="an earlier command failed"):
        tsi.read_word(BASE)
    assert not fpga.frames


def test_open_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    device = Mock(spec=Device)
    device.get_active_configuration.return_value.bNumInterfaces = 2
    release = Mock()
    monkeypatch.setattr(Ftdi, "get_identifiers", Mock(return_value=(None, 3)))
    monkeypatch.setattr(UsbTools, "get_device", lambda _: device)
    monkeypatch.setattr(UsbTools, "release_device", release)
    with pytest.raises(TransportError, match="No such FTDI port: 3"):
        SPITSI("ftdi:///3")
    release.assert_called_once_with(device)


def test_open_and_close_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    controller = Mock(ftdi=Mock(is_connected=True, port_index=1))
    controller.get_port.side_effect = OSError("setup failed")
    controller.close.side_effect = OSError("close failed")
    release = Mock()
    monkeypatch.setattr("pyspitsi.spi_tsi.SpiController", lambda: controller)
    monkeypatch.setattr(UsbTools, "release_device", release)
    with pytest.raises(TransportError, match="setup failed"):
        SPITSI("ftdi:///1")
    controller.close.assert_called_once_with(freeze=True)
    release.assert_called_once_with(controller.ftdi.usb_dev)


def test_close(fpga: FakeFPGA, tsi: SPITSI) -> None:
    with tsi:
        assert fpga.is_open
    assert not fpga.is_open
