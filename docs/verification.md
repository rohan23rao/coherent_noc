# Verification

Verilator simulates the RTL with its assertions compiled in. Tests are cocotb
coroutines; one pytest function per file builds the top it needs and runs them.

## Tests

18 test files in `tb/tests`. `bench_system.py` and `bench_power.py` are
benchmarks, not tests.

| File | Top | Checks |
| --- | --- | --- |
| `test_unit_fifo.py` | `fifo` | order, full and empty flags, no lost beat under random backpressure |
| `test_unit_skid_buffer.py` | `skid_buffer` | full rate when not stalled, no loss when ready drops, order |
| `test_unit_rr_arbiter.py` | `rr_arbiter` | one-hot grants, pointer holds until taken, fairness over 10k cycles |
| `test_unit_credit_counter.py` | `credit_counter` | reset value, send and return in one cycle, random against a model |
| `test_unit_sram_1rw.py` | `sram_1rw` | one-cycle read, write mask, read data holds, random against a model |
| `test_noc_router.py` | `router` | flit fields, XY routes, packets contiguous on a VC, no loss or duplication, credit backpressure |
| `test_noc_mesh.py` | `noc_top` | each packet ejected once at its tile, flits in order: uniform, tornado, hot-spot; load-latency sweep |
| `test_protocol_l1_table.py` | `l1_coh_fsm` | every cell of the L1 table against `tb/models/tables.py` |
| `test_protocol_dir_table.py` | `dir_coh_fsm` | every cell of the directory table, MSI and MESI; E changes one arc |
| `test_l1_single_core.py` | `coh_direct_top` | one active core: miss and hit, byte enables, dirty eviction, four MSHRs live, backpressure |
| `test_protocol_msi.py` | `coh_direct_top` | MSI: sharing, invalidation, ownership moves, downgrade, 10k random requests |
| `test_protocol_mesi.py` | `coh_direct_top` | MESI scenarios without the network, R5, R11, random requests |
| `test_protocol_noc.py` | `system_top` | the same scenarios over the mesh, 10k random requests |
| `test_protocol_inclusion.py` | `system_top` | recall of a line in M (R9) and of a shared line; L2 capacity pressure |
| `test_races.py` | `system_top` | the twelve races, each forced with a hold on one tile's messages |
| `test_stress.py` | `system_top` | five random runs with random holds, then the coverage check |
| `test_unit_clk_gate.py` | `clk_gate` | the output moves only when the input clock moves: no short pulse and no cut pulse, whenever the enable changes |
| `test_clock_gating.py` | `system_top` | every port of every block, every cycle, the same with clock gating on and off |

Every test above runs with clock gating on, which is the default. `make test
CLK_GATE_EN=0` runs all of them with it off, and both have to pass.

`coh_direct_top` is a testbench top: four L1s and four banks, no network. A
scenario that passes there and fails on `system_top` points at the network.

Checkers shared by the system tests, all in `tb/models`:

- `golden.py`: reference memory. With one operation per line outstanding, every
  response is compared with it.
- `coherence_checker.py`: reads the L1 state arrays through the debug bus and
  fails if a line has two cores in M or E, or one in M or E and another in S.
- `probe.py`: records each (state, event) pair presented to either table. A
  race test with a table cell fails if that cell was never presented.

The stress runs are 4, 16 and 256 lines and an L2 capacity footprint with
golden checks, then a racing run with several cores on one line at once: by
default 100,000 requests for the first three, 50,000 for the last two.

## Clock gating

A gate that opens late loses a message, and a gate that never closes saves
nothing. Neither shows as a wrong value at the end of a test, so
`test_clock_gating.py` checks both directly.

- **Invisible.** Each case runs twice from the same seed, with
  `CLK_GATE_EN` 0 and 1. Both runs record every port of `system_top` and
  every port of the L1, the bank, the network interface and the router of
  all four tiles, on every cycle. The traces have to be identical, so the
  cycle counts are too.
- **Worth running.** The gated run has to show that each kind of block had
  its clock stopped for part of the run, and that every input that can turn
  a clock on did so at least once while the block had no work of its own.
  That second check is what found an enable term that could never fire.
- **Three cases.** Bursts with idle gaps of 0 to 400 cycles and message
  holds; single operations, each started after every clock has stopped, so
  every message arrives at a block that is off; and four requests per core
  outstanding with no gaps, where a block stops for a cycle or two and an
  enable that is one cycle late would show.

