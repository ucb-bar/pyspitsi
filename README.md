# PySPITSI

PySPITSI is a Python implementation of the Tethered Serial Interface (TSI) over
SPI, through an FTDI chip. It works like
[PyUARTSI](https://github.com/ucb-bar/pyuartsi) and can read and write target
memory, load ELF files, verify loaded data, initialize hart 0, and proxy the
supported FESVR calls.
