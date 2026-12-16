// NUM_PORTS x NUM_PORTS flit crossbar. Each output port takes the flit of the
// input port that won switch allocation for it. Combinational; the router
// registers the outputs.
//
// Pure muxing, no arbitration. At most one input per output is asserted in
// switch_allocator.

module crossbar
  import coh_pkg::*;
(
  input  logic  [NUM_PORTS-1:0]                 sel_valid_i,
  input  logic  [NUM_PORTS-1:0][PORT_W-1:0]     sel_port_i,
  input  flit_t [NUM_PORTS-1:0]                 in_flit_i,
  output logic  [NUM_PORTS-1:0]                 out_valid_o,
  output flit_t [NUM_PORTS-1:0]                 out_flit_o
);

  always_comb begin
    for (int unsigned o = 0; o < NUM_PORTS; o++) begin
      out_valid_o[o] = sel_valid_i[o];
      out_flit_o[o]  = in_flit_i[sel_port_i[o]];
    end
  end

endmodule : crossbar
