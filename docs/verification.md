# Verification

Verilator simulates the RTL with its assertions compiled in. Tests are cocotb
coroutines; one pytest function per file builds the top it needs and runs them.

## Tests

25 test files in `tb/tests`: the 18 below, five for power gating and two
for the sleep policy, which have their own sections. `bench_system.py` and `bench_power.py` are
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

Every test runs with clock gating on and the power controller built in,
which are the defaults. `make test CLK_GATE_EN=0 PWR_GATE_EN=0` runs all of
them with both off, and both runs have to pass. The tests of the two
features themselves set the switches they need.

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

## Power gating

Five more files.

| file | what it checks |
|---|---|
| `test_power_gating.py` | the sleep and wake sequence, the ten races below, two random runs with sleep and wake, and the coverage of all of it |
| `test_power_invisible.py` | every port of every block, every cycle, the same with the controller built in and without it, as long as nobody asks for sleep |
| `test_isolation_x.py` | in a four-state simulator, no X from an unpowered L1 gets past a clamp; and that the same run fails with the clamps removed |
| `test_check_upf.py` | the UPF checker passes the real files and reports each of 21 broken ones |
| `test_formal.py` | the proofs of the controller, of the clock gate and (v7) of the sleep policy pass, and fail on four broken versions of the controller, two of the gate and three of the policy |

**An L1 without supply.** The RTL keeps its values when the "supply" is
off, which would hide every bug power gating can have. While an L1 is off
the power model (`tb/models/power.py`) writes random values into all of its
registers and arrays, and `pwr_off_model.sv` puts random values on all of
its outputs on every cycle. A test fails if any raw L1 output did not move
while the L1 was off, because then its clamp was not tested.

**The coherence claim.** On the cycle a controller stops the L1's clock,
the model reads every directory entry of all four banks and fails if one
names that tile as owner or sharer. `tile_top` asserts that no message is
offered to the L1 from then until it is back in `RUN`.

**Races.** Each test first shows that its two events met, read from the
design, and only then checks the outcome.

| | the race | how the test knows it happened |
|---|---|---|
| P1 | a Fwd-GetS reaches a line whose PutM the flush has just sent | the forward finds the line in MI_A, and the controller is in `FLUSH` or `DRAIN` on that cycle |
| P2 | a forward is the last thing the L1 takes before its clock stops | (a) the Fwd-GetM is taken in `DRAIN` with exactly one eviction still open, and the clock stops more than 2 cycles later; (b) in `RUN`, the forward's handshake is in the last cycle in which the L1 had other work |
| P3 | a core request arrives in each of the 13 controller states | the request's valid and the state are sampled together in the cycle it is presented |
| P4 | the flush is done and the last eviction acknowledged, but responses are still in the L1's output queue | the controller is still in `DRAIN` while the queue is the only thing left |
| P5 | two tiles flush into each other's banks | both are in `FLUSH` for more than 50 cycles together, and each bank takes at least 4 Puts from the other tile in that time |
| P6 | a sleeping tile's bank recalls a line and its router carries other tiles' traffic | the recall arrives at the other tile while this one is `OFF`, and at least 6 flits cross its router meanwhile |
| P7 | the L2 recalls a line the flushing L1 still holds dirty | the recall arrives with the controller in `FLUSH` and the line in M |
| P8 | the sleep request is withdrawn after the point of no return, and comes back during power-up | the state sequence is the full way down, the full way up and down again |
| P9 | all four L1s are off and four core requests arrive in one cycle | all four controllers leave `OFF` in the same cycle |
| P10 | a forward and a store from the L1's own core, for the same line, arrive at an L1 whose clock is stopped | both valids are high in one cycle and the L1's clock had been stopped for at least 3 cycles |

**Random runs.** 100,000 requests in two runs (16 lines and 256 lines)
with each tile asked to sleep and to wake at random times, one time in
four with a request arriving early to catch the controller wherever it
is. Message holds are changed every 700 cycles.

**Coverage.** Every legal controller transition, and none that is not in
the list; a core request in every controller state; a flush meeting a line
in every state it can (the five it cannot are listed with the reason, and
meeting one of them is a failure); all ten races; and sleeps of a range of
lengths. The last test fails on an empty bin.

