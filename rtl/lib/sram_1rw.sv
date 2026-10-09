// Behavioral single-port (1RW) SRAM. Used for L1 tags, L1 data, L2 tags and
// L2 data.
//
// Port contract:
//   - one port: no read and write in the same cycle; the controller arbitrates
//   - read latency is one cycle: rdata_o is valid the cycle after
//     en_i && !we_i
//   - rdata_o holds its previous value across a write cycle
//   - wmask_i picks the bytes a write changes; WIDTH is a multiple of 8
//
// Kept single-port: 2RW and 1R1W macros cost more area per bit.

module sram_1rw #(
  parameter  int unsigned WIDTH = 32,
  parameter  int unsigned DEPTH = 64,
  localparam int unsigned ADDR_BITS = (DEPTH > 1) ? $clog2(DEPTH) : 1
) (
  input  logic                    clk,
  input  logic                    en_i,
  input  logic                    we_i,
  input  logic [ADDR_BITS-1:0]    addr_i,
  input  logic [WIDTH-1:0]        wdata_i,
  input  logic [WIDTH/8-1:0]      wmask_i,
  output logic [WIDTH-1:0]        rdata_o
);

  logic [WIDTH-1:0] mem_q [DEPTH];
  logic [WIDTH-1:0] rdata_q;

  always_ff @(posedge clk) begin // no-reset: SRAM contents are undefined until written; a real macro has no reset port
    if (en_i) begin
      if (we_i) begin
        for (int unsigned b = 0; b < WIDTH / 8; b++) begin
          if (wmask_i[b]) mem_q[addr_i][b * 8 +: 8] <= wdata_i[b * 8 +: 8];
        end
      end else begin
        rdata_q <= mem_q[addr_i];
      end
    end
  end

  assign rdata_o = rdata_q;

endmodule : sram_1rw
