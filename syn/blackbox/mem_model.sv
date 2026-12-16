// Synthesis stand-in for rtl/mem/mem_model.sv: same ports, no body.
// mem_model is a behavioural memory standing in for a memory controller and
// DRAM. Synthesizing it would give a 256 kbit register file; leaving it out
// would break the tile's port list.

module mem_model
  import coh_pkg::*;
// Parameter list copied from rtl/mem/mem_model.sv, defaults included. LATENCY
// keeps its coh_pkg::MEM_LATENCY default so that package parameter still has
// a reader and lint stays clean.
#(
  parameter  int unsigned MEM_LINES = 1024,
  parameter  int unsigned LATENCY   = MEM_LATENCY
) (
  input  logic                    clk,
  input  logic                    rst_n,
  input  logic                    req_valid_i,
  output logic                    req_ready_o,
  input  logic [LINE_ADDR_W-1:0]  req_addr_i,
  input  logic                    req_we_i,
  input  logic [LINE_W-1:0]       req_wdata_i,
  output logic                    resp_valid_o,
  output logic [LINE_W-1:0]       resp_rdata_o
);
  // empty: black box
endmodule : mem_model
