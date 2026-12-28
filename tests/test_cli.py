import struct
from pathlib import Path

import pytest
from conftest import FakeFPGA
from pyftdi.ftdi import Ftdi
from pyuartsi.uart_tsi import DEFAULT_HTIF_BASE

from pyspitsi import cli

BASE = 0x80000000
CODE = b"".join(bytes([i]) * 256 for i in range(40))


@pytest.fixture
def elf(tmp_path: Path) -> str:
    """Write an ELF file with CODE in a section at BASE."""
    names = b"\0.text\0"
    sections = [
        (0, 0, 0, 0, 0, 0),
        (1, 1, 6, BASE, 64, len(CODE)),
        (0, 3, 0, 0, 64 + len(CODE), len(names)),
    ]
    table = 64 + len(CODE) + len(names)
    header = (b"\x7fELF\2\1\1", 2, 243, 1, BASE, 0, table, 0, 64, 0, 0, 64, 3, 2)
    path = tmp_path / "program.elf"
    path.write_bytes(
        struct.pack("<16sHHIQQQIHHHHHH", *header)
        + CODE
        + names
        + b"".join(struct.pack("<IIQQQQIIQQ", *s, 0, 0, 1, 0) for s in sections)
    )
    return str(path)


def run(*arguments: str, url: str = "ftdi:///1") -> int:
    return cli.main(["--url", url, "--timeout", "0.05", *arguments])


def test_load_and_start(fpga: FakeFPGA, elf: str) -> None:
    assert run("--elf", elf, "--load", "--self-check", "--hart0-msip") == 0
    assert fpga.dump(BASE, len(CODE)) == CODE
    assert fpga.dump(0x1000, 8) == BASE.to_bytes(8, "little")
    assert fpga.dump(0x02000000, 4) == b"\1\0\0\0"
    chunks = [(BASE, 4096), (BASE + 4096, 4096), (BASE + 8192, 2048)]
    assert fpga.frames == [
        (command, address, size) for address, size in chunks for command in (1, 0)
    ] + [(1, 0x1000, 8), (1, 0x02000000, 4)]
    assert not fpga.is_open


def test_corrupted_load_fails(
    fpga: FakeFPGA, elf: str, capsys: pytest.CaptureFixture[str]
) -> None:
    fpga.flip = BASE + 5000
    with pytest.raises(SystemExit) as error:
        run("--elf", elf, "--load", "--self-check", "--hart0-msip")
    assert error.value.code == 1
    assert "verification failed at address 0x80001000" in capsys.readouterr().err
    assert fpga.dump(0x02000000, 4) == bytes(4)


def test_write_and_read(fpga: FakeFPGA, capsys: pytest.CaptureFixture[str]) -> None:
    url = "ftdi://ftdi:2232:abc/2"
    assert (
        run(
            "--freq",
            "5e6",
            "--init-write",
            "0x80000000=0xdeadbeef",
            "--init-read",
            "0x80000000",
            url=url,
        )
        == 0
    )
    assert (fpga.url, fpga.frequency) == (url, 5e6)
    assert "R: 0x80000000 => 0xdeadbeef" in capsys.readouterr().out


def test_fesvr(fpga: FakeFPGA, elf: str) -> None:
    tohost = DEFAULT_HTIF_BASE
    request = tohost + 0x100
    fpga.fill(tohost, struct.pack("<Q", request))
    fpga.fill(request, struct.pack("<4Q", 93, 7, 0, 0))  # exit(7)
    assert run("--elf", elf, "--fesvr", "--cflush-addr", "0x400") == 7
    assert fpga.dump(tohost, 16) == struct.pack("<QQ", 0, 1)
    assert fpga.dump(0x400, 8) == struct.pack("<Q", tohost)


def test_list(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[None] = []
    monkeypatch.setattr(Ftdi, "show_devices", lambda: calls.append(None))
    assert cli.main(["--list"]) == 0
    assert calls


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--url", "ftdi:///1"],
        ["--url", "ftdi:///1", "--load"],
        ["--url", "ftdi:///1", "--self-check", "--init-read", "0"],
        ["--url", "ftdi:///1", "--freq", "0", "--init-read", "0"],
        ["--url", "ftdi:///1", "--timeout", "-1", "--init-read", "0"],
        ["--url", "ftdi:///1", "--timeout", "nan", "--init-read", "0"],
        ["--url", "ftdi:///1", "--list"],
    ],
)
def test_wrong_arguments(arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as error:
        cli.main(arguments)
    assert error.value.code == 2
