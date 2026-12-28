"""Command-line interface for PySPITSI."""

import argparse
import logging
from collections.abc import Sequence
from importlib.metadata import version

from pyftdi.ftdi import Ftdi
from pyuartsi import PyUARTSIError
from pyuartsi import cli as uart
from pyuartsi.fesvr import run_fesvr
from pyuartsi.uart_tsi import DEFAULT_CACHE_FLUSH_ADDRESS

from .spi_tsi import DEFAULT_FREQUENCY, SPITSI


def build_parser() -> argparse.ArgumentParser:
    """Create the PySPITSI argument parser, with PyUARTSI's option names."""
    parser = argparse.ArgumentParser(
        description="Access a target through the SPI Tethered Serial Interface.",
        epilog="example: pyspitsi --url ftdi://ftdi:2232/2 --elf program.elf --load",
    )
    parser.add_argument("--version", action="version", version=version("pyspitsi"))
    device = parser.add_mutually_exclusive_group(required=True)
    device.add_argument("--url", help="PyFtdi URL of the FTDI interface to use")
    device.add_argument("--list", action="store_true", help="list FTDI interfaces")
    parser.add_argument(
        "--freq",
        type=float,
        default=DEFAULT_FREQUENCY,
        help="requested SPI clock in Hz (default: %(default)g)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="seconds to wait for each reply (default: %(default)s)",
    )
    parser.add_argument(
        "--init-write",
        type=uart._initial_write,
        metavar="ADDRESS=VALUE",
        help="write a 32-bit word",
    )
    parser.add_argument(
        "--init-read", type=uart._integer, metavar="ADDRESS", help="read a 32-bit word"
    )
    parser.add_argument("--elf", help="ELF file to load or serve")
    parser.add_argument("--load", action="store_true", help="load the ELF file")
    parser.add_argument("--self-check", action="store_true", help="verify each chunk")
    parser.add_argument("--hart0-msip", action="store_true", help="set the hart 0 MSIP")
    parser.add_argument("--fesvr", action="store_true", help="serve FESVR requests")
    parser.add_argument(
        "--cflush-addr",
        type=uart._integer,
        default=DEFAULT_CACHE_FLUSH_ADDRESS,
        metavar="ADDRESS",
        help="cache-flush register, or 0 to not flush (default: %(default)#x)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the PySPITSI command-line interface."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.self_check and not args.load:
        parser.error("--self-check requires --load")
    if (args.load or args.fesvr) and not args.elf:
        parser.error("--load and --fesvr require --elf")
    actions = (args.init_write, args.load, args.hart0_msip, args.fesvr, args.list)
    if not any(actions) and args.init_read is None:
        parser.error("select at least one read, write, load, MSIP, or FESVR action")
    if not (args.freq > 0 and args.timeout > 0):
        parser.error("--freq and --timeout must be positive")

    logging.basicConfig(format="%(levelname)s: %(message)s", level=logging.INFO)
    try:
        if args.list:
            Ftdi.show_devices()
            return 0
        with SPITSI(args.url, args.freq, args.cflush_addr, args.timeout) as tsi:
            if args.load:
                tsi.load_elf(args.elf, args.self_check, show_progress=True)

            if args.init_write is not None:
                address, data = args.init_write
                tsi.write_word(address, data)
                print(f"W: {address:#x} <= {data:#x}")

            if args.hart0_msip:
                tsi.write_longword(uart.BOOT_ADDRESS, uart.BOOT_VALUE)
                tsi.write_word(uart.HART0_MSIP_ADDRESS, uart.HART0_MSIP_VALUE)
                print("Wrote to the hart 0 MSIP register")

            if args.init_read is not None:
                print(f"R: {args.init_read:#x} => {tsi.read_word(args.init_read):#x}")

            if args.fesvr:
                return run_fesvr(tsi, args.elf)
    except (OSError, PyUARTSIError, ValueError) as error:
        parser.exit(1, f"pyspitsi: error: {error}\n")
    return 0
