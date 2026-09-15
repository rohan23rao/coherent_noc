"""Per-source, per-virtual-network message holds for the directed race tests.

Holding one source's messages forces the interleaving a race needs without
changing rtl/ or adding settle cycles. The ports are `delay_vn*_i` on the
direct-connect harness and `hold_vn*_i` on the full system (a pipeline
register on the network interface boundary with programmable latency); this
class binds to whichever is present.

Four channels per tile: VN2 has two senders, the cache (`set_vn2`) and the
home bank (`set_vn2_dir`). R1 needs the bank's Data after the caches' Inv-Acks.

Each element holds one message and backpressures its source, so order within
one source is preserved.
"""

NUM_TILES = 4
VN0, VN1, VN2_L1, VN2_DIR = 0, 1, 2, 3
NUM_CHANNELS = 4


class NetDelay:
    def __init__(self, dut):
        self.dut = dut
        if hasattr(dut, "hold_vn0_i"):
            self.sigs = (dut.hold_vn0_i, dut.hold_vn1_i, dut.hold_vn2_i,
                         dut.hold_vn2_dir_i)
            self.flavour = "system_top (hold_vn*_i)"
        else:
            self.sigs = (dut.delay_vn0_i, dut.delay_vn1_i, dut.delay_vn2_i,
                         dut.delay_vn2_dir_i)
            self.flavour = "direct harness (delay_vn*_i)"
        self.delays = [[0] * NUM_TILES for _ in range(NUM_CHANNELS)]
        self.apply()

    def set(self, vnet: int, src: int, cycles: int):
        assert 0 <= cycles <= 255, f"hold of {cycles} cycles is out of range"
        self.delays[vnet][src] = cycles
        self.apply()

    def set_vn0(self, src: int, cycles: int):
        self.set(0, src, cycles)

    def set_vn1(self, src: int, cycles: int):
        self.set(1, src, cycles)

    def set_vn2(self, src: int, cycles: int):
        """Delay the cache's responses out of tile `src`."""
        self.set(VN2_L1, src, cycles)

    def set_vn2_dir(self, src: int, cycles: int):
        """Delay the home bank's responses out of tile `src`."""
        self.set(VN2_DIR, src, cycles)

    def clear(self):
        self.delays = [[0] * NUM_TILES for _ in range(NUM_CHANNELS)]
        self.apply()

    def apply(self):
        for vnet, sig in enumerate(self.sigs):
            word = 0
            for t in range(NUM_TILES):
                word |= self.delays[vnet][t] << (t * 8)
            sig.value = word

    def describe(self) -> str:
        names = ("VN0", "VN1", "VN2/L1", "VN2/dir")
        parts = [
            f"{names[v]}[tile {t}]={d}"
            for v in range(NUM_CHANNELS)
            for t, d in enumerate(self.delays[v])
            if d
        ]
        return ", ".join(parts) if parts else "no holds"
