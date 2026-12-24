// Stand-in for the power switch of one L1 domain. Simulation only.
//
// The switch is not RTL: upf/tile.upf creates it, and its acknowledge is the
// end of the switch chain. This models only what the controller sees of it,
// an acknowledge that follows the enable after delay_i + 1 cycles in either
// direction. It does not model the supply ramp or the current drawn while
// the domain charges.

module pwr_switch_model (
  input  logic       clk,
  input  logic       rst_n,
  input  logic       en_i,
  input  logic [7:0] delay_i,
  output logic       ack_o
);

  logic       ack_q;
  logic [7:0] cnt_q;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      // power is up when the system comes out of reset
      ack_q <= 1'b1;
      cnt_q <= '0;
    end else if (en_i == ack_q) begin
      cnt_q <= '0;
    end else if (cnt_q == delay_i) begin
      ack_q <= en_i;
      cnt_q <= '0;
    end else begin
      cnt_q <= cnt_q + 8'd1;
    end
  end

  assign ack_o = ack_q;

endmodule : pwr_switch_model