The gate itself is tested alone with the clock driven by hand: the enable
rises, falls and pulses inside the high phase, and both enables change at
random times over 4,000 periods. Its two properties (the output is high only while
the input is high; a pulse that has started is not cut) are also the two
mutations of `clk_gate.sv`.

The power flow is a third check. It replays the recorded inputs of each
block into the mapped netlist, clock gates included, and compares every
output on every cycle.

## Table coverage

- `tb/models/tables.py` holds both tables as Python data, written by hand
  separately from the RTL.
- The table tests drive every (state, event) pair into the FSM module alone:
  13 x 12 for the L1, 5 x 9 for the directory in both modes. A filled cell
  must match next state and actions. A blank cell must set `illegal`.
- `tb/models/coverage.py` samples the full system during the stress runs. Bins:
  each filled cell of both tables, MSHR occupancy 0 to 4, VC buffer occupancy
  0 to 4, sharer count 0 to 4, one bin per race.
- `test_functional_coverage` runs last in `test_stress.py` and fails on any
  empty bin not in the unreachable list: 20 L1 cells, 6 directory cells and
  VC occupancy 4, each with its reason in `coverage.py`.

## Assertions

| Assertion | File | Checks |
| --- | --- | --- |
| `a_mshr_liveness` | `mshr_file.sv` | no MSHR live for 1000 cycles |
| `a_tbe_liveness` | `tbe_file.sv` | no directory transaction entry live for 500 cycles |
| `a_vn2_never_backs_up` | `dir_ctrl.sv` | the bank's VN2 input queue never fills |
| `a_vn2_always_lands` | `l1_cache.sv` | every VN2 response matches a live MSHR |
| `a_vn1_event_legal`, `a_vn2_event_legal`, `a_no_illegal_event` | `l1_cache.sv`, `dir_ctrl.sv` | no message hits a blank table cell |
| `a_one_hit_way` | `l1_cache.sv` | a line is in at most one way of its set |
| `a_ack_never_positive_after_data` | `l1_cache.sv` | AckCount is never added twice |
| `a_s1_row_current`, `a_vn1_row_current`, `a_vn2_row_current` | `l1_cache.sv` | a row register in use equals its set in the array |
| `a_no_duplicate_address` | `mshr_file.sv`, `tbe_file.sv` | one entry per line |
| `a_l2_copy_current` | `dir_ctrl.sv` | a line written as I or S has a current L2 copy |
| `a_no_vc_change`, `a_no_vnet_change` | `input_unit.sv` | a packet keeps its VC and its network |
| `a_head_only_when_idle`, `a_no_overflow` | `input_unit.sv` | a head only enters an idle VC; no flit without a credit |
| `a_grant_implies_eligible` | `switch_allocator.sv` | no grant to a VC without credit or to a head whose output VC is taken |
| `a_vc_turn_fair` | `switch_allocator.sv` | a head waiting for an output VC is passed at most once by each other input |
| `a_vnet_assignment` | `tile_nic.sv` | a message is injected on the network of its class |
| `a_eject_is_mine` | `noc_top.sv` | a flit is ejected only at its destination tile |

All are in the RTL under `ifndef SYNTHESIS`, and a failure fails the running
test. All are clocked by the free clock, not the gated one, so a block
whose clock is stopped is still checked; the two liveness counters count on
the free clock for the same reason. The two liveness bounds are the hang
detectors and are parameters. The
stress build raises them to 40000 and 20000 because it holds messages for up
to 200 cycles. The L1's VN2 input has no assertion: its ready is tied high.

## Mutation testing

`scripts/mutate.py` takes each entry of `scripts/mutations.py` in turn. It
replaces one piece of RTL text, which must occur exactly once, runs the one
named test case and restores the file. KILLED if the test fails, SURVIVED if
it passes; the exit status is nonzero unless every mutation is killed. The
four stress mutations run with 8000 requests.

