// L2 / directory bank controller. Home for the lines whose addr[6:5] selects
// this bank. The L2 is the last-level cache and the directory in one: directory
// metadata sits next to the L2 tag.
//
// VN2 in is a sink. It is buffered, vn2_ready_o is high unless the buffer is
// full, and an assertion checks that it never fills. The three-virtual-network
// deadlock argument needs responses to be accepted in bounded time without the
// receiver sending anything first. VN0 may stall.
//
// One request at a time. The VN0 head is not popped until the request commits;
// a request that hits a line in S_D stays at the head and is retried. That is
// head-of-line blocking for the whole bank, not a per-line stall.
//
// Every line the directory is waiting on has a TBE, including lines in S_D. S_D
// itself is in the metadata; the TBE is there so the liveness bound is one
// assertion over one structure.
//
// The clock is gated when the bank is idle: no request in service, both input
// queues empty. It is also gated while the bank waits for memory, and while
// it waits for the caches to answer: a request, a response or a memory reply
// turns the clock on in the cycle it arrives.

module dir_ctrl
  import coh_pkg::*;
#(
  parameter int unsigned BANK_ID     = 0,
  parameter bit          ENABLE_E    = 1'b0,
  parameter int unsigned TBE_TIMEOUT_P = TBE_TIMEOUT,
  parameter bit          CLK_GATE_EN = 1'b1
) (
  input  logic                        clk,
  input  logic                        rst_n,

  // ---- VN0 in: requests from L1s. May stall. ----
  input  logic                        vn0_valid_i,
  output logic                        vn0_ready_o,
  input  coh_msg_t                    vn0_msg_i,

  // ---- VN2 in: data responses from L1s. Must never stall. ----
  input  logic                        vn2_valid_i,
  output logic                        vn2_ready_o,
  input  coh_msg_t                    vn2_msg_i,

  // ---- VN1 out: forwards, invalidations, Put-Acks ----
  output logic                        vn1_valid_o,
  input  logic                        vn1_ready_i,
  output coh_msg_t                    vn1_msg_o,

  // ---- VN2 out: data ----
  output logic                        vn2_valid_o,
  input  logic                        vn2_ready_i,
  output coh_msg_t                    vn2_msg_o,

  // ---- Memory ----
  output logic                        mem_req_valid_o,
  input  logic                        mem_req_ready_i,
  output logic [LINE_ADDR_W-1:0]      mem_req_addr_o,
  output logic                        mem_req_we_o,
  output logic [LINE_W-1:0]           mem_req_wdata_o,
  input  logic                        mem_resp_valid_i,
  input  logic [LINE_W-1:0]           mem_resp_rdata_i,

  // ---- Debug ----
  input  logic [L2_IDX_W-1:0]         dbg_set_i,
  input  logic [L2_WAY_W-1:0]         dbg_way_i,
  output dir_meta_t                   dbg_meta_o
);

  // Requests are served one at a time and may wait in the network, so the
  // request queue only decouples the interface. The response queue is the
  // sink and stays deep enough never to fill.
  localparam int unsigned VN0_Q_DEPTH = 2;
  localparam int unsigned VN2_Q_DEPTH = 8;

  // ---- clock ----
  // clk_g drives every flop and the L2 arrays. With CLK_GATE_EN = 0 it is clk.
  logic clk_g;
  logic clk_en;

  if (CLK_GATE_EN) begin : gen_clk_gate
    clk_gate u_clk_gate (
      .clk_i     (clk),
      .en_i      (clk_en),
      .test_en_i (1'b0),
      .clk_o     (clk_g)
    );
  end else begin : gen_no_clk_gate
    assign clk_g = clk;
  end

  // ---- Input queues ----
  logic             vn0_q_rd_valid, vn0_q_rd_ready;
  logic [COH_MSG_W-1:0] vn0_q_rd_data;
  coh_msg_t         vn0_head;

  fifo #(.WIDTH(COH_MSG_W), .DEPTH(VN0_Q_DEPTH)) u_vn0_q (
    .clk (clk_g), .rst_n (rst_n),
    .wr_valid_i (vn0_valid_i), .wr_ready_o (vn0_ready_o),
    .wr_data_i  (COH_MSG_W'(vn0_msg_i)),
    .rd_valid_o (vn0_q_rd_valid), .rd_ready_i (vn0_q_rd_ready),
    .rd_data_o  (vn0_q_rd_data),
    .count_o (), .empty_o (), .full_o ()
  );
  assign vn0_head = coh_msg_t'(vn0_q_rd_data);

  logic             vn2_q_rd_valid, vn2_q_rd_ready;
  logic [COH_MSG_W-1:0] vn2_q_rd_data;
  coh_msg_t         vn2_head;
  logic             vn2_q_full;

  fifo #(.WIDTH(COH_MSG_W), .DEPTH(VN2_Q_DEPTH)) u_vn2_q (
    .clk (clk_g), .rst_n (rst_n),
    .wr_valid_i (vn2_valid_i), .wr_ready_o (vn2_ready_o),
    .wr_data_i  (COH_MSG_W'(vn2_msg_i)),
    .rd_valid_o (vn2_q_rd_valid), .rd_ready_i (vn2_q_rd_ready),
    .rd_data_o  (vn2_q_rd_data),
    .count_o (), .empty_o (), .full_o (vn2_q_full)
  );
  assign vn2_head = coh_msg_t'(vn2_q_rd_data);

  // ---- Storage ----
  logic                        l2_lookup_en;
  logic [L2_IDX_W-1:0]         l2_lookup_set;
  logic                        l2_wr_meta_en;
  logic                        l2_wr_data_en;
  logic [L2_IDX_W-1:0]         l2_wr_set;
  logic [L2_WAY_W-1:0]         l2_wr_way;
  dir_meta_t                   l2_wr_meta;
  logic [LINE_W-1:0]           l2_wr_data;
  dir_meta_t [L2_WAYS-1:0]     l2_meta;
  logic [LINE_W-1:0]           l2_data [L2_WAYS];

  l2_bank u_l2 (
    .clk          (clk_g),
    .rst_n        (rst_n),
    .lookup_en_i  (l2_lookup_en),
    .lookup_set_i (l2_lookup_set),
    .wr_meta_en_i (l2_wr_meta_en),
    .wr_set_i     (l2_wr_set),
    .wr_way_i     (l2_wr_way),
    .wr_meta_i    (l2_wr_meta),
    .wr_data_en_i (l2_wr_data_en),
    .wr_data_i    (l2_wr_data),
    .meta_o       (l2_meta),
    .data_o       (l2_data),
    .dbg_set_i    (dbg_set_i),
    .dbg_way_i    (dbg_way_i),
    .dbg_meta_o   (dbg_meta_o)
  );

  // ---- TBE file ----
  logic                        tbe_alloc_valid, tbe_alloc_ready;
  tbe_state_e                  tbe_alloc_state;
  logic [LINE_ADDR_W-1:0]      tbe_alloc_addr;
  logic [L2_WAY_W-1:0]         tbe_alloc_way;
  logic [TILE_ID_W-1:0]        tbe_alloc_requester;
  logic                        tbe_lookup_hit;
  logic [TBE_IDX_W-1:0]        tbe_lookup_idx;
  logic                        tbe_free_valid;
  logic [TBE_IDX_W-1:0]        tbe_free_idx;
  tbe_e [TBE_ENTRIES-1:0]      tbe;

  // ---- Controller state ----
  typedef enum logic [3:0] {
    D_IDLE     = 4'd0,
    D_LOOK     = 4'd1,
    D_MEM_REQ  = 4'd2,
    D_MEM_WAIT = 4'd3,
    D_EXEC     = 4'd4,
    D_WRDATA   = 4'd5,
    D_SEND     = 4'd6,
    D_BINV     = 4'd7,   // back-invalidation: set up the recall
    D_BSEND    = 4'd8,   // send the Invs / Recall
    D_BWB      = 4'd9,   // write the recalled dirty line back to memory
    D_BFREE    = 4'd10,  // release the way and the TBE
    D_MEM_WAIT_WB = 4'd11
  } dir_fsm_e;

  dir_fsm_e                 fsm_q;
  coh_msg_t                 cur_q;
  logic                     cur_from_vn2_q;
  logic [L2_IDX_W-1:0]      cur_set_q;
  logic [L2_WAY_W-1:0]      cur_way_q;
  dir_meta_t                old_meta_q;
  logic [LINE_W-1:0]        cur_line_q;
  logic [NUM_TILES-1:0]     inv_pend_q;
  logic                     send_data_q;
  logic                     send_data_e_q;
  logic                     send_put_ack_q;
  logic                     send_fwd_gets_q;
  logic                     send_fwd_getm_q;
  logic [ACK_FIELD_W-1:0]   ack_count_q;
  dir_meta_t                new_meta_q;

  // Back-invalidation. The L2 is inclusive, so a way can only be freed after
  // the line is removed from every L1 that holds it: Inv to each sharer, or a
  // Recall to the owner. Recall reuses the Fwd-GetM arc at the cache.
  logic [L2_WAY_W-1:0]      binv_way_q;
  dir_meta_t                binv_meta_q;
  logic [NUM_TILES-1:0]     binv_inv_pend_q;
  logic                     binv_recall_pend_q;
  logic                     binv_wb_pend_q;   // dirty data owed to memory
  logic [LINE_W-1:0]        binv_data_q;      // the victim's line, for memory
  logic [LINE_ADDR_W-1:0]   binv_addr_q;
  logic [TBE_IDX_W-1:0]     binv_tbe_idx_q;
  logic [TBE_IDX_W-1:0]     tbe_alloc_idx;

  // ---- Selection and lookup ----
  logic     take_vn2;
  logic     take_vn0;
  coh_msg_t sel_msg;

  // VN2 has priority: it is the sink, and it is what unblocks a line in S_D
  // that VN0 is stalled behind.
  assign take_vn2 = (fsm_q == D_IDLE) && vn2_q_rd_valid;
  assign take_vn0 = (fsm_q == D_IDLE) && !vn2_q_rd_valid && vn0_q_rd_valid;
  assign sel_msg  = take_vn2 ? vn2_head : vn0_head;

  assign l2_lookup_en  = (take_vn2 || take_vn0) && !l2_wr_data_en;
  assign l2_lookup_set = line_l2_index(sel_msg.addr);

  // ---- Way selection over the looked-up set ----
  logic [L2_WAYS-1:0]  hit_way_mask;
  logic                hit;
  logic [L2_WAY_W-1:0] hit_way;
  logic [L2_WAYS-1:0]  free_way_mask;
  logic                have_free_way;
  logic [L2_WAY_W-1:0] free_way;

  always_comb begin
    for (int unsigned w = 0; w < L2_WAYS; w++) begin
      hit_way_mask[w]  = l2_meta[w].valid &&
                         (l2_meta[w].tag == line_l2_tag(cur_q.addr));
      free_way_mask[w] = !l2_meta[w].valid;
    end
  end

  assign hit           = |hit_way_mask;
  assign have_free_way = |free_way_mask;

  // A way whose line has a live TBE is never a victim: that line is
  // mid-transaction. Asserted below.
  logic [L2_WAYS-1:0]  victim_ok_mask;
  logic                have_victim;
  logic [L2_WAY_W-1:0] victim_way;
  logic                binv_active_here;

  always_comb begin
    for (int unsigned w = 0; w < L2_WAYS; w++) begin
      automatic logic [LINE_ADDR_W-1:0] wl =
          {l2_meta[w].tag, cur_set_q, BANK_W'(BANK_ID)};
      automatic logic busy = 1'b0;
      for (int unsigned i = 0; i < TBE_ENTRIES; i++) begin
        if (tbe[i].valid && (tbe[i].addr == wl)) begin
          busy = 1'b1;
        end
      end
      victim_ok_mask[w] = l2_meta[w].valid && !busy;
    end
    have_victim = |victim_ok_mask;
    victim_way  = '0;
    for (int unsigned w = L2_WAYS; w > 0; w--) begin
      if (victim_ok_mask[w - 1]) victim_way = L2_WAY_W'(w - 1);
    end
    // back-invalidation already running in this set: the request waits instead
    // of starting a second one
    binv_active_here = 1'b0;
    for (int unsigned i = 0; i < TBE_ENTRIES; i++) begin
      if (tbe[i].valid && (tbe[i].state == TBE_INV_PEND) &&
          (line_l2_index(tbe[i].addr) == cur_set_q)) begin
        binv_active_here = 1'b1;
      end
    end
  end

  always_comb begin
    hit_way  = '0;
    free_way = '0;
    for (int unsigned w = L2_WAYS; w > 0; w--) begin
      if (hit_way_mask[w - 1])  hit_way  = L2_WAY_W'(w - 1);
      if (free_way_mask[w - 1]) free_way = L2_WAY_W'(w - 1);
    end
  end

  // ---- Event classification ----
  dir_event_e          dir_event;
  logic [NUM_TILES-1:0] req_bit;
  logic                is_owner;
  logic                is_last_sharer;

  assign req_bit        = NUM_TILES'(1) << cur_q.src;
  assign is_owner       = ((old_meta_q.dir_state == DIR_E) ||
                           (old_meta_q.dir_state == DIR_M)) &&
                          (old_meta_q.owner == cur_q.src);
  assign is_last_sharer = ((old_meta_q.sharers & ~req_bit) == '0);

  // Recall response: a VN2 message for a line whose TBE is in
  // back-invalidation. Handled outside the protocol table.
  logic binv_resp;
  assign binv_resp = (fsm_q == D_EXEC) && tbe_lookup_hit &&
                     (tbe[tbe_lookup_idx].state == TBE_INV_PEND) &&
                     ((cur_q.msg_type == MSG_RECALL_ACK) ||
                      (cur_q.msg_type == MSG_WB_DATA));

  logic binv_last_resp;
  assign binv_last_resp = binv_resp &&
                          ($signed(tbe[tbe_lookup_idx].ack_cnt) <= 1);

  always_comb begin
    dir_event = DEV_GETS;
    unique case (cur_q.msg_type)
      MSG_GETS:    dir_event = DEV_GETS;
      MSG_GETM:    dir_event = DEV_GETM;
      MSG_PUTS:    dir_event = is_last_sharer ? DEV_PUTS_LAST : DEV_PUTS_NOT_LAST;
      MSG_PUTM:    dir_event = is_owner ? DEV_PUTM_OWNER : DEV_PUTM_NON_OWNER;
      MSG_PUTE:    dir_event = is_owner ? DEV_PUTE_OWNER : DEV_PUTE_NON_OWNER;
      MSG_WB_DATA: dir_event = DEV_DATA;
      default: begin
        dir_event = DEV_GETS;
        // checked only once a message is latched; recall responses are handled
        // outside the table
`ifndef SYNTHESIS
        if ((fsm_q == D_EXEC) && !binv_resp) begin
          $error("dir_ctrl: bank %0d received message type %0d it cannot classify", BANK_ID, cur_q.msg_type);
        end
`endif
      end
    endcase
  end

  dir_action_t act;
  dir_state_e  next_dir;

  // A transition into S_D needs a TBE. With none free the request stalls at the
  // VN0 head and is retried. Safe because every live TBE waits on a VN2 message
  // and VN2 always has priority, so a TBE always frees.
  logic tbe_needed;
  logic tbe_needed_but_full;

  assign tbe_needed = (fsm_q == D_EXEC) && !act.stall && !act.illegal &&
                      (next_dir == DIR_S_D) && (old_meta_q.dir_state != DIR_S_D);
  assign tbe_needed_but_full = tbe_needed && !tbe_alloc_ready;

  dir_coh_fsm u_fsm (
    .enable_e_i   (ENABLE_E),
    .state_i      (old_meta_q.dir_state),
    .event_i      (dir_event),
    .next_state_o (next_dir),
    .action_o     (act)
  );

  // ---- Metadata update ----
  dir_meta_t new_meta;
  logic [NUM_TILES-1:0] owner_bit;
  assign owner_bit = NUM_TILES'(1) << old_meta_q.owner;

  always_comb begin
    new_meta = old_meta_q;
    new_meta.dir_state = next_dir;
    if (act.add_sharer)        new_meta.sharers = old_meta_q.sharers | req_bit;
    if (act.remove_sharer)     new_meta.sharers = old_meta_q.sharers & ~req_bit;
    if (act.clear_sharers)     new_meta.sharers = '0;
    if (act.sharers_owner_req) new_meta.sharers = owner_bit | req_bit;
    if (act.set_owner_req)     new_meta.owner   = cur_q.src;
    if (act.clear_owner)       new_meta.owner   = '0;
    if (act.copy_data_l2)      new_meta.data_valid = 1'b1;
    // an owner holding the line dirty makes the L2 copy stale
    if (act.send_data_e || (act.send_data && (next_dir == DIR_M))) begin
      new_meta.data_valid = 1'b0;
    end
    // PutE from the owner means it never wrote, so the L2 copy is current
    // again. Without this data_valid stays clear after an E grant, and a later
    // back-invalidation treats the copy as stale and frees the way without
    // writing it back.
    if (dir_event == DEV_PUTE_OWNER) new_meta.data_valid = 1'b1;
  end

  // S + GetM: invalidate every sharer except the requester
  logic [NUM_TILES-1:0] inv_targets;
  assign inv_targets = act.send_inv_others ? (old_meta_q.sharers & ~req_bit) : '0;

  logic [ACK_FIELD_W-1:0] ack_count;
  always_comb begin
    ack_count = '0;
    for (int unsigned t = 0; t < NUM_TILES; t++) begin
      if (inv_targets[t]) begin
        ack_count = ack_count + ACK_FIELD_W'(1);
      end
    end
  end

  // ---- Back-invalidation helpers ----
  logic [TILE_ID_W-1:0]  binv_inv_idx;
  logic [ACK_CNT_W-1:0]  binv_expect;
  logic [LINE_ADDR_W-1:0] binv_victim_addr;

  always_comb begin
    binv_inv_idx = '0;
    for (int unsigned t = NUM_TILES; t > 0; t--) begin
      if (binv_inv_pend_q[t - 1]) binv_inv_idx = TILE_ID_W'(t - 1);
    end
    // number of responses the recall will produce
    binv_expect = '0;
    if (binv_meta_q.dir_state == DIR_S) begin
      for (int unsigned t = 0; t < NUM_TILES; t++) begin
        if (binv_meta_q.sharers[t]) binv_expect = binv_expect + ACK_CNT_W'(1);
      end
    end else if ((binv_meta_q.dir_state == DIR_E) ||
                 (binv_meta_q.dir_state == DIR_M)) begin
      binv_expect = ACK_CNT_W'(1);
    end
  end

  assign binv_victim_addr = {binv_meta_q.tag, cur_set_q, BANK_W'(BANK_ID)};

  // ---- Outgoing messages ----
  logic [TILE_ID_W-1:0] inv_target_idx;
  always_comb begin
    inv_target_idx = '0;
    for (int unsigned t = NUM_TILES; t > 0; t--) begin
      if (inv_pend_q[t - 1]) begin
        inv_target_idx = TILE_ID_W'(t - 1);
      end
    end
  end

  logic send_vn2_now;
  logic send_vn1_now;

  assign send_vn2_now = (fsm_q == D_SEND) && (send_data_q || send_data_e_q);
  assign send_vn1_now = ((fsm_q == D_SEND) && !send_vn2_now &&
                         (send_put_ack_q || send_fwd_gets_q || send_fwd_getm_q ||
                          (|inv_pend_q)))
                        || ((fsm_q == D_BSEND) &&
                            ((|binv_inv_pend_q) || binv_recall_pend_q));

  always_comb begin
    vn2_valid_o = send_vn2_now;
    vn2_msg_o   = '0;
    vn2_msg_o.addr      = cur_q.addr;
    vn2_msg_o.src       = TILE_ID_W'(BANK_ID);
    vn2_msg_o.dst       = cur_q.src;
    vn2_msg_o.requester = cur_q.src;
    vn2_msg_o.data      = cur_line_q;
    vn2_msg_o.ack_count = ack_count_q;
    vn2_msg_o.msg_type  = send_data_e_q ? MSG_DATA_E : MSG_DATA_DIR;
  end

  always_comb begin
    vn1_valid_o = send_vn1_now;
    vn1_msg_o   = '0;
    vn1_msg_o.addr      = cur_q.addr;
    vn1_msg_o.src       = TILE_ID_W'(BANK_ID);
    vn1_msg_o.requester = cur_q.src;
    vn1_msg_o.data      = '0;
    vn1_msg_o.ack_count = '0;
    if (fsm_q == D_BSEND) begin
      // recall names the directory as requester so acks and data come back here
      vn1_msg_o.addr      = binv_victim_addr;
      vn1_msg_o.requester = TILE_ID_W'(BANK_ID);
      if (|binv_inv_pend_q) begin
        vn1_msg_o.msg_type = MSG_RECALL_INV;
        vn1_msg_o.dst      = binv_inv_idx;
      end else begin
        vn1_msg_o.msg_type = MSG_RECALL;
        vn1_msg_o.dst      = binv_meta_q.owner;
      end
    end else if (send_put_ack_q) begin
      vn1_msg_o.msg_type = MSG_PUT_ACK;
      vn1_msg_o.dst      = cur_q.src;
    end else if (send_fwd_gets_q) begin
      vn1_msg_o.msg_type = MSG_FWD_GETS;
      vn1_msg_o.dst      = old_meta_q.owner;
    end else if (send_fwd_getm_q) begin
      vn1_msg_o.msg_type = MSG_FWD_GETM;
      vn1_msg_o.dst      = old_meta_q.owner;
    end else begin
      vn1_msg_o.msg_type = MSG_INV;
      vn1_msg_o.dst      = inv_target_idx;
    end
  end

  // ---- Memory ----
  always_comb begin
    mem_req_valid_o = (fsm_q == D_MEM_REQ) || (fsm_q == D_BWB);
    mem_req_addr_o  = (fsm_q == D_BWB) ? binv_addr_q : cur_q.addr;
    mem_req_we_o    = (fsm_q == D_BWB);
    mem_req_wdata_o = binv_data_q;
  end

  // ---- Array write ports ----
  logic install_now;
  assign install_now = (fsm_q == D_MEM_WAIT) && mem_resp_valid_i;

  always_comb begin
    l2_wr_meta_en = 1'b0;
    l2_wr_data_en = 1'b0;
    l2_wr_set     = cur_set_q;
    l2_wr_way     = cur_way_q;
    l2_wr_meta    = new_meta_q;
    l2_wr_data    = cur_q.data;

    if (install_now) begin
      l2_wr_meta_en = 1'b1;
      l2_wr_data_en = 1'b1;
      l2_wr_data    = mem_resp_rdata_i;
      l2_wr_meta    = '0;
      l2_wr_meta.valid      = 1'b1;
      l2_wr_meta.tag        = line_l2_tag(cur_q.addr);
      l2_wr_meta.dir_state  = DIR_I;
      l2_wr_meta.sharers    = '0;
      l2_wr_meta.owner      = '0;
      l2_wr_meta.data_valid = 1'b1;
    end else if (fsm_q == D_WRDATA) begin
      // one cycle after D_EXEC, so new_meta_q is valid here
      l2_wr_meta_en = 1'b1;
      l2_wr_data_en = 1'b1;
      l2_wr_meta    = new_meta_q;
      l2_wr_data    = cur_q.data;
    end else if (fsm_q == D_BFREE) begin
      // release the way: no L1 holds the line and memory is up to date
      l2_wr_meta_en = 1'b1;
      l2_wr_way     = binv_way_q;
      l2_wr_meta    = '0;
    end else if (binv_resp) begin
      // recall responses do not write metadata; the way is released in D_BFREE
      l2_wr_meta_en = 1'b0;
    end else if ((fsm_q == D_EXEC) && !act.stall && !tbe_needed_but_full &&
                 !act.illegal && !act.copy_data_l2) begin
      // combinational new_meta, not the register: new_meta_q loads at the end
      // of this cycle and still holds the previous transaction's value
      l2_wr_meta_en = 1'b1;
      l2_wr_meta    = new_meta;
    end
  end

  // ---- Queue pop ----
  logic commit;
  assign commit = ((fsm_q == D_SEND) && !send_vn2_now && !send_vn1_now) || binv_resp;

  assign vn2_q_rd_ready = commit && cur_from_vn2_q;
  assign vn0_q_rd_ready = commit && !cur_from_vn2_q;

  // ---- TBE wiring ----
  logic binv_alloc;
  assign binv_alloc = (fsm_q == D_BINV);

  assign tbe_alloc_valid     = (tbe_needed && tbe_alloc_ready) || binv_alloc;
  assign tbe_alloc_state     = binv_alloc ? TBE_INV_PEND : TBE_WB_PEND;
  assign tbe_alloc_addr      = binv_alloc ? binv_victim_addr : cur_q.addr;
  assign tbe_alloc_way       = binv_alloc ? binv_way_q : cur_way_q;
  assign tbe_alloc_requester = binv_alloc ? TILE_ID_W'(BANK_ID) : cur_q.src;
  logic binv_free;
  assign binv_free = (fsm_q == D_BFREE);

  assign tbe_free_valid      = ((fsm_q == D_EXEC) && !act.stall && !act.illegal &&
                                (old_meta_q.dir_state == DIR_S_D) && act.copy_data_l2 &&
                                tbe_lookup_hit && !binv_resp) || binv_free;
  assign tbe_free_idx        = binv_free ? binv_tbe_idx_q : tbe_lookup_idx;

  tbe_file #(.TIMEOUT (TBE_TIMEOUT_P)) u_tbe (
    .clk               (clk),
    .clk_g             (clk_g),
    .rst_n             (rst_n),
    .alloc_valid_i     (tbe_alloc_valid),
    .alloc_ready_o     (tbe_alloc_ready),
    .alloc_state_i     (tbe_alloc_state),
    .alloc_addr_i      (tbe_alloc_addr),
    .alloc_way_i       (tbe_alloc_way),
    .alloc_requester_i (tbe_alloc_requester),
    .alloc_ack_cnt_i   (binv_alloc ? binv_expect : '0),
    .alloc_idx_o       (tbe_alloc_idx),
    .lookup_addr_i     (cur_q.addr),
    .lookup_hit_o      (tbe_lookup_hit),
    .lookup_idx_o      (tbe_lookup_idx),
    .ack_dec_valid_i   (binv_resp),
    .ack_dec_idx_i     (tbe_lookup_idx),
    .free_valid_i      (tbe_free_valid),
    .free_idx_i        (tbe_free_idx),
    .entries_o         (tbe)
  );

  // ---- clock enable ----
  // Work is a state that moves on by itself, or a queued message with the
  // controller free to take it. The two memory-wait states move only when
  // memory answers. An open TBE is not work: the bank goes back to idle after
  // it has sent, and the responses come in through the VN2 queue.
  logic mem_wait;
  logic busy;
  assign mem_wait = (fsm_q == D_MEM_WAIT) || (fsm_q == D_MEM_WAIT_WB);
  assign busy     = ((fsm_q != D_IDLE) && !mem_wait) ||
                    ((fsm_q == D_IDLE) && (vn0_q_rd_valid || vn2_q_rd_valid));
  // The clock also runs while reset is asserted, so every flop sees a clock
  // edge in reset and does not depend on the asynchronous reset alone.
  assign clk_en = !rst_n || vn0_valid_i || vn2_valid_i || mem_resp_valid_i ||
                  busy;

  // ---- Sequential ----
  always_ff @(posedge clk_g or negedge rst_n) begin
    if (!rst_n) begin
      fsm_q           <= D_IDLE;
      cur_q           <= '0;
      cur_from_vn2_q  <= 1'b0;
      cur_set_q       <= '0;
      cur_way_q       <= '0;
      old_meta_q      <= '0;
      cur_line_q      <= '0;
      inv_pend_q      <= '0;
      send_data_q     <= 1'b0;
      send_data_e_q   <= 1'b0;
      send_put_ack_q  <= 1'b0;
      send_fwd_gets_q <= 1'b0;
      send_fwd_getm_q <= 1'b0;
      ack_count_q     <= '0;
      new_meta_q      <= '0;
      binv_way_q         <= '0;
      binv_meta_q        <= '0;
      binv_inv_pend_q    <= '0;
      binv_recall_pend_q <= 1'b0;
      binv_wb_pend_q     <= 1'b0;
      binv_data_q        <= '0;
      binv_addr_q        <= '0;
      binv_tbe_idx_q     <= '0;
    end else begin
      unique case (fsm_q)
        D_IDLE: begin
          if (take_vn2 || take_vn0) begin
            cur_q          <= sel_msg;
            cur_from_vn2_q <= take_vn2;
            cur_set_q      <= line_l2_index(sel_msg.addr);
            fsm_q          <= D_LOOK;
          end
        end

        D_LOOK: begin
          cur_line_q <= l2_data[hit ? hit_way : (have_free_way ? free_way : victim_way)];
          if (hit) begin
            cur_way_q  <= hit_way;
            old_meta_q <= l2_meta[hit_way];
            fsm_q      <= D_EXEC;
          end else if (have_free_way) begin
            cur_way_q <= free_way;
            fsm_q     <= D_MEM_REQ;
          end else if (binv_active_here) begin
            // a way in this set is already being cleared: leave the request at
            // the VN0 head and retry
            fsm_q <= D_IDLE;
          end else begin
            // inclusive L2: the way cannot be reused until every L1 copy of the
            // victim is gone
            binv_way_q  <= victim_way;
            binv_meta_q <= l2_meta[victim_way];
            fsm_q       <= D_BINV;
          end
        end

        D_BINV: begin
          binv_addr_q    <= binv_victim_addr;
          binv_data_q    <= cur_line_q;
          binv_tbe_idx_q <= tbe_alloc_idx;
          // set up the recall; the response count depends on who holds the line
          if (binv_meta_q.dir_state == DIR_S) begin
            binv_inv_pend_q    <= binv_meta_q.sharers;
            binv_recall_pend_q <= 1'b0;
          end else if ((binv_meta_q.dir_state == DIR_E) ||
                       (binv_meta_q.dir_state == DIR_M)) begin
            binv_inv_pend_q    <= '0;
            binv_recall_pend_q <= 1'b1;
          end else begin
            // nobody holds it: free the way directly
            binv_inv_pend_q    <= '0;
            binv_recall_pend_q <= 1'b0;
          end
          binv_wb_pend_q <= binv_meta_q.data_valid;
          fsm_q <= D_BSEND;
        end

        D_BSEND: begin
          if (|binv_inv_pend_q) begin
            if (vn1_ready_i) begin
              binv_inv_pend_q[binv_inv_idx] <= 1'b0;
            end
          end else if (binv_recall_pend_q) begin
            if (vn1_ready_i) begin
              binv_recall_pend_q <= 1'b0;
            end
          end else if (binv_expect == '0) begin
            // nothing outstanding
            fsm_q <= binv_wb_pend_q ? D_BWB : D_BFREE;
          end else begin
            // responses come back on VN2 and are counted in D_EXEC
            fsm_q <= D_IDLE;
          end
        end

        D_BWB: begin
          if (mem_req_ready_i) begin
            fsm_q <= D_MEM_WAIT_WB;
          end
        end

        D_MEM_WAIT_WB: begin
          if (mem_resp_valid_i) begin
            fsm_q <= D_BFREE;
          end
        end

        D_BFREE: begin
          fsm_q <= D_IDLE;
        end

        D_MEM_REQ: begin
          if (mem_req_ready_i) begin
            fsm_q <= D_MEM_WAIT;
          end
        end

        D_MEM_WAIT: begin
          if (mem_resp_valid_i) begin
            // line installed this cycle; retry the request against it
            fsm_q <= D_IDLE;
          end
        end

        D_EXEC: begin
          if (binv_resp) begin
            // recall response: count it, keep its data if it has any, free the
            // way on the last one
            if (cur_q.msg_type == MSG_WB_DATA) begin
              binv_data_q    <= cur_q.data;
              binv_wb_pend_q <= 1'b1;
            end
            if (binv_last_resp) begin
              fsm_q <= (binv_wb_pend_q || (cur_q.msg_type == MSG_WB_DATA))
                       ? D_BWB : D_BFREE;
            end else begin
              fsm_q <= D_IDLE;
            end
          end else if (act.stall || tbe_needed_but_full) begin
            // leave the message at the VN0 head and retry
            fsm_q <= D_IDLE;
          end else begin
            new_meta_q      <= new_meta;
            cur_line_q      <= act.copy_data_l2 ? cur_q.data : cur_line_q;
            inv_pend_q      <= inv_targets;
            send_data_q     <= act.send_data;
            send_data_e_q   <= act.send_data_e;
            send_put_ack_q  <= act.send_put_ack;
            send_fwd_gets_q <= act.send_fwd_gets;
            send_fwd_getm_q <= act.send_fwd_getm;
            ack_count_q     <= ack_count;
            fsm_q           <= act.copy_data_l2 ? D_WRDATA : D_SEND;
          end
        end

        D_WRDATA: begin
          fsm_q <= D_SEND;
        end

        D_SEND: begin
          if (send_vn2_now && vn2_ready_i) begin
            send_data_q   <= 1'b0;
            send_data_e_q <= 1'b0;
          end else if (send_vn1_now && vn1_ready_i) begin
            if (send_put_ack_q) begin
              send_put_ack_q <= 1'b0;
            end else if (send_fwd_gets_q) begin
              send_fwd_gets_q <= 1'b0;
            end else if (send_fwd_getm_q) begin
              send_fwd_getm_q <= 1'b0;
            end else begin
              inv_pend_q[inv_target_idx] <= 1'b0;
            end
          end else if (commit) begin
            fsm_q <= D_IDLE;
          end
        end

        default: begin
          fsm_q <= D_IDLE;
`ifndef SYNTHESIS
          $error("dir_ctrl: bank %0d entered illegal state %0d", BANK_ID, fsm_q);
`endif
        end
      endcase
    end
  end

`ifndef SYNTHESIS
  // VN2 must be a sink
  a_vn2_never_backs_up : assert property (@(posedge clk) disable iff (!rst_n)
    !vn2_q_full)
    else $error("dir_ctrl: bank %0d VN2 input queue full, VN2 must be a sink", BANK_ID);

  // A line recorded as I or S cannot be dirty in any cache, so the L2 copy is
  // the only current one and data_valid must be set, or a back-invalidation may
  // drop it. In E, M and S_D a cache may hold a newer copy, so it may be clear.
  a_l2_copy_current : assert property (@(posedge clk) disable iff (!rst_n)
    (l2_wr_meta_en && l2_wr_meta.valid &&
     ((l2_wr_meta.dir_state == DIR_I) || (l2_wr_meta.dir_state == DIR_S)))
      |-> l2_wr_meta.data_valid)
    else $error("dir_ctrl: bank %0d set %0d way %0d written as state %0d with data_valid clear", BANK_ID, l2_wr_set, l2_wr_way, l2_wr_meta.dir_state);

  // recall responses are handled outside the table (binv_resp), so skip them
  a_no_illegal_event : assert property (@(posedge clk) disable iff (!rst_n)
    ((fsm_q == D_EXEC) && !binv_resp) |-> !act.illegal)
    else $error("dir_ctrl: bank %0d illegal event %0d in state %0d", BANK_ID, dir_event, old_meta_q.dir_state);

  // A full set needs at least one evictable way. If every way is
  // mid-transaction there is no victim and the request can never proceed.
  a_victim_available : assert property (@(posedge clk) disable iff (!rst_n)
    ((fsm_q == D_LOOK) && !hit && !have_free_way && !binv_active_here)
      |-> have_victim)
    else $error("dir_ctrl: bank %0d set %0d full and every way has a live TBE, no victim", BANK_ID, cur_set_q);

  // the victim is never a line that is mid-transaction
  a_victim_not_busy : assert property (@(posedge clk) disable iff (!rst_n)
    (fsm_q == D_BINV) |-> victim_ok_mask[binv_way_q])
    else $error("dir_ctrl: bank %0d chose way %0d as a victim while it had a live TBE", BANK_ID, binv_way_q);

  // inclusion: the expected response count must match the recorded copies
  a_recall_counts_every_copy : assert property (@(posedge clk) disable iff (!rst_n)
    ((fsm_q == D_BINV) && (binv_meta_q.dir_state == DIR_S))
      |-> (binv_expect != '0) || (binv_meta_q.sharers == '0))
    else $error("dir_ctrl: bank %0d is recalling a shared line but expects no acks", BANK_ID);

  a_tbe_alloc_into_free : assert property (@(posedge clk) disable iff (!rst_n)
    tbe_alloc_valid |-> tbe_alloc_ready)
    else $error("dir_ctrl: bank %0d allocated a TBE with none free", BANK_ID);

  // running out of TBEs is backpressure; never recovering is caught by the
  // liveness bound in tbe_file
  a_tbe_pressure_is_transient : assert property (@(posedge clk) disable iff (!rst_n)
    tbe_needed_but_full |-> !tbe_alloc_valid)
    else $error("dir_ctrl: bank %0d proceeded into S_D without a TBE", BANK_ID);
`endif

endmodule : dir_ctrl