**Formal.** SymbiYosys proves 19 properties of `pwr_ctrl` for any
behaviour of its inputs (the order of the four controls both ways, one
control per step, a wake served within 15 cycles) and three of `clk_gate`.
Nothing about the L1 or the protocol is proven.

## Sleep policy

Two more files.

| file | what it checks |
|---|---|
| `test_unit_sleep_policy.py` | `sleep_policy` against a Python model of it on every cycle of 60,000 with random inputs, built with the counter's clock gate and without it; the gate stays closed for a busy core and is open in exactly the cycles the count has to change |
| `test_sleep_policy.py` | on `system_top`: the cases below, a random run, and the liveness of the other tiles |

The cases on the system:

- a timeout of 0 never sleeps
- with a timeout of 300 cycles the L1 leaves `RUN` 303 cycles after the
  core's last response, reaches `OFF`, and the next request wakes it
- a request restarts the count
- a miss in flight is not idle time: a miss held back for longer than the
  timeout does not end with the L1 on its way down
- a request during the flush takes the sleep back

The four-state check of the clamps (`test_isolation_x.py`) has one of its
two tiles go down by its policy's timeout and not by a forced request, so
the policy is in the run where the L1's outputs are X.

**Random run.** 20,000 requests on all four tiles, in bursts, with each
tile's timeout changed at random between never, 20, 100, 400 and 1,500
cycles, and messages held back at random. Nobody tells a tile to sleep;
the policies do. The power model, the single-writer check and the
directory check at every clock stop are the ones of the power gating
tests. In the run the results are from, 344 sleeps reached `OFF`, 131 were
taken back on the way down, and the L1s were out of `RUN` 42% of the
time.

**The other tiles.** The same 10,000 requests twice from one seed, with no
message held back and the liveness bounds the design ships with as
assertions (1,000 cycles for a miss, 500 for a directory transaction). In
one run tile 0 never sleeps. In the other it sleeps after 30 idle cycles,
behind the slowest switch (255 cycles). The oldest miss on any tile is
148 cycles in the first run and 132 in the second; the oldest directory
transaction is 98 in both.

