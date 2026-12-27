# PySPITSI

PySPITSI is a Python implementation of the Tethered Serial Interface (TSI) over
SPI, through an FTDI chip. It works like
[PyUARTSI](https://github.com/ucb-bar/pyuartsi) and can read and write target
memory, load ELF files, verify loaded data, initialize hart 0, and proxy the
supported FESVR calls.

PySPITSI requires Python 3.10 or newer, libusb for
[PyFtdi](https://eblot.github.io/pyftdi/installation.html), and a target with
testchipip's [TSI over SPI](https://github.com/ucb-bar/testchipip#tsi-over-spi).

## Installation

```console
python -m pip install git+https://github.com/ucb-bar/pyspitsi
```

## Command-line usage

List the FTDI interfaces:

```console
pyspitsi --list
```

Load and verify an ELF file, then start it:

```console
pyspitsi --url ftdi://ftdi:2232/2 --elf program.elf --load --self-check --hart0-msip
```

Read and write target memory:

```console
pyspitsi --url ftdi://ftdi:2232/2 --init-read 0x02000000
pyspitsi --url ftdi://ftdi:2232/2 \
  --init-write 0x80000000=0xdeadbeef \
  --init-read 0x80000000
```

Use `--freq` to set the SPI clock in Hz and `--timeout` to change the timeout of
10 seconds.

## Python API

```python
from pyspitsi import SPITSI

with SPITSI("ftdi://ftdi:2232/2", 10e6) as tsi:
    tsi.write_word(0x80000000, 0xDEADBEEF)
    assert tsi.read_word(0x80000000) == 0xDEADBEEF
```

`SPITSI` has the same methods as PyUARTSI's `UARTTSI`.

## Development

```console
uv sync --locked
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest
```

## Current limitations

- Reset the FPGA after a failed or interrupted transfer.
- SPI has no checksum. Use `--self-check` to verify a loaded program.
- The SPI clock must not be faster than the FPGA's bus clock, and loading an ELF
  file needs at least 1 MHz.
