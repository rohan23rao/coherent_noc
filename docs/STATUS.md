# Status of the power work

Working notes for the `power` branch. Kept current while the work is in
progress; removed once everything below is done.

## Done

- Branch `power` starts at `30eefda` (`readme: v4`).
- v4 on this machine, untouched tree: `make lint` clean, `make bench` equal to
  `results/v4/bench.json`.

## In progress

- Power flow (trace record, netlist replay with per-cycle output compare,
  OpenSTA `report_power`).

## Open

- v5 clock gating
- v6 L1 power gating, UPF, checker
- v7 sleep policy
- docs pass

## Tools

| Tool | Version | Used for |
|---|---|---|
| Verilator | 5.040 | RTL simulation, netlist replay, SAIF |
| Yosys | 0.33 | v1 to v4 synthesis results in `results/v1` to `results/v4` |
| OpenSTA | built from source | timing, `read_saif`, `report_power` |
| sv2v | 0.0.13 | SystemVerilog to Verilog for Yosys |

## Commands

```
make lint test bench            # v4 regression
make power-trace                # record the power workloads to sim/power/
python3 syn/power.py            # replay into the netlists, report power
```
