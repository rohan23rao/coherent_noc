// Power controller for one tile's L1 domain. Always on.
//
// The L1 may only lose its state when no other part of the system still
// believes it holds something. So before the switch opens the cache gives
// every line back (FLUSH) and waits until the last of those evictions is
// acknowledged (DRAIN). After that no directory entry names this tile and
// no message for its L1 is in the network. docs/power.md has the argument.
//
// Down:  RUN, QUIESCE, FLUSH, DRAIN, CLK_OFF, ISO_ON, RST_ON, SW_OFF, OFF
// Up:    OFF, SW_ON, CLK_ON, RST_OFF, ISO_OFF, RUN
//
// One step per state, so each control changes alone and in a fixed order:
//   clock off before isolation, so no flop in the domain is clocked while its
//     outputs are being clamped;
//   isolation before reset and before the switch, so nothing the always-on
//     side reads moves when the domain resets or loses power;
//   reset before the switch, and held until after the clock is back, so the
//     domain comes up clocked in reset and every flop takes its reset value;
//   isolation off last, when the outputs are the reset values.
//
// QUIESCE, FLUSH and DRAIN can be left for RUN at any time: the cache is a
// working cache throughout, only emptier. CLK_OFF is the point of no return.
// A wake that arrives later is served by going all the way down and up.
//
// Every control output is a flop of its own, not a decode of the state, so
// none of them can glitch.

module pwr_ctrl
  import coh_pkg::*;
(
  input  logic       clk,
  input  logic       rst_n,

  // level: the L1 may be powered off
  input  logic       sleep_req_i,
  // level: something needs the L1 now (a core request is waiting)
  input  logic       wake_i,

  // from the L1, through isolation
  input  logic       l1_quiet_i,       // no core request in flight
  input  logic       l1_flush_done_i,  // every line is invalid
  input  logic       l1_idle_i,        // nothing in flight at all

  output logic       l1_quiesce_o,     // L1 takes no core request
  output logic       l1_flush_o,       // L1 evicts every line
  output logic       l1_clk_en_o,
  output logic       l1_iso_o,         // clamp the L1's outputs
  output logic       l1_rst_n_o,       // reset of the L1 domain, active low
  output logic       l1_sw_en_o,       // power switch closed
  input  logic       l1_sw_ack_i,      // the domain's supply is up

  output pwr_state_e state_o
);

  pwr_state_e state_q;
  logic       quiesce_q;
  logic       flush_q;
  logic       clk_en_q;
  logic       iso_q;
  logic       l1_rst_q;     // 1 = the controller holds the L1 in reset
  logic       sw_en_q;

  logic wake;
  assign wake = wake_i || !sleep_req_i;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_q   <= PWR_RUN;
      quiesce_q <= 1'b0;
      flush_q   <= 1'b0;
      clk_en_q  <= 1'b1;
      iso_q     <= 1'b0;
      l1_rst_q  <= 1'b0;
      sw_en_q   <= 1'b1;
    end else begin
      unique case (state_q)
        PWR_RUN: begin
          if (!wake) begin
            state_q   <= PWR_QUIESCE;
            quiesce_q <= 1'b1;
          end
        end

        PWR_QUIESCE: begin
          if (wake) begin
            state_q   <= PWR_RUN;
            quiesce_q <= 1'b0;
          end else if (l1_quiet_i) begin
            state_q <= PWR_FLUSH;
            flush_q <= 1'b1;
          end
        end

        PWR_FLUSH: begin
          if (wake) begin
            state_q   <= PWR_RUN;
            quiesce_q <= 1'b0;
            flush_q   <= 1'b0;
          end else if (l1_flush_done_i) begin
            state_q <= PWR_DRAIN;
          end
        end

        PWR_DRAIN: begin
          if (wake) begin
            state_q   <= PWR_RUN;
            quiesce_q <= 1'b0;
            flush_q   <= 1'b0;
          end else if (l1_idle_i) begin
            state_q  <= PWR_CLK_OFF;
            clk_en_q <= 1'b0;
            flush_q  <= 1'b0;
          end
        end

        PWR_CLK_OFF: begin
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
        end

        PWR_OFF: begin
          if (wake) begin
            state_q <= PWR_SW_ON;
            sw_en_q <= 1'b1;
          end
        end

        PWR_SW_ON: begin
          if (l1_sw_ack_i) begin
            state_q  <= PWR_CLK_ON;
            clk_en_q <= 1'b1;
          end
        end

        PWR_CLK_ON: begin
          // the L1 gets this edge with its reset still held
          state_q  <= PWR_RST_OFF;
          l1_rst_q <= 1'b0;
        end

        PWR_RST_OFF: begin
          state_q <= PWR_ISO_OFF;
          iso_q   <= 1'b0;
        end

        PWR_ISO_OFF: begin
          state_q   <= PWR_RUN;
          quiesce_q <= 1'b0;
        end

        default: begin
          state_q <= PWR_RUN;