| Mutation | Breaks | Test that must fail |
| --- | --- | --- |
| `r1-drop-early-inv-ack` | removes IM_AD + Inv-Ack | `test_r1_early_inv_ack` |
| `r1-unsigned-ack-cnt` | ack count compared with the wrong value, never completes | `test_r1_early_inv_ack` |
| `r2-drop-sm-ad-inv` | removes SM_AD + Inv | `test_r2_upgrade_loses_the_race` |
| `r3-drop-mi-a-fwd-getm` | removes MI_A + Fwd-GetM | `test_r3_writeback_vs_forward` |
| `r4-stale-puts-clears-owner` | M + PutS clears the owner and goes to I | `test_r4_stale_puts` |
| `r5-drop-put-owner-check` | every PutE is treated as the owner's | `test_r5_pute_from_non_owner` |
| `r6-drop-im-ad-fwd-stall` | IM_AD no longer stalls Fwd-GetM | `test_r6_two_getms_back_to_back` |
| `r7-s-d-serves-gets` | S_D answers a GetS from the L2 copy | `test_r7_gets_into_s_d` |
| `r8-owner-not-reassigned-on-forward` | M + GetM forwards but keeps the old owner | `test_r8_no_forward_into_a_dead_mshr` |
| `r9-drop-recalled-dirty-data` | bank drops the data of a recalled line | `test_r9_back_invalidation_hits_m` |
| `r11-drop-unexpected-putm-data` | E + PutM from the owner does not update the L2 | `test_r11_silent_upgrade_then_eviction` |
| `r12-sw-alloc-ignores-eligibility` | switch allocator stage 1 picks among VCs that cannot send | `test_r12_blocked_vn0_does_not_stop_vn1_vn2` |
| `sw-alloc-no-vc-turn` | heads waiting for one output VC no longer take turns | `test_random_over_network` |
| `nic-vc-lowest-free` | NIC injects on the lowest free VC, not the tile's own | `test_stress_16_lines` |
| `s1-ignores-coherence-writes` | core request overwrites a VN1 or VN2 state change on its line | `test_stress_racing_same_line` |
| `row-misses-response-write` | a response's state write is not bypassed into the row registers | `test_stress_racing_same_line` |
| `pute-leaves-l2-stale` | PutE from the owner does not mark the L2 copy current | `test_stress_l2_capacity_pressure` |
| `gate-open-while-clock-high` | the gate's latch is open while the clock is high | `test_enable_rising_while_high_gives_no_partial_pulse` |
| `gate-without-latch` | the gate is an AND with no latch | `test_enable_falling_while_high_does_not_cut_the_pulse` |
| `gate-nic-ignores-flit` | a flit does not turn the network interface's clock on | `test_gating_single_ops` |
| `gate-nic-ignores-credit` | a returned credit does not turn the network interface's clock on | `test_gating_single_ops` |
| `gate-nic-stops-with-message-waiting` | an assembled message that is not taken yet is not counted as work | `test_gating_single_ops` |
| `gate-l1-ignores-forward` | a forward or an invalidation does not turn the L1's clock on | `test_gating_single_ops` |
| `gate-l1-ignores-response` | a response does not turn the L1's clock on | `test_gating_single_ops` |
| `gate-l1-stops-before-retire` | a finished miss that has not retired is not counted as work | `test_gating_single_ops` |
| `gate-dir-ignores-request` | a request does not turn the bank's clock on | `test_gating_single_ops` |
| `gate-dir-ignores-memory` | the memory's reply does not turn the bank's clock on | `test_gating_single_ops` |
| `gate-router-ignores-credit` | a returned credit does not turn the router's clock on | `test_gating_single_ops` |
| `gate-router-stops-with-flit-buffered` | a buffered flit is not counted as work | `test_gating_single_ops` |
| `gate-nic-clock-off-in-reset` | the network interface's clock is off during reset | `test_gating_single_ops` |

R10 has no mutation: it is a measurement and has no arc to remove.

## Not covered

- No formal proofs. Deadlock freedom and single-writer are argued and tested.
- Gate-level simulation only as part of the power flow: zero delay, one
  block at a time, driven by recorded traces. No timing simulation and no
  full-system netlist.
- The clock gate is a behavioural latch and AND in simulation and a library
  cell in synthesis. That the two agree is checked by the replay, not
  proven.
- Timing numbers come from synthesis without place and route: no wire
  capacitance, ideal clock.
- One mesh size is simulated, 2x2. Larger meshes are only elaborated by lint.
- The Python tables are hand-written. The same error in table and RTL passes.
- The racing stress run has no golden values. It checks single-writer, the
  assertions, and that a load returns a value some core stored.
- Memory is a behavioural model with fixed latency.
