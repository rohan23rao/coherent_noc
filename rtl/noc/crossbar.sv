// NUM_PORTS x NUM_PORTS flit crossbar. Each output port takes the flit of the
// input port that won switch allocation for it. Combinational; the router
// registers the outputs.
//
// Pure muxing, no arbitration. sel_i is one-hot or zero per output (asserted
// in switch_allocator), so each output is an AND-OR over the inputs and
// reads zero when nothing is selected.

module crossbar
  import coh_pkg::*;
(
  input  logic  [NUM_PORTS-1:0]                 sel_valid_i,
  // [output port][input port]
  input  logic  [NUM_PORTS-1:0][NUM_PORTS-1:0]  sel_i,
  input  flit_t [NUM_PORTS-1:0]                 in_flit_i,
  output logic  [NUM_PORTS-1:0]                 out_valid_o,
  output flit_t [NUM_PORTS-1:0]                 out_flit_o
);

  logic [NUM_PORTS-1:0][FLIT_W-1:0] out_bits;

  always_comb begin
    for (int unsigned o = 0; o < NUM_PORTS; o++) begin
      out_valid_o[o] = sel_valid_i[o];
      out_bits[o]    = '0;
      for (int unsigned p = 0; p < NUM_PORTS; p++) begin
        out_bits[o] |= FLIT_W'(in_flit_i[p]) & {FLIT_W{sel_i[o][p]}};
      end
      out_flit_o[o] = flit_t'(out_bits[o]);
    end
  end

endmodule : crossbar
