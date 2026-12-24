// Formal properties of the power controller, on its ports only.
//
// The inputs from the L1 (quiet, flush done, idle), the sleep request and
// the wake are free: the properties hold whatever the L1 and the policy do.
// The one assumption is the switch. Its acknowledge moves only towards its
// enable, and gets there within SW_MAX cycles.
//
// Proven by induction with SymbiYosys (formal/pwr_ctrl.sby). The simulation
// assertions inside pwr_ctrl.sv say the same about the flops; these say it
// about what leaves the module.

module pwr_ctrl_props
  import coh_pkg::*;
#(
  parameter int unsigned SW_MAX = 3
) (
  input logic clk,
  input logic rst_n,
  input logic sleep_req_i,
  input logic wake_i,
  input logic l1_quiet_i,
  input logic l1_flush_done_i,
  input logic l1_idle_i,
  input logic l1_sw_ack_i
);

  logic       quiesce, flush, clk_en, iso, l1_rst_n, sw_en;
  pwr_state_e state;

  pwr_ctrl u_dut (
    .clk (clk), .rst_n (rst_n),
    .sleep_req_i (sleep_req_i), .wake_i (wake_i),
    .l1_quiet_i (l1_quiet_i), .l1_flush_done_i (l1_flush_done_i),
    .l1_idle_i (l1_idle_i),
    .l1_quiesce_o (quiesce), .l1_flush_o (flush), .l1_clk_en_o (clk_en),
    .l1_iso_o (iso), .l1_rst_n_o (l1_rst_n), .l1_sw_en_o (sw_en),
    .l1_sw_ack_i (l1_sw_ack_i), .state_o (state)
  );

  // ---- reset: held in the first step, released for good ----
  logic past_valid = 1'b0;
  always @(posedge clk) begin
    past_valid <= 1'b1;
  end
  always @(*) begin
    assume (rst_n == past_valid);
  end

  logic [3:0] prev_ctl;           // the controls and the acknowledge,
  logic       prev_ack;           // one cycle ago

  // ---- the switch ----
  logic [7:0] lag_q = 8'd0;       // cycles the acknowledge has differed
  always @(posedge clk) begin
    if (!rst_n || l1_sw_ack_i == sw_en) begin
      lag_q <= 8'd0;
    end else begin
      lag_q <= lag_q + 8'd1;
    end
  end
  always @(*) begin
    if (!rst_n) begin
      assume (l1_sw_ack_i);       // the supply is up at reset
    end
    assume (lag_q <= 8'(SW_MAX));
    // it moves only towards the enable of the cycle before
    if (past_valid && l1_sw_ack_i != prev_ack) begin
      assume (l1_sw_ack_i == prev_ctl[0]);
    end
  end

  // the four domain controls, in the order they are switched
  logic [3:0] ctl;
  assign ctl = {clk_en, iso, !l1_rst_n, sw_en};

  function automatic logic legal_next(input pwr_state_e a, input pwr_state_e b);
    if (a == b) return 1'b1;
    case (a)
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

  // what the controls are in each state: {clock, clamp, reset, switch}
  function automatic logic [3:0] ctl_of(input pwr_state_e s);
    case (s)
      PWR_RUN, PWR_QUIESCE, PWR_FLUSH, PWR_DRAIN: return 4'b1001;
      PWR_CLK_OFF: return 4'b0001;
      PWR_ISO_ON:  return 4'b0101;
      PWR_RST_ON:  return 4'b0111;
      PWR_SW_OFF:  return 4'b0110;
      PWR_OFF:     return 4'b0110;
      PWR_SW_ON:   return 4'b0111;
      PWR_CLK_ON:  return 4'b1111;
      PWR_RST_OFF: return 4'b1101;
      PWR_ISO_OFF: return 4'b1001;
      default:     return 4'b0000;
    endcase
  endfunction

  // A wake that stays up is served within this many cycles: the whole way
  // down from the point of no return and back up, with two switch delays.
  // Three states down, SW_MAX + 1 cycles for the switch to open, OFF, the
  // same for it to close, three states up.
  localparam int unsigned WAKE_MAX = 2 * SW_MAX + 9;
  logic       wake;
  logic [7:0] wait_q = 8'd0;
  assign wake = wake_i || !sleep_req_i;
  always @(posedge clk) begin
    if (!rst_n || !wake || state == PWR_RUN) begin
      wait_q <= 8'd0;
    end else begin
      wait_q <= wait_q + 8'd1;
    end
  end

  // The cycle before, kept here so that every property below is a plain
  // condition on the present state of this module.
  logic       prev_ok = 1'b0;     // the cycle before was out of reset
  pwr_state_e prev_state;
  always @(posedge clk) begin
    prev_ok    <= rst_n;
    prev_state <= state;
    prev_ctl   <= ctl;
    prev_ack   <= l1_sw_ack_i;
  end

  logic [3:0] rose, fell;         // controls that changed since the last cycle
  assign rose = ctl & ~prev_ctl;
  assign fell = ~ctl & prev_ctl;

  always @(*) begin
    if (rst_n) begin
      // ---- one state, one set of controls ----
      p_state_legal:        assert (state <= PWR_ISO_OFF);
      p_controls_of_state:  assert (ctl == ctl_of(state));
      p_run_all_on:         assert (state != PWR_RUN || (ctl == 4'b1001 && !quiesce && !flush));
      p_quiesced:           assert (state == PWR_RUN || quiesce);
      p_flush_needs_clock:  assert (!flush || (quiesce && clk_en && !iso && l1_rst_n));

      // ---- order, as levels ----
      p_reset_under_clamp:  assert (l1_rst_n || iso);
      p_switch_under_reset: assert (sw_en || (!l1_rst_n && iso && !clk_en));
      p_clock_needs_power:  assert (!clk_en || (sw_en && l1_sw_ack_i));
      p_off_is_off:         assert (state != PWR_OFF || !l1_sw_ack_i);

      // ---- a wake is served ----
      p_wake_bounded:       assert (wait_q <= 8'(WAKE_MAX));
    end

    if (rst_n && prev_ok) begin
      p_prev_consistent:    assert (prev_ctl == ctl_of(prev_state));
      p_transition:         assert (legal_next(prev_state, state));
      p_one_control:        assert ($onehot0(ctl ^ prev_ctl));

      // ---- order, as edges: down. ctl is {clock, clamp, reset, switch} ----
      // the clock has been off for a cycle when the clamps close
      p_clock_off_then_clamp:  assert (!rose[2] || (!ctl[3] && !prev_ctl[3]));
      // the clamps have been closed for a cycle when reset goes in
      p_clamp_then_reset:      assert (!rose[1] || (ctl[2] && prev_ctl[2]));
      // reset has been in for a cycle when the switch opens
      p_reset_then_switch:     assert (!fell[0] || (ctl[1] && prev_ctl[1]));

      // ---- order, as edges: up ----
      // the clock comes back only under reset, with the supply acknowledged
      p_power_then_clock:      assert (!rose[3] || (ctl[1] && prev_ack && prev_ctl[0]));
      // reset is released only after an edge of the clock under reset
      p_clock_then_reset:      assert (!fell[1] || (ctl[3] && prev_ctl[3] && ctl[2]));
      // the clamps open last, a cycle after reset is released
      p_reset_then_unclamp:    assert (!fell[2] || (ctl[3] && ctl[0] && !ctl[1] && !prev_ctl[1]));

      // ---- what must be reachable ----
      c_off:            cover (state == PWR_OFF);
      c_back_to_run:    cover (state == PWR_RUN && prev_state == PWR_ISO_OFF);
      c_abort_quiesce:  cover (state == PWR_RUN && prev_state == PWR_QUIESCE);
      c_abort_flush:    cover (state == PWR_RUN && prev_state == PWR_FLUSH);
      c_abort_drain:    cover (state == PWR_RUN && prev_state == PWR_DRAIN);
      c_slowest_wake:   cover (wait_q == 8'(WAKE_MAX));
    end
  end

endmodule : pwr_ctrl_props
