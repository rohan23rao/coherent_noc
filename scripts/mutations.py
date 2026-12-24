"""RTL mutations, each paired with the test that has to fail when it is applied.

Each entry gives the file, the text to replace (must occur exactly once), the
replacement, and the test case expected to fail. scripts/mutate.py applies them
one at a time and reports any that survive.
"""

L1FSM = "rtl/l1/l1_coh_fsm.sv"
DIRFSM = "rtl/l2/dir_coh_fsm.sv"
L1 = "rtl/l1/l1_cache.sv"
DIR = "rtl/l2/dir_ctrl.sv"
SWALLOC = "rtl/noc/switch_allocator.sv"
NIC = "rtl/tile/tile_nic.sv"

RACE_TESTS = "tests/test_races.py"
STRESS_TESTS = "tests/test_stress.py"
NOC_SYSTEM_TESTS = "tests/test_protocol_noc.py"
ROUTER = "rtl/noc/router.sv"
CLK_GATE = "rtl/lib/clk_gate.sv"
GATING_TESTS = "tests/test_clock_gating.py"
CLK_GATE_TESTS = "tests/test_unit_clk_gate.py"
PWR = "rtl/pwr/pwr_ctrl.sv"
ISO = "rtl/pwr/l1_iso.sv"
TILE = "rtl/tile/tile_top.sv"
PG_TESTS = "tests/test_power_gating.py"
POLICY = "rtl/pwr/sleep_policy.sv"
POLICY_TESTS = "tests/test_sleep_policy.py"

