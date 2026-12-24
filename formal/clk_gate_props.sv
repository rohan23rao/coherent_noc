// Formal properties of the clock gate.
//
// Here the clock is a signal like any other. The solver's own step
// ($global_clock) is finer than the clock, and the clock and the enables may
// change at any step, in any order. So the enable may also move while the
// clock is high, which a real enable must not do, and the gate still has to
// behave.
//
// Proven with SymbiYosys (formal/clk_gate.sby).

module clk_gate_props (
  input logic clk_i,
  input logic en_i,
  input logic test_en_i
);

  logic clk_o;
  clk_gate u_dut (.clk_i (clk_i), .en_i (en_i), .test_en_i (test_en_i), .clk_o (clk_o));

  logic past_valid = 1'b0;
  logic en;
  assign en = en_i || test_en_i;

  // The enable as it was at the last step with the clock low. Until the
  // clock has been low once the latch holds whatever it powered up with, so
  // a clock that starts high gives an unknown first pulse. Every gate in
  // this design sits in the always-on domain and sees the clock low during
  // reset.
  logic en_at_low;
  logic seen_low = 1'b0;

  always @($global_clock) begin
    past_valid <= 1'b1;
    if (!clk_i) begin
      en_at_low <= en;
      seen_low  <= 1'b1;
    end

    // never a clock where there is none
    p_inside_the_clock: assert (!clk_o || clk_i);

    if (past_valid) begin
      // No glitch: the output moves only when the clock moves. An enable
      // that changes in either phase does not show at the output.
      p_no_glitch: assert (clk_i != $past(clk_i) || clk_o == $past(clk_o));

      // A whole pulse or none: through the high phase the output is the
      // enable as it was just before the rising edge.
      if (clk_i && $past(!clk_i)) begin
        p_pulse_is_the_enable: assert (clk_o == $past(en));
      end
      if (clk_i && $past(clk_i) && seen_low) begin
        p_pulse_is_whole: assert (clk_o == en_at_low);
      end

      // the enable that arrives in time gets its edge
      c_pulse:        cover (clk_o && !$past(clk_o));
      c_no_pulse:     cover (clk_i && !$past(clk_i) && !clk_o);
      c_late_enable:  cover (clk_i && $past(clk_i) && en && !clk_o);
      c_early_drop:   cover (clk_i && $past(clk_i) && !en && clk_o);
    end
  end

endmodule : clk_gate_props
