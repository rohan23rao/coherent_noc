// Two-entry ready/valid cut. Registers valid/data forward and ready backward,
// and still passes one transfer per cycle. All outputs registered.
//
// The second (skid) entry holds the beat already in flight when the
// downstream drops ready, so up_ready_o never depends on dn_ready_i.

module skid_buffer #(
  parameter int unsigned WIDTH = 8
) (
  input  logic              clk,
  input  logic              rst_n,

  input  logic              up_valid_i,
  output logic              up_ready_o,
  input  logic [WIDTH-1:0]  up_data_i,

  output logic              dn_valid_o,
  input  logic              dn_ready_i,
  output logic [WIDTH-1:0]  dn_data_o
);

  logic [WIDTH-1:0] data_q;
  logic             valid_q;
  logic [WIDTH-1:0] skid_data_q;
  logic             skid_valid_q;

  // accept upstream whenever the skid slot is free
  assign up_ready_o = !skid_valid_q;
  assign dn_valid_o = valid_q;
  assign dn_data_o  = data_q;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      data_q       <= '0;
      valid_q      <= 1'b0;
      skid_data_q  <= '0;
      skid_valid_q <= 1'b0;
    end else begin
      if (!valid_q || dn_ready_i) begin
        // output slot free or draining: refill it, skid slot first to keep
        // order
        if (skid_valid_q) begin
          data_q       <= skid_data_q;
          valid_q      <= 1'b1;
          skid_valid_q <= 1'b0;
          // upstream was held off while the skid slot was full, so nothing
          // arrives this cycle
        end else begin
          data_q  <= up_data_i;
          valid_q <= up_valid_i && up_ready_o;
        end
      end else if (up_valid_i && up_ready_o) begin
        // output slot occupied and stalled: park the arriving beat
        skid_data_q  <= up_data_i;
        skid_valid_q <= 1'b1;
      end
    end
  end

`ifndef SYNTHESIS
  a_valid_stable : assert property (@(posedge clk) disable iff (!rst_n)
    (dn_valid_o && !dn_ready_i) |=> dn_valid_o)
    else $error("skid_buffer: valid dropped before ready");

  a_data_stable : assert property (@(posedge clk) disable iff (!rst_n)
    (dn_valid_o && !dn_ready_i) |=> $stable(dn_data_o))
    else $error("skid_buffer: payload changed while stalled");

  a_no_overflow : assert property (@(posedge clk) disable iff (!rst_n)
    !(up_valid_i && up_ready_o && skid_valid_q))
    else $error("skid_buffer: accepted a beat with the skid slot already full");
`endif

endmodule : skid_buffer
