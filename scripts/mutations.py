"""RTL mutations, each paired with the test that has to fail when it is applied.

Each entry gives the file, the text to replace (must occur exactly once), the
replacement, and the test case expected to fail. scripts/mutate.py applies them
one at a time and reports any that survive.
"""

L1FSM = "rtl/l1/l1_coh_fsm.sv"
DIRFSM = "rtl/l2/dir_coh_fsm.sv"
L1 = "rtl/l1/l1_cache.sv"
DIR = "rtl/l2/dir_ctrl.sv"
VCALLOC = "rtl/noc/vc_allocator.sv"

RACE_TESTS = "tests/test_races.py"
STRESS_TESTS = "tests/test_stress.py"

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
        name="r12-vc-alloc-ignores-eligibility",
        race="R12",
        file=VCALLOC,
        why="A VC whose output port has no free VC in its vnet wins stage "
            "one, yields no candidate and never advances the pointer, so a "
            "blocked VN0 starves VN1 and VN2.",
        find="""      .req_i       (eligible[p]),""",
        replace="""      .req_i       (req_i[p]),""",
        test=RACE_TESTS,
        case="test_r12_blocked_vn0_does_not_stop_vn1_vn2",
    ),

    # ---- not in the race list: found by the random stress runs ----
    dict(
        name="vc-lowest-free",
        race="-",
        file=VCALLOC,
        why="Taking the lowest free output VC instead of keeping the "
            "input's lets two messages between one pair of tiles arrive out "
            "of order: a Put-Ack overtakes a forward.",
        find="""        vc_cand[p][v]       = VC_SEL_W'(v);
        vc_cand_valid[p][v] = !out_vc_busy_i[out_port_i[p][v]][VC_SEL_W'(v)];""",
        replace="""        vc_cand[p][v]       = '0;
        vc_cand_valid[p][v] = 1'b0;
        for (int unsigned k = VCS_PER_VNET; k > 0; k--) begin
          automatic logic [VC_SEL_W-1:0] idx =
              vc_index(vc_to_vnet(VC_SEL_W'(v)), VC_ID_W'(k - 1));
          if (!out_vc_busy_i[out_port_i[p][v]][idx]) begin
            vc_cand[p][v]       = idx;
            vc_cand_valid[p][v] = 1'b1;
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

# R10 (false sharing) is a performance measurement; there is no arc to remove.
NO_MUTATION = {"R10": "no handling arc -- a performance measurement, not a "
                      "correctness property"}
