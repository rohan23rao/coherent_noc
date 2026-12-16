// Miss status holding registers. MSHR_ENTRIES entries, fully associative on
// line address. Lookup and allocate are combinational; both are used in S1.
//
// One MSHR per line: a second miss on a line that already has an entry stalls
// instead of merging. Two entries on one line would mean two fills racing for
// the same way.

module mshr_file
  import coh_pkg::*;
#(
  // Liveness bound in cycles. A parameter so a suspected deadlock can be rerun
  // with a larger bound: if it still fires it is a deadlock, otherwise a slow
  // path.
  parameter int unsigned TIMEOUT = MSHR_TIMEOUT
) (
  input  logic                          clk,
  input  logic                          rst_n,

  // ---- Allocate ----
  input  logic                          alloc_valid_i,
  output logic                          alloc_ready_o,
  input  logic [LINE_ADDR_W-1:0]        alloc_addr_i,
  input  l1_state_e                     alloc_state_i,
  input  core_op_e                      alloc_op_i,
  input  logic [WORD_W-1:0]             alloc_wdata_i,
  input  logic [BE_W-1:0]               alloc_be_i,
  input  logic [WORD_SEL_W-1:0]         alloc_word_sel_i,
  input  logic [CORE_TAG_W-1:0]         alloc_tag_i,
  input  logic [L1_WAY_W-1:0]           alloc_way_i,
  input  logic                          alloc_needs_wb_i,
  input  logic                          alloc_is_evict_i,
  // victim's dirty line, held in the entry's data field until the writeback
  // completes
  input  logic [LINE_W-1:0]             alloc_wb_data_i,
  input  logic [LINE_ADDR_W-1:0]        alloc_wb_addr_i,
  output logic [MSHR_IDX_W-1:0]         alloc_idx_o,

  // ---- CAM lookup ----
  input  logic [LINE_ADDR_W-1:0]        lookup_addr_i,
  output logic                          lookup_hit_o,
  output logic [MSHR_IDX_W-1:0]         lookup_idx_o,

  // ---- Update ----
  // one per cycle; the controller arbitrates between the VN1 and VN2 handlers
  input  logic                          upd_valid_i,
  input  logic [MSHR_IDX_W-1:0]         upd_idx_i,
  input  logic                          upd_set_state_i,
  input  l1_state_e                     upd_state_i,
  input  logic                          upd_set_data_i,
  input  logic [LINE_W-1:0]             upd_data_i,
  input  logic                          upd_ack_dec_i,
  input  logic                          upd_ack_add_i,
  input  logic                          upd_done_i,
  input  logic signed [ACK_CNT_W-1:0]   upd_ack_val_i,

  // ---- Free ----
  input  logic                          free_valid_i,
  input  logic [MSHR_IDX_W-1:0]         free_idx_i,

  // ---- Read-out ----
  output mshr_e [MSHR_ENTRIES-1:0]      entries_o
);

  mshr_e [MSHR_ENTRIES-1:0] mshr_q;

  assign entries_o = mshr_q;

  // ---- free-entry select and CAM ----
  logic [MSHR_ENTRIES-1:0] free_mask;
  logic [MSHR_ENTRIES-1:0] cam_hit;

  always_comb begin
    for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
      free_mask[i] = !mshr_q[i].valid;
      cam_hit[i]   = mshr_q[i].valid && (mshr_q[i].addr == lookup_addr_i);
    end
  end

  assign alloc_ready_o = |free_mask;
  assign lookup_hit_o  = |cam_hit;

  always_comb begin
    alloc_idx_o = '0;
    for (int unsigned i = MSHR_ENTRIES; i > 0; i--) begin
      if (free_mask[i - 1]) begin
        alloc_idx_o = MSHR_IDX_W'(i - 1);
      end
    end

    lookup_idx_o = '0;
    for (int unsigned i = MSHR_ENTRIES; i > 0; i--) begin
      if (cam_hit[i - 1]) begin
        lookup_idx_o = MSHR_IDX_W'(i - 1);
      end
    end
  end

  // ---- sequential ----
  // One-hot write selects. Every entry has its own enable, so no write goes
  // through a variable index into the packed array.
  logic [MSHR_ENTRIES-1:0] free_sel;
  logic [MSHR_ENTRIES-1:0] alloc_sel;
  logic [MSHR_ENTRIES-1:0] upd_sel;

  always_comb begin
    for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
      free_sel[i]  = free_valid_i && (free_idx_i == MSHR_IDX_W'(i));
      alloc_sel[i] = alloc_valid_i && alloc_ready_o && (alloc_idx_o == MSHR_IDX_W'(i));
      upd_sel[i]   = upd_valid_i && (upd_idx_i == MSHR_IDX_W'(i));
    end
  end

  // Later writes win within an entry: free, then allocate, then update.
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
        mshr_q[i] <= '0;
      end
    end else begin
      for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
        if (free_sel[i]) begin
          mshr_q[i].valid      <= 1'b0;
          mshr_q[i].data_valid <= 1'b0;
          mshr_q[i].state      <= L1_I;
          mshr_q[i].done       <= 1'b0;
        end

        if (alloc_sel[i]) begin
          mshr_q[i].valid      <= 1'b1;
          mshr_q[i].addr       <= alloc_addr_i;
          mshr_q[i].state      <= alloc_state_i;
          mshr_q[i].ack_cnt    <= '0;
          mshr_q[i].data       <= alloc_wb_data_i;
          mshr_q[i].data_valid <= 1'b0;
          mshr_q[i].op         <= alloc_op_i;
          mshr_q[i].wdata      <= alloc_wdata_i;
          mshr_q[i].be         <= alloc_be_i;
          mshr_q[i].word_sel   <= alloc_word_sel_i;
          mshr_q[i].core_tag   <= alloc_tag_i;
          mshr_q[i].victim_way <= alloc_way_i;
          mshr_q[i].needs_wb   <= alloc_needs_wb_i;
          mshr_q[i].wb_addr    <= alloc_wb_addr_i;
          mshr_q[i].is_evict   <= alloc_is_evict_i;
          mshr_q[i].done       <= 1'b0;
          mshr_q[i].fwd_pend   <= '0;
        end

        if (upd_sel[i]) begin
          if (upd_set_state_i) begin
            mshr_q[i].state <= upd_state_i;
          end
          if (upd_done_i) begin
            mshr_q[i].done <= 1'b1;
          end
          if (upd_set_data_i) begin
            mshr_q[i].data       <= upd_data_i;
            mshr_q[i].data_valid <= 1'b1;
          end
          // signed: Inv-Acks can arrive before the Data that carries the ack
          // count, so this goes negative until Data adds the count back
          if (upd_ack_dec_i && upd_ack_add_i) begin
            mshr_q[i].ack_cnt <= mshr_q[i].ack_cnt + upd_ack_val_i - ACK_CNT_W'(1);
          end else if (upd_ack_dec_i) begin
            mshr_q[i].ack_cnt <= mshr_q[i].ack_cnt - ACK_CNT_W'(1);
          end else if (upd_ack_add_i) begin
            mshr_q[i].ack_cnt <= mshr_q[i].ack_cnt + upd_ack_val_i;
          end
        end
      end
    end
  end

`ifndef SYNTHESIS
  // sim only: cycles each entry has been live. Not part of mshr_e.
  logic [AGE_W-1:0] age_q [MSHR_ENTRIES];

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
        age_q[i] <= '0;
      end
    end else begin
      for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
        age_q[i] <= mshr_q[i].valid ? (age_q[i] + AGE_W'(1)) : '0;
      end
      if (alloc_valid_i && alloc_ready_o) begin
        age_q[alloc_idx_o] <= '0;
      end
    end
  end

  for (genvar i = 0; i < int'(MSHR_ENTRIES); i++) begin : gen_mshr_asserts
    // Cache-side deadlock detector; the TBE bound covers the directory side.
    // Fires inside the design so the report names the entry and line on the
    // cycle the bound is crossed.
    a_mshr_liveness : assert property (@(posedge clk) disable iff (!rst_n)
      mshr_q[i].valid |-> (age_q[i] < AGE_W'(TIMEOUT)))
      else $error("mshr_file: entry %0d line %0h live for %0d cycles, over the liveness bound", i, mshr_q[i].addr, age_q[i]);
  end

  // two live MSHRs on one line would be two fills racing for the same way
  a_no_duplicate_address : assert property (@(posedge clk) disable iff (!rst_n)
    $onehot0(cam_hit))
    else $error("mshr_file: two valid entries share line address %0h", lookup_addr_i);

  a_alloc_into_free : assert property (@(posedge clk) disable iff (!rst_n)
    (alloc_valid_i && alloc_ready_o) |-> !mshr_q[alloc_idx_o].valid)
    else $error("mshr_file: allocated over a live entry %0d", alloc_idx_o);

  a_free_live : assert property (@(posedge clk) disable iff (!rst_n)
    free_valid_i |-> mshr_q[free_idx_i].valid)
    else $error("mshr_file: freed entry %0d which was not allocated", free_idx_i);

  a_no_alloc_on_cam_hit : assert property (@(posedge clk) disable iff (!rst_n)
    (alloc_valid_i && alloc_ready_o && (lookup_addr_i == alloc_addr_i))
      |-> !lookup_hit_o)
    else $error("mshr_file: allocated a second MSHR for line %0h", alloc_addr_i);
`endif

endmodule : mshr_file