MUTATIONS = [
    dict(
        name="r1-drop-early-inv-ack",
        race="R1",
        file=L1FSM,
        why="Without the IM_AD + Inv-Ack arc an ack that overtakes its Data "
            "hits the illegal-transition assertion instead of being "
            "counted.",
        find="""          EV_INV_ACK: begin
            // early ack: Inv-Ack arrived before the Data that carries the ack
            // count, so the count goes negative until Data adds it back. This
            // is why ack_cnt is signed.
            action_o = '0; action_o.ack_dec = 1'b1;
          end
""",
        replace="",
        test=RACE_TESTS,
        case="test_r1_early_inv_ack",
    ),
    dict(
        name="r1-unsigned-ack-cnt",
        race="R1",
        file=L1,
        why="Compares the count against the wrong value, as an unsigned "
            "counter would: it never reads zero and the transaction never "
            "completes.",
        find="""    if (((vn2_next == L1_IM_A) || (vn2_next == L1_SM_A)) && (vn2_ack_next == '0)) begin""",
        replace="""    if (((vn2_next == L1_IM_A) || (vn2_next == L1_SM_A)) && (vn2_ack_next == 4'd1)) begin""",
        test=RACE_TESTS,
        case="test_r1_early_inv_ack",
    ),
    dict(
        name="r2-drop-sm-ad-inv",
        race="R2",
        file=L1FSM,
        why="An upgrader that does not answer an Inv leaves the winning "
            "core waiting for an ack.",
        find="""          EV_INV: begin
            // lost the race: another core's GetM was ordered first and took
            // this shared copy. Must ack or that core waits forever. Full data
            // is now needed, not just an ack count, so fall back to IM_AD.
            action_o = '0; action_o.send_inv_ack = 1'b1;
            next_state_o = L1_IM_AD;
          end
""",
        replace="",
        test=RACE_TESTS,
        case="test_r2_upgrade_loses_the_race",
    ),
    dict(
        name="r3-drop-mi-a-fwd-getm",
        race="R3",
        file=L1FSM,
        why="A cache with a PutM in flight still owns the data. If it does "
            "not answer the forward, the requester gets nothing.",
        find="""          EV_FWD_GETM: begin
            // II_A, not I: the PutM is still in flight and its Put-Ack is still
            // owed, so the MSHR has to stay until it arrives
            action_o = '0; action_o.send_data_req = 1'b1;
            next_state_o = L1_II_A;
          end
""",
        replace="",
        test=RACE_TESTS,
        case="test_r3_writeback_vs_forward",
    ),
    dict(
        name="r4-stale-puts-clears-owner",
        race="R4",
        file=DIRFSM,
        why="Treating a stale PutS as valid in M drops the current owner, "
            "and its store never reaches memory.",
        find="""          DEV_PUTS_NOT_LAST, DEV_PUTS_LAST: begin
            action_o = '0; action_o.send_put_ack = 1'b1;
          end
          DEV_PUTM_OWNER: begin
            // R11: the owner had E, upgraded silently to M, and evicts with
            // data while the directory still records E. Take the data.""",
        replace="""          DEV_PUTS_NOT_LAST, DEV_PUTS_LAST: begin
            action_o = '0; action_o.send_put_ack = 1'b1;
            action_o.clear_owner = 1'b1;
            next_state_o = DIR_I;
          end
          DEV_PUTM_OWNER: begin
            // R11: the owner had E, upgraded silently to M, and evicts with
            // data while the directory still records E. Take the data.""",
        test=RACE_TESTS,
        case="test_r4_stale_puts",
    ),
    dict(
        name="r5-drop-put-owner-check",
        race="R5",
        file=DIR,
        why="Without the owner check a late PutE from the previous owner "
            "clears the new owner.",
        find="""      MSG_PUTE:    dir_event = is_owner ? DEV_PUTE_OWNER : DEV_PUTE_NON_OWNER;""",
        replace="""      MSG_PUTE:    dir_event = DEV_PUTE_OWNER;""",
        test=RACE_TESTS,
        case="test_r5_pute_from_non_owner",
    ),
    dict(
        name="r6-drop-im-ad-fwd-stall",
        race="R6",
        file=L1FSM,
        why="A cache in IM_AD has no data to forward yet, so the second "
            "Fwd-GetM has to stall.",
        find="""      L1_IM_AD: begin
        unique case (event_i)
          EV_LOAD, EV_STORE, EV_EVICT,
          EV_FWD_GETS, EV_FWD_GETM, EV_INV: begin
            action_o = '0; action_o.stall = 1'b1;
          end""",
        replace="""      L1_IM_AD: begin
        unique case (event_i)
          EV_LOAD, EV_STORE, EV_EVICT,
          EV_FWD_GETS, EV_INV: begin
            action_o = '0; action_o.stall = 1'b1;
          end""",
        test=RACE_TESTS,
        case="test_r6_two_getms_back_to_back",
    ),
    dict(
        name="r7-s-d-serves-gets",
        race="R7",
        file=DIRFSM,
        why="In S_D the L2 copy is stale. Serving a GetS from it returns a "
            "value the owner has overwritten.",
        find="""          DEV_GETS, DEV_GETM: begin
            action_o = '0; action_o.stall = 1'b1;
          end
          DEV_PUTS_NOT_LAST, DEV_PUTS_LAST,
          DEV_PUTM_OWNER, DEV_PUTM_NON_OWNER,
          DEV_PUTE_OWNER, DEV_PUTE_NON_OWNER: begin""",
        replace="""          DEV_GETS: begin
            action_o = '0;
            action_o.send_data  = 1'b1;
            action_o.add_sharer = 1'b1;
          end
          DEV_GETM: begin
            action_o = '0; action_o.stall = 1'b1;
          end
          DEV_PUTS_NOT_LAST, DEV_PUTS_LAST,
          DEV_PUTM_OWNER, DEV_PUTM_NON_OWNER,
          DEV_PUTE_OWNER, DEV_PUTE_NON_OWNER: begin""",
        test=RACE_TESTS,
        case="test_r7_gets_into_s_d",
    ),
    dict(
        name="r8-owner-not-reassigned-on-forward",
        race="R8",
        file=DIRFSM,
        why="The owner must change when the forward is sent, not when data "
            "lands. Otherwise the next request is forwarded to a cache "
            "already in II_A.",
        find="""          DEV_GETM: begin
            // stays in M, only the owner changes; serializes back-to-back GetMs
            // (R6)
            action_o = '0;
            action_o.send_fwd_getm = 1'b1;
            action_o.set_owner_req = 1'b1;
          end""",
        replace="""          DEV_GETM: begin
            // stays in M, only the owner changes; serializes back-to-back GetMs
            // (R6)
            action_o = '0;
            action_o.send_fwd_getm = 1'b1;
          end""",
        test=RACE_TESTS,
        case="test_r8_no_forward_into_a_dead_mshr",
    ),
    dict(
        name="r9-drop-recalled-dirty-data",
        race="R9",
        file=DIR,
        why="The recall response is the only copy of the owner's stores. "
            "Not capturing it writes the stale L2 line back to memory.",
        find="""            if (cur_q.msg_type == MSG_WB_DATA) begin
              binv_data_q    <= cur_q.data;
              binv_wb_pend_q <= 1'b1;
            end""",
        replace="""            if (cur_q.msg_type == MSG_WB_DATA) begin
              binv_wb_pend_q <= 1'b1;
            end""",
        test=RACE_TESTS,
        case="test_r9_back_invalidation_hits_m",
    ),
    dict(
        name="r11-drop-unexpected-putm-data",
        race="R11",
        file=DIRFSM,
        why="A directory in E cannot tell whether the owner upgraded "
            "silently, so it has to take the data a PutM carries.",
        find="""          DEV_PUTM_OWNER: begin
            action_o = '0;
            action_o.copy_data_l2 = 1'b1;
            action_o.send_put_ack = 1'b1;
            action_o.clear_owner  = 1'b1;
            next_state_o = DIR_I;
          end
          DEV_PUTE_OWNER: begin""",
        replace="""          DEV_PUTM_OWNER: begin
            action_o = '0;
            action_o.send_put_ack = 1'b1;
            action_o.clear_owner  = 1'b1;
            next_state_o = DIR_I;
          end
          DEV_PUTE_OWNER: begin""",
        test=RACE_TESTS,
        case="test_r11_silent_upgrade_then_eviction",
    ),
    dict(
        name="r12-sw-alloc-ignores-eligibility",
        race="R12",
        file=SWALLOC,
        why="Stage one arbitrates over every VC with a flit and only then "
            "checks that the winner can send. A VC whose output VC is busy "
            "or out of credit wins, is dropped and never advances the "
            "pointer, so a blocked VN0 starves VN1 and VN2.",
        find="""    rr_arbiter #(
      .N (VCS_PER_PORT)
    ) u_s1 (
      .clk         (clk),
      .rst_n       (rst_n),
      .req_i       (eligible[p]),
      .take_i      (s1_take[p]),
      .gnt_o       (s1_gnt[p]),
""",
        replace="""    logic [VCS_PER_PORT-1:0] s1_any;
    assign s1_gnt[p] = s1_any & eligible[p];
    rr_arbiter #(
      .N (VCS_PER_PORT)
    ) u_s1 (
      .clk         (clk),
      .rst_n       (rst_n),
      .req_i       (req_i[p]),
      .take_i      (s1_take[p]),
      .gnt_o       (s1_any),
""",
        test=RACE_TESTS,
        case="test_r12_blocked_vn0_does_not_stop_vn1_vn2",
    ),

    # ---- not in the race list: found by the random runs ----
    dict(
        name="sw-alloc-no-vc-turn",
        race="-",
        file=SWALLOC,
        why="Without a turn per output VC, heads waiting for the same VC are "
            "only separated by the stage-two pointer, which other traffic on "
            "the port moves. One input can win the VC every time it frees "
            "and the other never gets through.",
        find="""                            && !(head_i[p][v] && (out_vc_busy_i[o][v] || blocked_q[o][v][p]));""",
        replace="""                            && !(head_i[p][v] && out_vc_busy_i[o][v]);""",
        test=NOC_SYSTEM_TESTS,
        case="test_random_over_network",
    ),
    dict(
        name="nic-vc-lowest-free",
        race="-",
        file=NIC,
        why="Injecting on the lowest free VC of the vnet instead of the "
            "tile's own lets two messages between one pair of tiles arrive "
            "out of order: a Put-Ack overtakes a forward.",
        find="""      pk_free_vc[n]  = vc_index(vnet_e'(VNET_W'(n)),
                                src_vc_id(TILE_ID_W'(TILE_ID)));
      pk_has_free[n] = !out_vc_busy_q[pk_free_vc[n]] &&
                       out_has_credit[pk_free_vc[n]];""",
        replace="""      pk_free_vc[n]  = '0;
      pk_has_free[n] = 1'b0;
      for (int unsigned k = VCS_PER_VNET; k > 0; k--) begin
        automatic logic [VC_SEL_W-1:0] idx =
            vc_index(vnet_e'(VNET_W'(n)), VC_ID_W'(k - 1));
        if (!out_vc_busy_q[idx] && out_has_credit[idx]) begin
          pk_free_vc[n]  = idx;
          pk_has_free[n] = 1'b1;
        end
      end""",
        test=STRESS_TESTS,
        case="test_stress_16_lines",
        env={"STRESS_REQUESTS": "8000"},
    ),
    dict(
        name="s1-ignores-coherence-writes",
        race="-",
        file=L1,
        why="S1's state write comes last in the cycle and overwrites a VN1 "
            "downgrade or VN2 advance on the same line unless it yields.",
        find="""  assign s1_coh_conflict = s1_vn1_conflict || s1_vn2_conflict;""",
        replace="""  assign s1_coh_conflict = 1'b0;""",
        test=STRESS_TESTS,
        case="test_stress_racing_same_line",
        env={"STRESS_REQUESTS": "8000"},
    ),
    dict(
        name="row-misses-response-write",
        race="-",
        file=L1,
        why="A response's state change is written to the array but not "
            "bypassed into the row registers, so a lookup of the same set in "
            "the next cycle works on the old state.",
        find="""        if (wr_en[k] && (wr_set[k] == row_set[r])) begin""",
        replace="""        if (wr_en[k] && (k != WR_VN2) && (wr_set[k] == row_set[r])) begin""",
        test=STRESS_TESTS,
        case="test_stress_racing_same_line",
        env={"STRESS_REQUESTS": "8000"},
    ),
    dict(
        name="pute-leaves-l2-stale",
        race="-",
        file=DIR,
        why="A PutE means the cache never wrote, so the L2 copy is current "
            "again. Without marking it valid a later back-invalidation "
            "skips the writeback.",
        find="""    if (dir_event == DEV_PUTE_OWNER) new_meta.data_valid = 1'b1;""",
        replace="",
        test=STRESS_TESTS,
        case="test_stress_l2_capacity_pressure",
        env={"STRESS_REQUESTS": "8000"},
    ),
]

