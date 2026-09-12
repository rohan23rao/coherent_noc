// Directory state table (I, S, E, M, S_D) as a combinational transition
// function: (state, event) -> (next state, actions). Directory counterpart of
// l1_coh_fsm.
//
// enable_e_i selects MSI or MESI and changes one arc, I + GetS: with E disabled
// the requester gets Data and the line goes to S; with E enabled it gets DataE,
// becomes owner, and the line goes to E.

module dir_coh_fsm
  import coh_pkg::*;
(
  input  logic         enable_e_i,
  input  dir_state_e   state_i,
  input  dir_event_e   event_i,
  output dir_state_e   next_state_o,
  output dir_action_t  action_o
);

  always_comb begin
    next_state_o     = state_i;
    action_o         = '0;
    action_o.illegal = 1'b1;

    unique case (state_i)
      DIR_I: begin
        unique case (event_i)
          DEV_GETS: begin
            if (enable_e_i) begin
              // MESI: DataE and E instead of Data and S, so read-then-write is
              // one transaction. The directory has handed out ownership, so the
              // cache must send PutE when it evicts.
              action_o = '0;
              action_o.send_data_e   = 1'b1;
              action_o.set_owner_req = 1'b1;
              next_state_o = DIR_E;
            end else begin
              action_o = '0;
              action_o.send_data  = 1'b1;
              action_o.add_sharer = 1'b1;
              next_state_o = DIR_S;
            end
          end
          DEV_GETM: begin
            action_o = '0;
            action_o.send_data     = 1'b1;
            action_o.set_owner_req = 1'b1;
            next_state_o = DIR_M;
          end
          // stale Put for a line nobody holds: ack, change nothing
          DEV_PUTS_NOT_LAST, DEV_PUTS_LAST,
          DEV_PUTM_NON_OWNER, DEV_PUTE_NON_OWNER: begin
            action_o = '0; action_o.send_put_ack = 1'b1;
          end
          default: ;
        endcase
      end

      DIR_S: begin
        unique case (event_i)
          DEV_GETS: begin
            action_o = '0;
            action_o.send_data  = 1'b1;
            action_o.add_sharer = 1'b1;
          end
          DEV_GETM: begin
            // Always Data plus ack count, even when the requester is already a
            // sharer and holds valid data (SM_AD). A bare ack count would save
            // the data flit but needs a new message type and an SM_A entry arc.
            action_o = '0;
            action_o.send_data       = 1'b1;
            action_o.send_inv_others = 1'b1;
            action_o.clear_sharers   = 1'b1;
            action_o.set_owner_req   = 1'b1;
            next_state_o = DIR_M;
          end
          DEV_PUTS_NOT_LAST: begin
            action_o = '0;
            action_o.remove_sharer = 1'b1;
            action_o.send_put_ack  = 1'b1;
          end
          DEV_PUTS_LAST: begin
            action_o = '0;
            action_o.remove_sharer = 1'b1;
            action_o.send_put_ack  = 1'b1;
            next_state_o = DIR_I;
          end
          DEV_PUTM_NON_OWNER, DEV_PUTE_NON_OWNER: begin
            action_o = '0;
            action_o.remove_sharer = 1'b1;
            action_o.send_put_ack  = 1'b1;
          end
          default: ;
        endcase
      end

      DIR_E: begin
        unique case (event_i)
          DEV_GETS: begin
            action_o = '0;
            action_o.send_fwd_gets    = 1'b1;
            action_o.sharers_owner_req = 1'b1;
            action_o.clear_owner      = 1'b1;
            next_state_o = DIR_S_D;
          end
          DEV_GETM: begin
            action_o = '0;
            action_o.send_fwd_getm = 1'b1;
            action_o.set_owner_req = 1'b1;
            next_state_o = DIR_M;
          end
          // stale PutS: a sharer evicted, then the line went to E at another
          // core before the PutS landed. Ack, change nothing.
          DEV_PUTS_NOT_LAST, DEV_PUTS_LAST: begin
            action_o = '0; action_o.send_put_ack = 1'b1;
          end
          DEV_PUTM_OWNER: begin
            action_o = '0;
            action_o.copy_data_l2 = 1'b1;
            action_o.send_put_ack = 1'b1;
            action_o.clear_owner  = 1'b1;
            next_state_o = DIR_I;
          end
          DEV_PUTE_OWNER: begin
            action_o = '0;
            action_o.send_put_ack = 1'b1;
            action_o.clear_owner  = 1'b1;
            next_state_o = DIR_I;
          end
          // PutE from a non-owner: core A evicted E, the directory gave E to
          // core B, then A's PutE arrived. Ack without clearing the owner, or B
          // loses ownership and its data.
          DEV_PUTM_NON_OWNER, DEV_PUTE_NON_OWNER: begin
            action_o = '0; action_o.send_put_ack = 1'b1;
          end
          default: ;
        endcase
      end

      DIR_M: begin
        unique case (event_i)
          DEV_GETS: begin
            action_o = '0;
            action_o.send_fwd_gets     = 1'b1;
            action_o.sharers_owner_req = 1'b1;
            action_o.clear_owner       = 1'b1;
            next_state_o = DIR_S_D;
          end
          DEV_GETM: begin
            // stays in M, only the owner changes; serializes back-to-back GetMs
            // (R6)
            action_o = '0;
            action_o.send_fwd_getm = 1'b1;
            action_o.set_owner_req = 1'b1;
          end
          DEV_PUTS_NOT_LAST, DEV_PUTS_LAST: begin
            action_o = '0; action_o.send_put_ack = 1'b1;
          end
          DEV_PUTM_OWNER: begin
            // R11: the owner had E, upgraded silently to M, and evicts with
            // data while the directory still records E. Take the data.
            action_o = '0;
            action_o.copy_data_l2 = 1'b1;
            action_o.send_put_ack = 1'b1;
            action_o.clear_owner  = 1'b1;
            next_state_o = DIR_I;
          end
          DEV_PUTM_NON_OWNER, DEV_PUTE_OWNER, DEV_PUTE_NON_OWNER: begin
            action_o = '0; action_o.send_put_ack = 1'b1;
          end
          default: ;
        endcase
      end

      DIR_S_D: begin
        unique case (event_i)
          // S_D stalls GetS and GetM but accepts every Put. Stalling Puts would
          // deadlock: the cache that owes the data may be waiting on a Put-Ack
          // from this directory.
          DEV_GETS, DEV_GETM: begin
            action_o = '0; action_o.stall = 1'b1;
          end
          DEV_PUTS_NOT_LAST, DEV_PUTS_LAST,
          DEV_PUTM_OWNER, DEV_PUTM_NON_OWNER,
          DEV_PUTE_OWNER, DEV_PUTE_NON_OWNER: begin
            action_o = '0;
            action_o.remove_sharer = 1'b1;
            action_o.send_put_ack  = 1'b1;
          end
          DEV_DATA: begin
            action_o = '0;
            action_o.copy_data_l2 = 1'b1;
            next_state_o = DIR_S;
          end
          default: ;
        endcase
      end

      default: begin
        action_o         = '0;
        action_o.illegal = 1'b1;
      end
    endcase
  end

endmodule : dir_coh_fsm
