# Status of the power work

Working notes for the `power` branch. Kept current while the work is in
progress; removed once everything below is done.

## Done

- Branch `power` starts at `30eefda` (`readme: v4`).
- v4 on this machine, untouched tree: `make lint` clean, `make test` 17 passed,
  `make bench` equal to `results/v4/bench.json`.
- Power flow: every input and output of one tile's L1, directory bank,
  network interface and router is recorded each cycle from `system_top`,
  replayed into the block's mapped netlist with every output compared every
  cycle, and the activity goes to OpenSTA.
- v4 power baseline in `results/v4/power`: ASAP7 typical and slow, sky130
  typical, seven workloads, every output of every netlist equal to the RTL
  on every cycle, 100% of the pins on a net annotated.

- v5 clock gating, tagged `v5`. Full regression with gating on and with
  gating off, benchmark equal to v4, all 30 mutations killed, every netlist
  output equal to the RTL on every cycle of every workload.

- v6 power gating of the L1, tagged `v6`. Full regression with clock and
  power gating built in and with both left out, benchmark equal to v4, all
  50 mutations killed, every netlist output equal to the RTL on every cycle
  of every workload including the ones that sleep. Two formal proofs, of
  the controller and of the clock gate. The UPF passes `scripts/check_upf.py`;
  no other tool has read it.

- v7 sleep policy, tagged `v7`. An idle timeout in front of the
  controller, measured on the burst workload against never sleeping and
  against an oracle, at both ASAP7 corners. Full regression with clock and
  power gating built in and with both left out, benchmark equal to v4, all
  55 mutations killed, three formal proofs.

## Open

- OpenROAD's UPF reader was never tried; see below.
- No adaptive sleep policy. The oracle is 0.9% of the tile's energy ahead
  of the 20,000-cycle timeout at the typical corner, so I did not build
  one.
- No retention state. Neither Liberty file has a retention cell, so there
  is nothing to measure its leakage with. The argument for a forward that
  waits on a waking L1 is in `docs/power.md` and is not tested.
- The tags `v5`, `v6` and `v7` are local. Only the branch is pushed.

## Tools

| Tool | Version | Used for |
|---|---|---|
| Verilator | 5.040 | RTL simulation, netlist replay, SAIF |
| Yosys | 0.33 | v1 to v4 synthesis results in `results/v1` to `results/v4/synth` |
| Yosys | 0.70 | everything under `results/v4/power` and from v5 on |
| OpenSTA | 3.2.0 | timing, `read_saif`, `report_power` |
| sv2v | 0.0.13 | SystemVerilog to Verilog for Yosys |
| SymbiYosys, z3 | 0.72, 4.8.12 | formal properties (v6, v7) |
| Icarus Verilog | 12.0 | four-state simulation of the isolation (v6) |

Yosys 0.33 has no `clockgate` pass, so v5 needs a newer one. The same RTL
gives a different netlist in the two versions (on ASAP7 the L1 is 1.08 ns in
one and 1.10 ns in the other, the network interface 0.94 and 0.74 ns), so v4
was synthesized again with 0.70 and that run is what v5 onwards are compared
with.

Yosys 0.33 also maps the asynchronous-reset flops of ASAP7 with the reset on
the wrong pin, so the v1 to v4 netlists reset to the wrong value. It does not
change their timing or size. The replay found it; 0.70 does not have it.

## Not possible here

- **OpenROAD.** Not installed, and I could not install it: there is no
  package for this system and the release downloads are not reachable from
  this machine. So no tool other than my own checker has read the UPF.
  The sky130 isolation, switch and clock gating cells are listed from the
  Liberty file instead.
- **Conformal Low Power, VC LP, power-aware commercial simulation.** Not
  available. Not run.
- **sky130 with clock gating, single blocks.** The L1 and the router are 10%
  and 14% slower than in v4*, each on the same path with one or two more
  levels of logic. The slowest block of the tile moved by 1%. I have one
  run of each and cannot tell netlist from abc noise there.

## Commands

```
make lint test bench            # regression
make power-trace                # record the power workloads to sim/power/
YOSYS=/opt/yosys-new/bin/yosys python3 syn/oss_synth.py --top l1_cache --pdk asap7 --also-corner ss
python3 syn/power.py --pdk asap7 --corners tt,ss
python3 scripts/collect_results.py v4 --power-baseline
python3 scripts/report.py
```
