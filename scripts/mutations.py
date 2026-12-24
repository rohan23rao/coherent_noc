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
                  busy;""",
        replace="""  assign clk_en = !rst_n || core_req_valid_i || vn2_valid_i ||
                  busy;""",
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
                  busy;""",
        replace="""  assign clk_en = !rst_n || core_req_valid_i || vn1_valid_i ||
                  busy;""",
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
]

# R10 (false sharing) is a performance measurement; there is no arc to remove.
NO_MUTATION = {"R10": "no handling arc -- a performance measurement, not a "
                      "correctness property"}
