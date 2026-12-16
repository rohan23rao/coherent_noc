"""Helpers shared by all testbenches."""

from cocotb.triggers import RisingEdge, Timer


def u(sig) -> int:
    """Read a signal as an unsigned int. int() works for both Logic (1 bit) and LogicArray."""
    return int(sig.value)


def s(sig) -> int:
    """Read a signal as a signed int, using the handle's own width.

    No width constant here: one that drifts from the RTL parameter reads a
    stored -2 as +6. A 1-bit Logic has no to_signed() and is read with int().
    """
    v = sig.value
    to_signed = getattr(v, "to_signed", None)
    return to_signed() if to_signed is not None else int(v)


async def step(dut, settle_ns: int = 1):
    """Advance one clock cycle and return just after the rising edge.

    cocotb applies ``sig.value = x`` after the rising edge awaited next, so
    with ``drive(); await RisingEdge()`` the DUT samples the value one edge
    late. After step(), sample the results of last cycle's stimulus, then
    drive for the next edge. The delay after the edge is a scheduling offset
    only.
    """
    await RisingEdge(dut.clk)
    await Timer(settle_ns, "ns")


async def reset_dut(dut, cycles: int = 3, drive: dict | None = None,
                    rst_name: str = "rst_n"):
    """Hold reset low for `cycles`, with the `drive` defaults on the inputs.

    `rst_name`: harnesses take a synchronous `rst_n`; system_top takes the
    asynchronous `arst_n` and synchronizes it internally.
    """
    for name, value in (drive or {}).items():
        getattr(dut, name).value = value
    rst = getattr(dut, rst_name)
    rst.value = 0
    for _ in range(cycles):
        await step(dut)
    rst.value = 1
    for _ in range(cycles):
        await step(dut)