**Formal.** Six properties of `sleep_policy` on a 4-bit counter, proven
by induction on the build without the clock gate: a forced request passes
through, a timeout of 0 never asks, a core request takes the request
back, the block does not ask before the count is reached, it does ask
once it is, and the count holds outside `RUN`. Four covers are reached.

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
| `a_legal_transition`, `a_one_control_per_step` | `pwr_ctrl.sv` | the controller takes only the transitions of its table and changes one control per step |
| `a_clk_off_before_iso`, `a_iso_before_reset`, `a_reset_before_switch` | `pwr_ctrl.sv` | the order of the controls going down |
| `a_no_clock_without_power`, `a_reset_held_at_first_clock`, `a_iso_off_last` | `pwr_ctrl.sv` | the order coming up |
| `a_run_is_all_on`, `a_quiesced_outside_run`, `a_wake_bounded` | `pwr_ctrl.sv` | every control on in `RUN`; no core request taken outside it; a wake is served in bounded time |
| `a_clamps_hold` | `tile_top.sv` | with the clamps closed every L1 output is 0 on the always-on side |
| `a_flushed_l1_gets_no_message`, `a_no_message_to_off_l1` | `tile_top.sv` | no message is offered to an L1 that has given every line back, or from `CLK_OFF` until `RUN` |
| `a_l1_empty_at_clock_off` | `tile_top.sv` | nothing is left in the L1's output queues or MSHRs when its clock stops |
| `a_flush_starts_quiet`, `a_walker_owns_head`, `a_walker_sees_stable`, `a_no_request_while_quiesced` | `l1_cache.sv` | the flush starts with no miss in flight, and the walker has the head of the pipeline to itself |
| `a_wb_has_owner` | `l1_cache.sv` | a write-back buffer entry belongs to an eviction that is still open |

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
| `pwr-drain-does-not-wait` | the controller leaves `DRAIN` without waiting for the L1 to be idle | `test_p4_output_queue_not_empty_in_drain` |
| `pwr-isolate-after-the-switch-opens` | the clamps close after the switch opens | `test_pg_sleep_and_wake_empty` |
| `pwr-clock-on-before-the-switch-acknowledge` | the clock comes back before the switch acknowledges | `test_pg_wake_latency_against_switch_delay` |
| `pwr-reset-not-applied` | the L1 is not reset while it is off | `test_pg_sleep_and_wake_empty` |
| `pwr-core-request-does-not-wake` | a core request does not wake an L1 that is off | `test_pg_sleep_and_wake_empty` |
| `pwr-no-abort-in-flush` | a core request during the flush does not stop it | `test_p3_core_request_in_every_power_state` |
| `iso-vn1-ready-clamped-high` | `vn1_ready_o` is clamped to 1 | `test_pg_sleep_and_wake_empty` |
| `iso-no-clamp-on-the-core-response` | the core response is not clamped | `test_pg_sleep_and_wake_empty` |
| `iso-no-clamp-on-the-requests` | `vn0_valid_o` is not clamped | `test_pg_sleep_and_wake_empty` |
| `iso-no-clamp-on-the-debug-state` | the line states read by the single-writer check are not clamped | `test_pg_sleep_and_wake_empty` |
| `flush-only-way-0` | the walker evicts way 0 of every set only | `test_pg_flush_full_of_exclusive_lines` |
| `flush-drops-shared-lines-silently` | the walker drops a shared line without a PutS | `test_pg_flush_full_of_shared_lines` |
| `flush-stops-one-set-early` | the walker stops before the last set | `test_pg_flush_full_of_dirty_lines` |
| `idle-ignores-evictions-in-flight` | `idle_o` ignores an eviction waiting for its Put-Ack | `test_p2_forward_in_the_last_cycle_before_the_clock_stops` |
| `quiesce-does-not-stop-the-core` | the L1 takes core requests while quiesced | `test_p3_core_request_in_every_power_state` |
| `pwr-clamp-in-the-step-the-clock-stops` | the clamps close in the step the clock stops | `test_pg_sleep_and_wake_empty` |
| `pwr-reset-before-the-clamps` | reset is asserted before the clamps close | `test_pg_sleep_and_wake_empty` |
| `pwr-clamps-open-before-reset-is-released` | the clamps open before reset is released | `test_pg_sleep_and_wake_empty` |
| `pwr-core-requests-before-the-clamps-open` | the L1 may take core requests before the clamps open | `test_p3_core_request_in_every_power_state` |
| `pwr-flush-before-the-l1-is-quiet` | the flush starts while a miss is still in flight | `test_pg_sleep_request_with_a_miss_in_flight` |
| `policy-zero-is-a-timeout` | a timeout of 0 is read as zero cycles and not as never | `test_policy_timeout_zero_never_sleeps` |
| `policy-counts-during-a-miss` | a core waiting for a miss is counted as idle | `test_policy_does_not_count_during_a_miss` |
| `policy-request-does-not-take-the-request-back` | a core request does not take the sleep request away | `test_policy_sleeps_after_the_timeout` |
| `policy-count-not-held-on-the-way-down` | the flush clears the count, which takes the request away | `test_policy_sleeps_after_the_timeout` |
| `policy-gate-misses-the-clear` | the counter's clock gate does not open for a clear | `test_random_against_the_model` |

R10 has no mutation: it is a measurement and has no arc to remove.

## Not covered

- The formal proofs cover the power controller, the clock gate and the
  sleep policy without its clock gate, and nothing else. Deadlock freedom,
  single-writer and the claim that no message can reach an L1 that is off
  are argued and tested.
- A forward that waits for an L1 to wake cannot happen in this design,
  because an L1 flushes before it goes down. The argument in power.md for
  a design with retention, where it could, is not tested.
- The sleep policy ran on one burst workload and on random traffic. Its
  timeout is an input that the test bench sets.
- The UPF was read by my own checker and by no other tool. Conformal Low
  Power, VC LP and power-aware commercial simulation were not run. I could
  not install OpenROAD to try its UPF reader.
- The power switch is a delay. An L1 without supply is random values in
  the two-state simulation and X in one four-state run of the clamps in
  Icarus Verilog; nothing was simulated with real supplies.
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
