// What a domain without supply drives. Simulation only.
//
// Sits on the outputs of a switched block, between the block and its
// isolation cells. While off_i is high the outputs are noise: a different
// value on every bit every cycle, whatever the block inside computes. If any
// always-on logic reads one of these wires without a clamp, a test sees it.
//
// With PWR_OFF_X defined the outputs are X instead, for a simulator with four
// states. In synthesis this module is not instantiated.

module pwr_off_model #(
  parameter int unsigned W    = 1,
  parameter logic [63:0] SEED = 64'h9E37_79B9_7F4A_7C15
) (
  input  logic         clk,
  input  logic         rst_n,
  input  logic         off_i,
  input  logic [W-1:0] d_i,
  output logic [W-1:0] d_o
);

`ifdef PWR_OFF_X
  logic unused;
  assign unused = &{1'b0, clk, rst_n};
  assign d_o = off_i ? {W{1'bx}} : d_i;
`else
  // xorshift64: every bit of the state changes with probability one half
  logic [63:0] n_q;
  logic [63:0] n1, n2, n3;
  assign n1 = n_q ^ (n_q << 13);
  assign n2 = n1 ^ (n1 >> 7);
  assign n3 = n2 ^ (n2 << 17);

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      n_q <= SEED;
    end else begin
      n_q <= n3;
    end
  end

  // The state is repeated across wide outputs, each copy rotated by its
  // position so that neighbouring fields do not carry the same pattern.
  logic [W-1:0] noise;
  always_comb begin
    for (int unsigned i = 0; i < W; i++) begin
      noise[i] = n_q[(i + (i / 64) * 11) % 64];
    end
  end

  assign d_o = off_i ? noise : d_i;
`endif

endmodule : pwr_off_model
