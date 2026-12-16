// Registered ready/valid stage on the message path with a programmable extra
// delay of hold_i cycles.
//
// hold_i == 0 is a plain one-deep register slice. A nonzero hold delays this
// source's messages relative to the others, which the directed race tests use
// to force an interleaving.
//
// One entry deep: a deeper stage could let a later message from the same
// source pass an earlier one. Backpressure keeps per-source order.

module msg_hold
  import coh_pkg::*;
(
  input  logic        clk,
  input  logic        rst_n,
  input  logic [7:0]  hold_i,

  input  logic        in_valid_i,
  output logic        in_ready_o,
  input  coh_msg_t    in_msg_i,

  output logic        out_valid_o,
  input  logic        out_ready_i,
  output coh_msg_t    out_msg_o
);

  coh_msg_t   held_q;
  logic       busy_q;
  logic [7:0] count_q;

  assign in_ready_o  = !busy_q;
  assign out_valid_o = busy_q && (count_q == 8'd0);
  assign out_msg_o   = held_q;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      held_q  <= '0;
      busy_q  <= 1'b0;
      count_q <= 8'd0;
    end else begin
      if (!busy_q) begin
        if (in_valid_i) begin
          held_q  <= in_msg_i;
          busy_q  <= 1'b1;
          count_q <= hold_i;
        end
      end else if (count_q != 8'd0) begin
        count_q <= count_q - 8'd1;
      end else if (out_ready_i) begin
        busy_q <= 1'b0;
      end
    end
  end

endmodule : msg_hold
