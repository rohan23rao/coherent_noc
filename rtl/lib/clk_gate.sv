// The clock gate. Latch-based: the enable is sampled while the clock is low
// and held while it is high, so clk_o is a whole clock pulse or nothing. An
// enable that changes while the clock is high has no effect until the next
// cycle.
//
// en_i must be valid before the rising edge of the cycle it gates, like the
// D input of a flop. test_en_i forces the clock on; there is no scan chain in
// this design, so every instance ties it low.
//
// This is the only module that may put logic on a clock
// (scripts/check_style.sh check 6). Synthesis replaces it with the library's
// integrated clock-gating cell, which has the same function
// (syn/cells/clk_gate.<pdk>.v).

module clk_gate (
  input  logic clk_i,
  input  logic en_i,
  input  logic test_en_i,
  output logic clk_o
);

  logic en_q;

  always_latch begin
    if (!clk_i) begin
      en_q = en_i || test_en_i;
    end
  end

  assign clk_o = clk_i && en_q;

endmodule : clk_gate
