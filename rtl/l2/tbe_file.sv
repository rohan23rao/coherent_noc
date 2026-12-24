// Transaction buffer entries for a directory bank: one entry per line the
// directory is waiting on. Allocate and lookup are combinational; the directory
// decides and allocates in the same cycle.
//
// Each entry has a sim-only age counter. An assertion fires if an entry
// outlives TIMEOUT, which is the deadlock detector for the directory side.

module tbe_file
  import coh_pkg::*;
#(
  // Liveness bound in cycles. Raise it for configurations with a longer
  // worst-case round trip (mesh vs direct connection).
  parameter int unsigned TIMEOUT = TBE_TIMEOUT
) (
  // free-running: only the simulation-only age counters and the assertions
  // use it, so an entry's age is in real cycles while the bank's clock is off
  input  logic                        clk,
  // the bank's gated clock: the entries
  input  logic                        clk_g,
  input  logic                        rst_n,

  input  logic                        alloc_valid_i,
  output logic                        alloc_ready_o,
  input  tbe_state_e                  alloc_state_i,
  input  logic [LINE_ADDR_W-1:0]      alloc_addr_i,
  input  logic [L2_WAY_W-1:0]         alloc_way_i,
  input  logic [TILE_ID_W-1:0]        alloc_requester_i,
  input  logic signed [ACK_CNT_W-1:0] alloc_ack_cnt_i,
  output logic [TBE_IDX_W-1:0]        alloc_idx_o,

  input  logic [LINE_ADDR_W-1:0]      lookup_addr_i,
  output logic                        lookup_hit_o,
  output logic [TBE_IDX_W-1:0]        lookup_idx_o,

  input  logic                        ack_dec_valid_i,
  input  logic [TBE_IDX_W-1:0]        ack_dec_idx_i,

  input  logic                        free_valid_i,
  input  logic [TBE_IDX_W-1:0]        free_idx_i,

  output tbe_e [TBE_ENTRIES-1:0]      entries_o
);

  tbe_e [TBE_ENTRIES-1:0] tbe_q;
  assign entries_o = tbe_q;

  logic [TBE_ENTRIES-1:0] free_mask;
  logic [TBE_ENTRIES-1:0] cam_hit;

  always_comb begin
    for (int unsigned i = 0; i < TBE_ENTRIES; i++) begin
      free_mask[i] = !tbe_q[i].valid;
      cam_hit[i]   = tbe_q[i].valid && (tbe_q[i].addr == lookup_addr_i);
    end
  end

  assign alloc_ready_o = |free_mask;
  assign lookup_hit_o  = |cam_hit;

  always_comb begin
    alloc_idx_o  = '0;
    lookup_idx_o = '0;
    for (int unsigned i = TBE_ENTRIES; i > 0; i--) begin
      if (free_mask[i - 1]) begin
        alloc_idx_o = TBE_IDX_W'(i - 1);
      end
      if (cam_hit[i - 1]) begin
        lookup_idx_o = TBE_IDX_W'(i - 1);
      end
    end
  end

  always_ff @(posedge clk_g or negedge rst_n) begin
    if (!rst_n) begin
      for (int unsigned i = 0; i < TBE_ENTRIES; i++) begin
        tbe_q[i] <= '0;
      end
    end else begin
      if (free_valid_i) begin
        tbe_q[free_idx_i].valid <= 1'b0;
        tbe_q[free_idx_i].state <= TBE_INVALID;
      end

      if (ack_dec_valid_i) begin
        tbe_q[ack_dec_idx_i].ack_cnt <= tbe_q[ack_dec_idx_i].ack_cnt - ACK_CNT_W'(1);
      end

      if (alloc_valid_i && alloc_ready_o) begin
        tbe_q[alloc_idx_o].valid     <= 1'b1;
        tbe_q[alloc_idx_o].state     <= alloc_state_i;
        tbe_q[alloc_idx_o].addr      <= alloc_addr_i;
        tbe_q[alloc_idx_o].way       <= alloc_way_i;
        tbe_q[alloc_idx_o].requester <= alloc_requester_i;
        tbe_q[alloc_idx_o].ack_cnt   <= alloc_ack_cnt_i;
      end
    end
  end

`ifndef SYNTHESIS
  // sim only: cycles each entry has been live. Not part of tbe_e.
  logic [AGE_W-1:0] age_q [TBE_ENTRIES];

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      for (int unsigned i = 0; i < TBE_ENTRIES; i++) begin
        age_q[i] <= '0;
      end
    end else begin
      for (int unsigned i = 0; i < TBE_ENTRIES; i++) begin
        age_q[i] <= tbe_q[i].valid ? (age_q[i] + AGE_W'(1)) : '0;
      end
      if (alloc_valid_i && alloc_ready_o) begin
        age_q[alloc_idx_o] <= '0;
      end
    end
  end

  for (genvar i = 0; i < int'(TBE_ENTRIES); i++) begin : gen_tbe_asserts
    // directory-side deadlock detector
    a_tbe_liveness : assert property (@(posedge clk) disable iff (!rst_n)
      tbe_q[i].valid |-> (age_q[i] < AGE_W'(TIMEOUT)))
      else $error("tbe_file: entry %0d line %0h live for %0d cycles, over the liveness bound", i, tbe_q[i].addr, age_q[i]);
  end

  a_no_duplicate_address : assert property (@(posedge clk) disable iff (!rst_n)
    $onehot0(cam_hit))
    else $error("tbe_file: two entries share line address %0h", lookup_addr_i);

  a_free_live : assert property (@(posedge clk) disable iff (!rst_n)
    free_valid_i |-> tbe_q[free_idx_i].valid)
    else $error("tbe_file: freed entry %0d which was not allocated", free_idx_i);
`endif

endmodule : tbe_file
