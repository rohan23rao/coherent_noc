# coherent_noc

Directory-based MESI cache coherence for four cores. Each tile has an L1 data
cache, a bank of the shared L2 that also holds the directory, and a router on
a 2x2 mesh that carries the coherence messages.

SystemVerilog, simulated with Verilator and cocotb. Synthesized with yosys and
abc, timed with OpenSTA, on ASAP7 and sky130.

    rtl/      the design
    tb/       cocotb tests and models
    scripts/  mutation testing, style checks
    syn/      synthesis and timing flow
    results/  benchmark and synthesis numbers