`ifndef SYNTHESIS
          $error("pwr_ctrl: illegal state %0d", state_q);
`endif
        end
      endcase
    end
  end

  assign l1_quiesce_o = quiesce_q;
  assign l1_flush_o   = flush_q;
  assign l1_clk_en_o  = clk_en_q;
  assign l1_iso_o     = iso_q;
  // the tile's reset also resets the L1; both inputs of this AND are flops
  assign l1_rst_n_o   = rst_n && !l1_rst_q;
  assign l1_sw_en_o   = sw_en_q;
  assign state_o      = state_q;

`ifndef SYNTHESIS
  // ---- order of the controls ----
  // Each line is one "this before that", in both directions.
  a_clk_off_before_iso : assert property (@(posedge clk) disable iff (!rst_n)
    $rose(iso_q) |-> !clk_en_q)
    else $error("pwr_ctrl: outputs clamped while the L1 clock still runs");

  a_iso_off_last : assert property (@(posedge clk) disable iff (!rst_n)
    $fell(iso_q) |-> (clk_en_q && !l1_rst_q && sw_en_q))
    else $error("pwr_ctrl: clamps released before the L1 was clocked out of reset");

  a_iso_before_reset : assert property (@(posedge clk) disable iff (!rst_n)
    l1_rst_q |-> iso_q)
    else $error("pwr_ctrl: L1 in reset with its outputs not clamped");

  a_reset_before_switch : assert property (@(posedge clk) disable iff (!rst_n)
    !sw_en_q |-> (l1_rst_q && iso_q && !clk_en_q))
    else $error("pwr_ctrl: switch open with the L1 not in reset, clamped and stopped");

  a_no_clock_without_power : assert property (@(posedge clk) disable iff (!rst_n)
    clk_en_q |-> (sw_en_q && l1_sw_ack_i))
    else $error("pwr_ctrl: L1 clock enabled without the acknowledge of its switch");

  a_reset_held_at_first_clock : assert property (@(posedge clk) disable iff (!rst_n)
    $rose(clk_en_q) |-> l1_rst_q)
    else $error("pwr_ctrl: L1 clock came back with reset already released");

  a_run_is_all_on : assert property (@(posedge clk) disable iff (!rst_n)
    (state_q == PWR_RUN) |-> (clk_en_q && !iso_q && !l1_rst_q && sw_en_q &&
                              !quiesce_q && !flush_q))
    else $error("pwr_ctrl: RUN with a control not in its run value");

  a_quiesced_outside_run : assert property (@(posedge clk) disable iff (!rst_n)
    (state_q != PWR_RUN) |-> quiesce_q)
    else $error("pwr_ctrl: L1 may take core requests in state %0d", state_q);

  // ---- legal transitions ----
  function automatic logic legal_next(input pwr_state_e a, input pwr_state_e b);
    if (a == b) return 1'b1;
    unique case (a)
      PWR_RUN:     return (b == PWR_QUIESCE);
      PWR_QUIESCE: return (b == PWR_FLUSH)   || (b == PWR_RUN);
      PWR_FLUSH:   return (b == PWR_DRAIN)   || (b == PWR_RUN);
      PWR_DRAIN:   return (b == PWR_CLK_OFF) || (b == PWR_RUN);
      PWR_CLK_OFF: return (b == PWR_ISO_ON);
      PWR_ISO_ON:  return (b == PWR_RST_ON);
      PWR_RST_ON:  return (b == PWR_SW_OFF);
      PWR_SW_OFF:  return (b == PWR_OFF);
      PWR_OFF:     return (b == PWR_SW_ON);
      PWR_SW_ON:   return (b == PWR_CLK_ON);
      PWR_CLK_ON:  return (b == PWR_RST_OFF);
      PWR_RST_OFF: return (b == PWR_ISO_OFF);
      PWR_ISO_OFF: return (b == PWR_RUN);
      default:     return 1'b0;
    endcase
  endfunction

  a_legal_transition : assert property (@(posedge clk) disable iff (!rst_n)
    legal_next($past(state_q), state_q))
    else $error("pwr_ctrl: transition %0d to %0d", $past(state_q), state_q);

  // one control per step: no two of the four domain controls change at once
  a_one_control_per_step : assert property (@(posedge clk) disable iff (!rst_n)
    $onehot0({clk_en_q != $past(clk_en_q), iso_q != $past(iso_q),
              l1_rst_q != $past(l1_rst_q), sw_en_q != $past(sw_en_q)}))
    else $error("pwr_ctrl: two domain controls changed in one cycle");

  // ---- a wake is always served ----
  // Cycles a wake has been waiting outside RUN. The longest wait is a full
  // trip down and up, which is two switch delays and a handful of states.
  localparam int unsigned WAKE_BOUND = 1024;
  logic [10:0] wake_age_q;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      wake_age_q <= '0;
    end else if (wake && (state_q != PWR_RUN)) begin
      wake_age_q <= wake_age_q + 11'd1;
    end else begin
      wake_age_q <= '0;
    end
  end

  a_wake_bounded : assert property (@(posedge clk) disable iff (!rst_n)
    wake_age_q < 11'(WAKE_BOUND))
    else $error("pwr_ctrl: a wake waited %0d cycles in state %0d", wake_age_q, state_q);
`endif

endmodule : pwr_ctrl
