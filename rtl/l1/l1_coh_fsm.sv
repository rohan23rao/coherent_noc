// L1 coherence table (13 states) as a combinational transition function:
// (state, event) -> (next state, actions). No other file encodes a protocol
// transition; the controller registers the result.
//
// An event that cannot occur in a state sets action_o.illegal and the
// controller raises $error. There is no permissive default, so an impossible
// event is reported instead of absorbed.
//
// Arcs to be careful with, each commented where it appears:
//   - E on Fwd-GetS sends data to the requester and the directory
//   - SM_AD on Inv sends an Inv-Ack and falls back to IM_AD
//   - IM_AD on Inv-Ack decrements and stays (the counter must be signed)
//   - MI_A on Fwd-GetM goes to II_A, not I

module l1_coh_fsm
  import coh_pkg::*;
(
  input  l1_state_e   state_i,
  input  l1_event_e   event_i,
  output l1_state_e   next_state_o,
  output l1_action_t  action_o
);

  always_comb begin
    // default: event cannot happen in this state
    next_state_o = state_i;
    action_o     = '0;
    action_o.illegal = 1'b1;

    unique case (state_i)
      L1_I: begin
        unique case (event_i)
          EV_LOAD: begin
            action_o = '0; action_o.send_gets = 1'b1;
            next_state_o = L1_IS_D;
          end
          EV_STORE: begin
            action_o = '0; action_o.send_getm = 1'b1;
            next_state_o = L1_IM_AD;
          end
          default: ;   // everything else is illegal
        endcase
      end

      L1_IS_D: begin
        unique case (event_i)
          EV_LOAD, EV_STORE, EV_EVICT,
          EV_FWD_GETS, EV_FWD_GETM, EV_INV: begin
            action_o = '0; action_o.stall = 1'b1;
          end
          EV_DATA_E_DIR: begin
            // exclusive grant on a read
            action_o = '0; action_o.fill_data = 1'b1; action_o.complete = 1'b1;
            next_state_o = L1_E;
          end
          EV_DATA_DIR_A0: begin
            action_o = '0; action_o.fill_data = 1'b1; action_o.complete = 1'b1;
            next_state_o = L1_S;
          end
          EV_DATA_OWNER: begin
            action_o = '0; action_o.fill_data = 1'b1; action_o.complete = 1'b1;
            next_state_o = L1_S;
          end
          default: ;
        endcase
      end

      L1_IM_AD: begin
        unique case (event_i)
          EV_LOAD, EV_STORE, EV_EVICT,
          EV_FWD_GETS, EV_FWD_GETM, EV_INV: begin
            action_o = '0; action_o.stall = 1'b1;
          end
          EV_DATA_DIR_A0: begin
            action_o = '0; action_o.fill_data = 1'b1; action_o.complete = 1'b1;
            next_state_o = L1_M;
          end
          EV_DATA_DIR_AGT0: begin
            // data arrived, acks still outstanding. ack_cnt may already be
            // negative from acks that overtook the data.
            action_o = '0; action_o.fill_data = 1'b1; action_o.ack_add = 1'b1;
            next_state_o = L1_IM_A;
          end
          EV_DATA_OWNER: begin
            action_o = '0; action_o.fill_data = 1'b1; action_o.complete = 1'b1;
            next_state_o = L1_M;
          end
          EV_INV_ACK: begin
            // early ack: Inv-Ack arrived before the Data that carries the ack
            // count, so the count goes negative until Data adds it back. This
            // is why ack_cnt is signed.
            action_o = '0; action_o.ack_dec = 1'b1;
          end
          default: ;
        endcase
      end

      L1_IM_A: begin
        unique case (event_i)
          EV_LOAD, EV_STORE, EV_EVICT,
          EV_FWD_GETS, EV_FWD_GETM, EV_INV: begin
            action_o = '0; action_o.stall = 1'b1;
          end
          EV_INV_ACK: begin
            // the controller drives complete when the count reaches zero
            action_o = '0; action_o.ack_dec = 1'b1;
          end
          default: ;
        endcase
      end

      L1_S: begin
        unique case (event_i)
          EV_LOAD: begin
            action_o = '0; action_o.hit = 1'b1;
          end
          EV_STORE: begin
            action_o = '0; action_o.send_getm = 1'b1;
            next_state_o = L1_SM_AD;
          end
          EV_EVICT: begin
            action_o = '0; action_o.send_puts = 1'b1;
            next_state_o = L1_SI_A;
          end
          EV_INV: begin
            action_o = '0; action_o.send_inv_ack = 1'b1;
            next_state_o = L1_I;
          end
          default: ;
        endcase
      end

      L1_SM_AD: begin
        unique case (event_i)
          EV_LOAD: begin
            // still a valid shared copy until the upgrade is ordered
            action_o = '0; action_o.hit = 1'b1;
          end
          EV_STORE, EV_EVICT, EV_FWD_GETS, EV_FWD_GETM: begin
            action_o = '0; action_o.stall = 1'b1;
          end
          EV_INV: begin
            // lost the race: another core's GetM was ordered first and took
            // this shared copy. Must ack or that core waits forever. Full data
            // is now needed, not just an ack count, so fall back to IM_AD.
            action_o = '0; action_o.send_inv_ack = 1'b1;
            next_state_o = L1_IM_AD;
          end
          EV_DATA_DIR_A0: begin
            action_o = '0; action_o.fill_data = 1'b1; action_o.complete = 1'b1;
            next_state_o = L1_M;
          end
          EV_DATA_DIR_AGT0: begin
            action_o = '0; action_o.fill_data = 1'b1; action_o.ack_add = 1'b1;
            next_state_o = L1_SM_A;
          end
          EV_DATA_OWNER: begin
            action_o = '0; action_o.fill_data = 1'b1; action_o.complete = 1'b1;
            next_state_o = L1_M;
          end
          EV_INV_ACK: begin
            action_o = '0; action_o.ack_dec = 1'b1;
          end
          default: ;
        endcase
      end

      L1_SM_A: begin
        unique case (event_i)
          EV_LOAD: begin
            action_o = '0; action_o.hit = 1'b1;
          end
          EV_STORE, EV_EVICT, EV_FWD_GETS, EV_FWD_GETM: begin
            action_o = '0; action_o.stall = 1'b1;
          end
          EV_INV_ACK: begin
            action_o = '0; action_o.ack_dec = 1'b1;
          end
          default: ;
        endcase
      end

      L1_E: begin
        unique case (event_i)
          EV_LOAD: begin
            action_o = '0; action_o.hit = 1'b1;
          end
          EV_STORE: begin
            // silent upgrade: E already grants write permission
            action_o = '0; action_o.hit = 1'b1;
            next_state_o = L1_M;
          end
          EV_EVICT: begin
            // E is an ownership state, so eviction sends PutE: the directory
            // cannot otherwise tell whether this core upgraded to M
            action_o = '0; action_o.send_pute = 1'b1;
            next_state_o = L1_EI_A;
          end
          EV_FWD_GETS: begin
            // data goes to the requester and to the directory. The directory
            // cannot know whether this core went E->M silently, so its copy is
            // always refreshed. This is why the directory has S_D.
            action_o = '0;
            action_o.send_data_req = 1'b1;
            action_o.send_data_dir = 1'b1;
            next_state_o = L1_S;
          end
          EV_FWD_GETM: begin
            action_o = '0; action_o.send_data_req = 1'b1;
            next_state_o = L1_I;
          end
          default: ;
        endcase
      end

      L1_M: begin
        unique case (event_i)
          EV_LOAD, EV_STORE: begin
            action_o = '0; action_o.hit = 1'b1;
          end
          EV_EVICT: begin
            action_o = '0; action_o.send_putm = 1'b1;
            next_state_o = L1_MI_A;
          end
          EV_FWD_GETS: begin
            action_o = '0;
            action_o.send_data_req = 1'b1;
            action_o.send_data_dir = 1'b1;
            next_state_o = L1_S;
          end
          EV_FWD_GETM: begin
            action_o = '0; action_o.send_data_req = 1'b1;
            next_state_o = L1_I;
          end
          default: ;
        endcase
      end

      L1_MI_A: begin
        unique case (event_i)
          EV_LOAD, EV_STORE, EV_EVICT: begin
            action_o = '0; action_o.stall = 1'b1;
          end
          EV_FWD_GETS: begin
            action_o = '0;
            action_o.send_data_req = 1'b1;
            action_o.send_data_dir = 1'b1;
            next_state_o = L1_SI_A;
          end
          EV_FWD_GETM: begin
            // II_A, not I: the PutM is still in flight and its Put-Ack is still
            // owed, so the MSHR has to stay until it arrives
            action_o = '0; action_o.send_data_req = 1'b1;
            next_state_o = L1_II_A;
          end
          EV_PUT_ACK: begin
            action_o = '0; action_o.complete = 1'b1;
            next_state_o = L1_I;
          end
          default: ;
        endcase
      end

      L1_EI_A: begin
        unique case (event_i)
          EV_LOAD, EV_STORE, EV_EVICT: begin
            action_o = '0; action_o.stall = 1'b1;
          end
          EV_FWD_GETS: begin
            action_o = '0;
            action_o.send_data_req = 1'b1;
            action_o.send_data_dir = 1'b1;
            next_state_o = L1_SI_A;
          end
          EV_FWD_GETM: begin
            action_o = '0; action_o.send_data_req = 1'b1;
            next_state_o = L1_II_A;
          end
          EV_PUT_ACK: begin
            action_o = '0; action_o.complete = 1'b1;
            next_state_o = L1_I;
          end
          default: ;
        endcase
      end

      L1_SI_A: begin
        unique case (event_i)
          EV_LOAD, EV_STORE, EV_EVICT: begin
            action_o = '0; action_o.stall = 1'b1;
          end
          EV_INV: begin
            action_o = '0; action_o.send_inv_ack = 1'b1;
            next_state_o = L1_II_A;
          end
          EV_PUT_ACK: begin
            action_o = '0; action_o.complete = 1'b1;
            next_state_o = L1_I;
          end
          default: ;
        endcase
      end

      L1_II_A: begin
        unique case (event_i)
          EV_LOAD, EV_STORE, EV_EVICT: begin
            action_o = '0; action_o.stall = 1'b1;
          end
          EV_PUT_ACK: begin
            action_o = '0; action_o.complete = 1'b1;
            next_state_o = L1_I;
          end
          // R8: a forward cannot arrive here. The directory removes the
          // requester from the sharer list before sending its Put-Ack, so it
          // never forwards to a core in II_A. If illegal fires on EV_FWD_GETS
          // or EV_FWD_GETM here, the bug is in the directory ordering.
          default: ;
        endcase
      end

      default: begin
        action_o = '0;
        action_o.illegal = 1'b1;
      end
    endcase
  end

endmodule : l1_coh_fsm