# Clock gating. Each of these removes one reason for a clock to be on, or
# breaks the gate itself. race="-": they are not protocol races.
MUTATIONS += [
    dict(
        name="gate-open-while-clock-high",
        race="-",
        file=CLK_GATE,
        why="A latch that is open while the clock is high lets an enable "
            "that changes mid-cycle start or cut a pulse.",
        find="""    if (!clk_i) begin""",
        replace="""    if (clk_i) begin""",
        test=CLK_GATE_TESTS,
        case="test_enable_rising_while_high_gives_no_partial_pulse",
    ),
    dict(
        name="gate-without-latch",
        race="-",
        file=CLK_GATE,
        why="An AND gate alone passes every glitch on the enable to the "
            "clock while the clock is high.",
        find="""  assign clk_o = clk_i && en_q;""",
        replace="""  assign clk_o = clk_i && (en_i || test_en_i);""",
        test=CLK_GATE_TESTS,
        case="test_enable_falling_while_high_does_not_cut_the_pulse",
    ),
    dict(
        name="gate-nic-ignores-flit",
        race="-",
        file=NIC,
        why="A flit that arrives at an idle network interface has to turn "
            "its clock on in the same cycle, or the flit is gone.",
        find="""                  dir_vn1_valid_i || dir_vn2_valid_i || flit_valid_i ||
                  credit_valid_i || busy;""",
        replace="""                  dir_vn1_valid_i || dir_vn2_valid_i ||
                  credit_valid_i || busy;""",
        test=GATING_TESTS,
        case="test_gating_single_ops",
    ),
    dict(
        name="gate-nic-ignores-credit",
        race="-",
        file=NIC,
        why="A credit that returns to an idle network interface is lost, "
            "and after four the virtual channel never sends again.",
        find="""                  dir_vn1_valid_i || dir_vn2_valid_i || flit_valid_i ||
                  credit_valid_i || busy;""",
        replace="""                  dir_vn1_valid_i || dir_vn2_valid_i || flit_valid_i ||
                  busy;""",
        test=GATING_TESTS,
        case="test_gating_single_ops",
    ),
    dict(
        name="gate-nic-stops-with-message-waiting",
        race="-",
        file=NIC,
        why="An assembled message that the L1 or the directory has not "
            "taken yet is work: with the clock off the handshake completes "
            "on the taker's side only and the message is delivered twice.",
        find="""      if (rx_full_q[v] || (pend_body_q[v] != '0)) busy = 1'b1;""",
        replace="""      if (pend_body_q[v] != '0) busy = 1'b1;""",
        test=GATING_TESTS,
        case="test_gating_single_ops",
    ),
    dict(
        name="gate-l1-ignores-forward",
        race="-",
        file=L1,
        why="A forward or an invalidation that reaches an idle cache has "
            "to turn its clock on. The cache still shows ready, so the "
            "sender believes it was taken.",
        find="""  assign clk_en = !rst_n || core_req_valid_i || vn1_valid_i || vn2_valid_i ||
                  (flush_i != fl_done_q) || busy;""",
        replace="""  assign clk_en = !rst_n || core_req_valid_i || vn2_valid_i ||
                  (flush_i != fl_done_q) || busy;""",
        test=GATING_TESTS,
        case="test_gating_single_ops",
    ),
    dict(
        name="gate-l1-ignores-response",
        race="-",
        file=L1,
        why="The cache stops its clock while a miss waits for the network. "
            "The response is what has to start it again.",
        find="""  assign clk_en = !rst_n || core_req_valid_i || vn1_valid_i || vn2_valid_i ||
                  (flush_i != fl_done_q) || busy;""",
        replace="""  assign clk_en = !rst_n || core_req_valid_i || vn1_valid_i ||
                  (flush_i != fl_done_q) || busy;""",
        test=GATING_TESTS,
        case="test_gating_single_ops",
    ),
    dict(
        name="gate-l1-stops-before-retire",
        race="-",
        file=L1,
        why="A finished transaction still has to retire. If a done MSHR is "
            "not counted as work the clock stops with the answer inside.",
        find="""      if (mshr[i].valid && mshr[i].done) busy = 1'b1;""",
        replace="""      if (mshr[i].valid && mshr[i].done && 1'b0) busy = 1'b1;""",
        test=GATING_TESTS,
        case="test_gating_single_ops",
    ),
    dict(
        name="gate-dir-ignores-request",
        race="-",
        file=DIR,
        why="A request that reaches an idle bank is written to its queue "
            "on that clock edge. The queue shows ready either way.",
        find="""  assign clk_en = !rst_n || vn0_valid_i || vn2_valid_i || mem_resp_valid_i ||
                  busy;""",
        replace="""  assign clk_en = !rst_n || vn2_valid_i || mem_resp_valid_i ||
                  busy;""",
        test=GATING_TESTS,
        case="test_gating_single_ops",
    ),
    dict(
        name="gate-dir-ignores-memory",
        race="-",
        file=DIR,
        why="The bank stops its clock while it waits for memory. The reply "
            "is one cycle long and has to start it again.",
        find="""  assign clk_en = !rst_n || vn0_valid_i || vn2_valid_i || mem_resp_valid_i ||
                  busy;""",
        replace="""  assign clk_en = !rst_n || vn0_valid_i || vn2_valid_i ||
                  busy;""",
        test=GATING_TESTS,
        case="test_gating_single_ops",
    ),
    dict(
        name="gate-router-ignores-credit",
        race="-",
        file=ROUTER,
        why="A credit that returns to an idle router is lost, and after "
            "four the output virtual channel never sends again.",
        find="""  assign clk_en = !rst_n || (|flit_valid_i) || (|credit_valid_i) || busy;""",
        replace="""  assign clk_en = !rst_n || (|flit_valid_i) || busy;""",
        test=GATING_TESTS,
        case="test_gating_single_ops",
    ),
    dict(
        name="gate-router-stops-with-flit-buffered",
        race="-",
        file=ROUTER,
        why="A buffered flit is work until it has left. Without it the "
            "clock stops one cycle after the flit arrives.",
        find="""  assign busy   = (|sa_req) || (|flit_valid_o) || (|credit_valid_o) || sa_busy;""",
        replace="""  assign busy   = (|flit_valid_o) || (|credit_valid_o) || sa_busy;""",
        test=GATING_TESTS,
        case="test_gating_single_ops",
    ),
    dict(
        name="gate-nic-clock-off-in-reset",
        race="-",
        file=NIC,
        why="The credit counters reset to a full count. In simulation an "
            "asynchronous reset that is low from time zero has no edge, so "
            "without a clock in reset they start empty.",
        find="""  assign clk_en = !rst_n || l1_vn0_valid_i || l1_vn2_valid_i ||""",
        replace="""  assign clk_en = l1_vn0_valid_i || l1_vn2_valid_i ||""",
        test=GATING_TESTS,
        case="test_gating_single_ops",
    ),
    # ---- power gating ----
    dict(
        name="pwr-drain-does-not-wait",
        race="P4",
        file=PWR,
        why="The clock stops while the L1 still owes responses. They are lost "
            "with the supply.",
        find="""          end else if (l1_idle_i) begin
            state_q  <= PWR_CLK_OFF;""",
        replace="""          end else begin
            state_q  <= PWR_CLK_OFF;""",
        test=PG_TESTS,
        case="test_p4_output_queue_not_empty_in_drain",
    ),
    dict(
        name="pwr-isolate-after-the-switch-opens",
        race="-",
        file=PWR,
        why="Between the switch opening and isolation the always-on side "
            "reads outputs of a domain with no supply.",
        find="""        PWR_CLK_OFF: begin
          state_q <= PWR_ISO_ON;
          iso_q   <= 1'b1;
        end

        PWR_ISO_ON: begin
          state_q  <= PWR_RST_ON;
          l1_rst_q <= 1'b1;
        end

        PWR_RST_ON: begin
          state_q <= PWR_SW_OFF;
          sw_en_q <= 1'b0;
        end

        PWR_SW_OFF: begin
          if (!l1_sw_ack_i) begin
            state_q <= PWR_OFF;
          end
        end""",
        replace="""        PWR_CLK_OFF: begin
          state_q <= PWR_ISO_ON;
          sw_en_q <= 1'b0;
        end

        PWR_ISO_ON: begin
          state_q  <= PWR_RST_ON;
          l1_rst_q <= 1'b1;
        end

        PWR_RST_ON: begin
          state_q <= PWR_SW_OFF;
        end

        PWR_SW_OFF: begin
          if (!l1_sw_ack_i) begin
            state_q <= PWR_OFF;
            iso_q   <= 1'b1;
          end
        end""",
        test=PG_TESTS,
        case="test_pg_sleep_and_wake_empty",
    ),
    dict(
        name="pwr-clock-on-before-the-switch-acknowledge",
        race="-",
        file=PWR,
        why="The L1 is clocked and released from reset before its supply is "
            "good, so it starts from whatever the rail left in it.",
        find="""          if (l1_sw_ack_i) begin
            state_q  <= PWR_CLK_ON;""",
        replace="""          begin
            state_q  <= PWR_CLK_ON;""",
        test=PG_TESTS,
        case="test_pg_wake_latency_against_switch_delay",
    ),
    dict(
        name="pwr-reset-not-applied",
        race="-",
        file=PWR,
        why="No retention is only safe because the L1 comes back through "
            "reset with every line in I. Without the reset it comes back "
            "with noise in its state array.",
        find="""  assign l1_rst_n_o   = rst_n && !l1_rst_q;""",
        replace="""  assign l1_rst_n_o   = rst_n;""",
        test=PG_TESTS,
        case="test_pg_sleep_and_wake_empty",
    ),
    dict(
        name="pwr-core-request-does-not-wake",
        race="P3",
        file=PWR,
        why="A core request to an L1 that is off waits for ever.",
        find="""        PWR_OFF: begin
          if (wake) begin""",
        replace="""        PWR_OFF: begin
          if (!sleep_req_i) begin""",
        test=PG_TESTS,
        case="test_pg_sleep_and_wake_empty",
    ),
    dict(
        name="pwr-no-abort-in-flush",
        race="P3",
        file=PWR,
        why="A request that arrives during the flush waits for the whole "
            "shutdown and wake instead of stopping the flush.",
        find="""        PWR_FLUSH: begin
          if (wake) begin""",
        replace="""        PWR_FLUSH: begin
          if (1'b0) begin""",
        test=PG_TESTS,
        case="test_p3_core_request_in_every_power_state",
    ),
    dict(
        name="iso-vn1-ready-clamped-high",
        race="-",
        file=ISO,
        why="A ready of 1 from a dead cache makes the network interface hand "
            "it a forward, which is then gone.",
        find="""  assign vn1_ready_o = vn1_ready_i && pass;""",
        replace="""  assign vn1_ready_o = vn1_ready_i || !pass;""",
        test=PG_TESTS,
        case="test_pg_sleep_and_wake_empty",
    ),
    dict(
        name="iso-no-clamp-on-the-core-response",
        race="-",
        file=ISO,
        why="The core gets responses nobody sent.",
        find="""  assign core_resp_valid_o = core_resp_valid_i && pass;""",
        replace="""  assign core_resp_valid_o = core_resp_valid_i;""",
        test=PG_TESTS,
        case="test_pg_sleep_and_wake_empty",
    ),
    dict(
        name="iso-no-clamp-on-the-requests",
        race="-",
        file=ISO,
        why="Noise on vn0_valid puts requests on the network that no core "
            "made.",
        find="""  assign vn0_valid_o = vn0_valid_i && pass;""",
        replace="""  assign vn0_valid_o = vn0_valid_i;""",
        test=PG_TESTS,
        case="test_pg_sleep_and_wake_empty",
    ),
    dict(
        name="iso-no-clamp-on-the-debug-state",
        race="-",
        file=ISO,
        why="The single-writer check reads line states through this port. "
            "Unclamped, it reads noise from an L1 that holds nothing.",
        find="""  assign dbg_state_o      = dbg_state_i      & {(L1_WAYS * 4){pass}};""",
        replace="""  assign dbg_state_o      = dbg_state_i;""",
        test=PG_TESTS,
        case="test_pg_sleep_and_wake_empty",
    ),
    dict(
        name="flush-only-way-0",
        race="-",
        file=L1,
        why="Way 1 of every set keeps its line. The directories still name "
            "this tile when its clock stops.",
        find="""      if (row_state_q[ROW_S1][w - 1] != L1_I) begin
        fl_clean = 1'b0;""",
        replace="""      if ((w == 1) && (row_state_q[ROW_S1][w - 1] != L1_I)) begin
        fl_clean = 1'b0;""",
        test=PG_TESTS,
        case="test_pg_flush_full_of_exclusive_lines",
    ),
    dict(
        name="flush-drops-shared-lines-silently",
        race="-",
        file=L1,
        why="A clean shared line holds no data worth keeping, but its sharer "
            "bit does: an Inv would later go to a cache that is off.",
        find="""      if (row_state_q[ROW_S1][w - 1] != L1_I) begin
        fl_clean = 1'b0;""",
        replace="""      if ((row_state_q[ROW_S1][w - 1] != L1_I) &&
          (row_state_q[ROW_S1][w - 1] != L1_S)) begin
        fl_clean = 1'b0;""",
        test=PG_TESTS,
        case="test_pg_flush_full_of_shared_lines",
    ),
    dict(
        name="flush-stops-one-set-early",
        race="-",
        file=L1,
        why="Set 63 is never walked.",
        find="""  assign fl_last  = (s1_set == L1_IDX_W'(L1_SETS - 1));""",
        replace="""  assign fl_last  = (s1_set == L1_IDX_W'(L1_SETS - 2));""",
        test=PG_TESTS,
        case="test_pg_flush_full_of_dirty_lines",
    ),
    dict(
        name="idle-ignores-evictions-in-flight",
        race="P2",
        file=L1,
        why="The clock stops while an eviction waits for its Put-Ack. A "
            "forward that the bank sent before it saw the Put is still on "
            "its way.",
        find="""  assign idle_o = !busy && !any_mshr && !vn1_valid_i && !vn2_valid_i;""",
        replace="""  assign idle_o = !busy && !vn1_valid_i && !vn2_valid_i;""",
        test=PG_TESTS,
        case="test_p2_forward_in_the_last_cycle_before_the_clock_stops",
    ),
    dict(
        name="quiesce-does-not-stop-the-core",
        race="-",
        file=L1,
        why="A request taken during the shutdown allocates a line behind the "
            "walker.",
        find="""  assign core_req_ready_o = !quiesce_i && !s1_flush_q &&""",
        replace="""  assign core_req_ready_o = !s1_flush_q &&""",
        test=PG_TESTS,
        case="test_p3_core_request_in_every_power_state",
    ),
    dict(
        name="pwr-clamp-in-the-step-the-clock-stops",
        race="-",
        file=PWR,
        why="The clamps close in the cycle the clock enable drops, while "
            "the L1 can still get an edge. The clock has to be off for a "
            "cycle first.",
        find="""            state_q  <= PWR_CLK_OFF;
            clk_en_q <= 1'b0;""",
        replace="""            state_q  <= PWR_CLK_OFF;
            clk_en_q <= 1'b0;
            iso_q    <= 1'b1;""",
        test=PG_TESTS,
        case="test_pg_sleep_and_wake_empty",
    ),
    dict(
        name="pwr-reset-before-the-clamps",
        race="-",
        file=PWR,
        why="An L1 in reset says ready on VN1 and VN2. Reset goes in one "
            "step early, with the clamps still open.",
        find="""        PWR_CLK_OFF: begin
          state_q <= PWR_ISO_ON;
          iso_q   <= 1'b1;""",
        replace="""        PWR_CLK_OFF: begin
          state_q  <= PWR_ISO_ON;
          l1_rst_q <= 1'b1;""",
        test=PG_TESTS,
        case="test_pg_sleep_and_wake_empty",
    ),
    dict(
        name="pwr-clamps-open-before-reset-is-released",
        race="-",
        file=PWR,
        why="On the way up the clamps open first and reset is released a "
            "step later, so the always-on side sees the outputs of a cache "
            "that is still in reset.",
        find="""          state_q  <= PWR_RST_OFF;
          l1_rst_q <= 1'b0;""",
        replace="""          state_q  <= PWR_RST_OFF;
          iso_q    <= 1'b0;""",
        test=PG_TESTS,
        case="test_pg_sleep_and_wake_empty",
    ),
    dict(
        name="pwr-core-requests-before-the-clamps-open",
        race="P3",
        file=PWR,
        why="The L1 may take core requests one step before its ready is "
            "unclamped. It takes a request the core still thinks it is "
            "offering.",
        find="""        PWR_RST_OFF: begin
          state_q <= PWR_ISO_OFF;
          iso_q   <= 1'b0;""",
        replace="""        PWR_RST_OFF: begin
          state_q   <= PWR_ISO_OFF;
          quiesce_q <= 1'b0;""",
        test=PG_TESTS,
        case="test_p3_core_request_in_every_power_state",
    ),
    dict(
        name="pwr-flush-before-the-l1-is-quiet",
        race="-",
        file=PWR,
        why="The walker takes the head of the core pipeline while a miss is "
            "still waiting for its data. The line arrives in a set the "
            "walker has already left.",
        find="""          end else if (l1_quiet_i) begin
            state_q <= PWR_FLUSH;""",
        replace="""          end else begin
            state_q <= PWR_FLUSH;""",
        test=PG_TESTS,
        case="test_pg_sleep_request_with_a_miss_in_flight",
    ),
    # ---- sleep policy -------------------------------------------------------
    dict(
        name="policy-zero-is-a-timeout",
        race="-",
        file=POLICY,
        why="A timeout of 0 means never. Read as zero cycles, every L1 goes "
            "to sleep as soon as its core pauses.",
        find="""  assign reached = (timeout_i != '0) && (idle_q >= timeout_i);""",
        replace="""  assign reached = (idle_q >= timeout_i);""",
        test=POLICY_TESTS,
        case="test_policy_timeout_zero_never_sleeps",
    ),
    dict(
        name="policy-counts-during-a-miss",
        race="-",
        file=POLICY,
        why="A core that is waiting for a miss is not idle. Counted as idle, "
            "a slow miss ends with the L1 on its way down.",
        find="""  assign active = core_req_valid_i || (l1_run_i && !l1_quiet_i);""",
        replace="""  assign active = core_req_valid_i;""",
        test=POLICY_TESTS,
        case="test_policy_does_not_count_during_a_miss",
    ),
    dict(
        name="policy-request-does-not-take-the-request-back",
        race="-",
        file=POLICY,
        why="The core's request has to take the sleep request away. Left "
            "standing until the count is cleared, it sends an L1 that was "
            "just woken straight back down.",
        find="""      expired_q <= reached && !core_req_valid_i;""",
        replace="""      expired_q <= reached;""",
        test=POLICY_TESTS,
        case="test_policy_sleeps_after_the_timeout",
    ),
    dict(
        name="policy-count-not-held-on-the-way-down",
        race="-",
        file=POLICY,
        why="During the flush the walker has the head of the pipeline and "
            "the L1 is not quiet. A count that is cleared by that takes the "
            "request away, and the flush never finishes.",
        find="""  assign active = core_req_valid_i || (l1_run_i && !l1_quiet_i);""",
        replace="""  assign active = core_req_valid_i || !l1_quiet_i;""",
        test=POLICY_TESTS,
        case="test_policy_sleeps_after_the_timeout",
    ),
    dict(
        name="policy-gate-misses-the-clear",
        race="-",
        file=POLICY,
        why="The counter's clock gate has to open for a clear as well as "
            "for a count. Without the edge the count survives the core's "
            "request and the L1 goes down again as soon as it is quiet.",
        find="""      .en_i      (clear || count),""",
        replace="""      .en_i      (count),""",
        test="tests/test_unit_sleep_policy.py",
        case="test_random_against_the_model",
    ),
]

# R10 (false sharing) is a performance measurement; there is no arc to remove.
NO_MUTATION = {"R10": "no handling arc -- a performance measurement, not a "
                      "correctness property"}
