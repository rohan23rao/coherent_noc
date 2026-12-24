// Private L1 data cache with MESI coherence. 64 sets x 2 ways x 32 B, PIPT,
// write-back / write-allocate, non-blocking with an MSHR file. Protocol
// transitions come from l1_coh_fsm; this module feeds it events and carries out
// its actions.
//
// Priority, highest first:
//   1. VN2 responses      always sinkable; they own the MSHR update port
//   2. retirement         an MSHR whose transaction has completed
//   3. VN1 forwards       may stall on a transient state
//   4. new core requests
// Coherence traffic ahead of core requests is part of the deadlock argument: a
// core that keeps issuing cannot starve the responses other cores wait on.
//
// An eviction is its own MSHR transaction. A victim in M/E/S sits in MI_A /
// EI_A / SI_A until its Put-Ack and can still receive Fwd-GetS / Fwd-GetM for
// its line, so it needs its own CAM-matchable address.
//
// A core request that needs an eviction does not wait for the Put-Ack. It
// allocates the eviction MSHR, the victim is invalidated locally, and the
// request, still at the head of the pipeline, takes the freed way on its next
// try.
//
// ack_cnt is signed and lives in the MSHR. IM_AD + Inv-Ack takes it below zero
// when acks overtake the data; Data[ack=N] adds N back. The transaction is
// complete when the count is zero after the data has arrived.
//
// The tag array holds the coherence state of every resident or incoming line,
// transient states included. A miss writes tag and transient state at
// allocation so a forward for the line finds it; an upgrade (S + Store) moves
// the resident line to SM_AD in place. The MSHR holds the ack count, the core's
// tag and the final state to install at retirement, and no line data. Only an
// eviction keeps its state in the MSHR, because its array entry is already
// given up.
//
// Lines wait in buffers sized for the job. An arriving line goes through the
// fill buffer into its way in the next cycle. A dirty victim sits in the
// writeback buffer until its Put-Ack, and a forward for it is answered from
// there.
//
// The array state stays transient until retirement, which installs the stable
// state and answers the core. A load arriving between the data and the install
// stalls instead of reading the line under a state that is not final yet.
//
// Tag and state are flops, but no lookup reads the array in the cycle it
// decides. Each of the three lookups reads its set a cycle ahead into a row
// register, and every write to the array is also bypassed into the rows.
//
// The clock is gated for the whole cache when it has nothing to do: no
// request in the pipeline, no transaction to retire, nothing in an input
// register or an output queue. A miss that waits for the network does not keep
// the clock on. A request, a forward or a response turns the clock on in the
// cycle it arrives, so it is registered at the same edge as with a
// free-running clock.
//
// Before the cache is powered off it gives every line back. quiesce_i stops
// new core requests. flush_i then starts a walker that goes through the 64
// sets as a request at the head of the core pipeline, one that asks for
// nothing and evicts whatever it finds: the same Put, the same eviction MSHR
// and the same writeback buffer as an eviction that makes room for a miss.
// Forwards and invalidations are served throughout, so a flush is just a
// burst of evictions as far as the protocol can tell.

module l1_cache
  import coh_pkg::*;
#(
  parameter int unsigned MSHR_TO = MSHR_TIMEOUT,
  parameter bit          CLK_GATE_EN = 1'b1
) (
  input  logic                        clk,
  input  logic                        rst_n,
  input  logic [TILE_ID_W-1:0]        tile_id_i,

  input  logic                        core_req_valid_i,
  output logic                        core_req_ready_o,
  input  core_op_e                    core_op_i,
  input  logic [ADDR_W-1:0]           core_addr_i,
  input  logic [WORD_W-1:0]           core_wdata_i,
  input  logic [BE_W-1:0]             core_be_i,
  input  logic [CORE_TAG_W-1:0]       core_tag_i,

  output logic                        core_resp_valid_o,
  output logic [CORE_TAG_W-1:0]       core_resp_tag_o,
  output logic [WORD_W-1:0]           core_resp_rdata_o,

  // from the power controller
  input  logic                        quiesce_i,     // take no core request
  input  logic                        flush_i,       // evict every line
  output logic                        quiet_o,       // no core request in flight
  output logic                        flush_done_o,  // walked every set
  output logic                        idle_o,        // nothing in flight at all

  // VN0 out: requests to the home directory
  output logic                        vn0_valid_o,
  input  logic                        vn0_ready_i,
  output coh_msg_t                    vn0_msg_o,

  // VN1 in: forwards, invalidations, Put-Acks. May stall.
  input  logic                        vn1_valid_i,
  output logic                        vn1_ready_o,
  input  coh_msg_t                    vn1_msg_i,

  // VN2 in: responses. Never stalls.
  input  logic                        vn2_valid_i,
  output logic                        vn2_ready_o,
  input  coh_msg_t                    vn2_msg_i,

  // VN2 out: Inv-Acks, data to a requester, writeback data to a directory
  output logic                        vn2_valid_o,
  input  logic                        vn2_ready_i,
  output coh_msg_t                    vn2_msg_o,

  // Debug bus for the coherence checker. All ways of one set at once: SWMR is
  // per line across tiles, and the line can be in a different way in each tile.
  input  logic [L1_IDX_W-1:0]         dbg_set_i,
  output logic [L1_WAYS-1:0][3:0]     dbg_state_o,
  output logic [L1_WAYS-1:0][L1_TAG_W-1:0] dbg_tag_o,
  output logic [MSHR_ENTRIES-1:0]     dbg_mshr_valid_o
);

  // the forward handler is the only writer and waits when this is full; two
  // entries cover the two messages one forward can produce
  localparam int unsigned VN2_OUT_DEPTH = 2;
  // every queued request belongs to a live MSHR, so this never needs more
  localparam int unsigned VN0_OUT_DEPTH = MSHR_ENTRIES;

  // ---- clock ----
  // clk_g drives every flop and the data arrays. With CLK_GATE_EN = 0 it is
  // clk.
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

  // ---- arrays: tag and state in flops, data in SRAM ----
  l1_state_e           state_q [L1_SETS][L1_WAYS];
  logic [L1_TAG_W-1:0] tag_q   [L1_SETS][L1_WAYS];
  logic                plru_q  [L1_SETS];

  // Row registers. Each of the three lookups (core pipeline, forward,
  // response) knows a cycle ahead which set it will need, so the set's tags
  // and states are read then and the lookup compares against flops. The
  // 64-to-1 read is out of the cycle that also has to decide and write.
  //
  // A row is loaded with the array as it will be after this cycle's writes:
  // every writer below is also a bypass into the rows. a_*_row_current check
  // that a row in use equals the array.
  localparam int unsigned ROWS    = 3;
  localparam int unsigned ROW_S1  = 0;
  localparam int unsigned ROW_VN1 = 1;
  localparam int unsigned ROW_VN2 = 2;

  logic [L1_IDX_W-1:0] row_set     [ROWS];             // set the row holds next cycle
  l1_state_e           row_state_d [ROWS][L1_WAYS];
  l1_state_e           row_state_q [ROWS][L1_WAYS];
  logic [L1_TAG_W-1:0] row_tag_d   [ROWS][L1_WAYS];
  logic [L1_TAG_W-1:0] row_tag_q   [ROWS][L1_WAYS];
  logic                row_plru_d  [ROWS];
  logic                row_plru_q  [ROWS];

  // The writers of tag, state and replacement bit, in the order they are
  // applied: a later port wins.
  localparam int unsigned WR_PORTS  = 6;
  localparam int unsigned WR_VN1    = 0;   // forward changes a line's state
  localparam int unsigned WR_VN2    = 1;   // response advances a transient state
  localparam int unsigned WR_RETIRE = 2;   // finished miss: stable state and tag
  localparam int unsigned WR_HIT    = 3;   // core hit
  localparam int unsigned WR_EVICT  = 4;   // victim leaves the array
  localparam int unsigned WR_ALLOC  = 5;   // miss or upgrade claims its way

  logic                wr_en      [WR_PORTS];
  logic [L1_IDX_W-1:0] wr_set     [WR_PORTS];
  logic [L1_WAY_W-1:0] wr_way     [WR_PORTS];
  l1_state_e           wr_state   [WR_PORTS];
  logic                wr_tag_en  [WR_PORTS];
  logic [L1_TAG_W-1:0] wr_tag     [WR_PORTS];
  logic                wr_plru_en [WR_PORTS];

  // What the ports add up to for each entry: one write enable and one value.
  // An entry written this way is a register with an enable, and synthesis
  // can move the enable of a whole tag onto one clock gate.
  logic                state_we [L1_SETS][L1_WAYS];
  l1_state_e           state_wd [L1_SETS][L1_WAYS];
  logic                tag_we   [L1_SETS][L1_WAYS];
  logic [L1_TAG_W-1:0] tag_wd   [L1_SETS][L1_WAYS];
  logic                plru_we  [L1_SETS];
  logic                plru_wd  [L1_SETS];

  logic [L1_IDX_W-1:0] data_addr;
  logic                data_en   [L1_WAYS];
  logic                data_we   [L1_WAYS];
  logic [LINE_W-1:0]   data_wdata;
  logic [LINE_W/8-1:0] data_wmask;
  logic [LINE_W-1:0]   data_rdata[L1_WAYS];

  for (genvar w = 0; w < int'(L1_WAYS); w++) begin : gen_way
    sram_1rw #(.WIDTH(LINE_W), .DEPTH(L1_SETS)) u_data (
      .clk (clk_g), .en_i (data_en[w]), .we_i (data_we[w]),
      .addr_i (data_addr), .wdata_i (data_wdata), .wmask_i (data_wmask),
      .rdata_o (data_rdata[w])
    );
  end

  // ---- Output queues ----
  // ---- writeback buffer ----
  // Line of an evicted M or E victim, kept until the Put-Ack. The way is
  // reused before that, so a forward for the old line is answered from here,
  // and a PutM picks up its data from here when it leaves the request queue.
  logic [WB_ENTRIES-1:0]  wb_valid_q;
  logic [LINE_W-1:0]      wb_line_q [WB_ENTRIES];
  logic                   wb_avail;
  logic [WB_IDX_W-1:0]    wb_alloc_idx;

  assign wb_avail = !(&wb_valid_q);
  always_comb begin
    wb_alloc_idx = '0;
    for (int unsigned i = WB_ENTRIES; i > 0; i--) begin
      if (!wb_valid_q[i - 1]) wb_alloc_idx = WB_IDX_W'(i - 1);
    end
  end

  // The request queue holds headers only. Only PutM carries a line, and that
  // line is already in the writeback buffer.
  localparam int unsigned VN0_Q_W = COH_HDR_W + 1 + WB_IDX_W;

  logic                 vn0_q_wr_valid, vn0_q_wr_ready;
  coh_msg_t             vn0_q_wr_msg;
  logic                 vn0_q_wr_has_data;
  logic [VN0_Q_W-1:0]   vn0_q_rd_data;
  logic [COH_HDR_W-1:0] vn0_q_rd_hdr;
  logic                 vn0_q_rd_has_data;
  logic [WB_IDX_W-1:0]  vn0_q_rd_wb;

  fifo #(.WIDTH(VN0_Q_W), .DEPTH(VN0_OUT_DEPTH)) u_vn0_out (
    .clk (clk_g), .rst_n (rst_n),
    .wr_valid_i (vn0_q_wr_valid), .wr_ready_o (vn0_q_wr_ready),
    .wr_data_i ({vn0_q_wr_msg[COH_MSG_W-1:LINE_W], vn0_q_wr_has_data, wb_alloc_idx}),
    .rd_valid_o (vn0_valid_o), .rd_ready_i (vn0_ready_i),
    .rd_data_o (vn0_q_rd_data),
    .count_o (), .empty_o (), .full_o ()
  );
  assign {vn0_q_rd_hdr, vn0_q_rd_has_data, vn0_q_rd_wb} = vn0_q_rd_data;
  assign vn0_msg_o = coh_msg_t'({vn0_q_rd_hdr,
                                 vn0_q_rd_has_data ? wb_line_q[vn0_q_rd_wb]
                                                   : LINE_W'(0)});

  logic                 vn2_q_wr_valid, vn2_q_wr_ready;
  coh_msg_t             vn2_q_wr_msg;
  logic [COH_MSG_W-1:0] vn2_q_rd_data;

  fifo #(.WIDTH(COH_MSG_W), .DEPTH(VN2_OUT_DEPTH)) u_vn2_out (
    .clk (clk_g), .rst_n (rst_n),
    .wr_valid_i (vn2_q_wr_valid), .wr_ready_o (vn2_q_wr_ready),
    .wr_data_i (COH_MSG_W'(vn2_q_wr_msg)),
    .rd_valid_o (vn2_valid_o), .rd_ready_i (vn2_ready_i),
    .rd_data_o (vn2_q_rd_data),
    .count_o (), .empty_o (), .full_o ()
  );
  assign vn2_msg_o = coh_msg_t'(vn2_q_rd_data);

  // ---- MSHR file ----
  logic                       mshr_alloc_valid, mshr_alloc_ready;
  logic [LINE_ADDR_W-1:0]     mshr_alloc_addr;
  l1_state_e                  mshr_alloc_state;
  core_op_e                   mshr_alloc_op;
  logic [WORD_W-1:0]          mshr_alloc_wdata;
  logic [BE_W-1:0]            mshr_alloc_be;
  logic [WORD_SEL_W-1:0]      mshr_alloc_word;
  logic [CORE_TAG_W-1:0]      mshr_alloc_tag;
  logic [L1_WAY_W-1:0]        mshr_alloc_way;
  logic                       mshr_alloc_has_wb;
  logic                       mshr_alloc_is_evict;

  logic [LINE_ADDR_W-1:0]     mshr_lookup_addr;
  logic                       mshr_lookup_hit;

  logic                       mshr_upd_valid;
  logic [MSHR_IDX_W-1:0]      mshr_upd_idx;
  logic                       mshr_upd_set_state;
  l1_state_e                  mshr_upd_state;
  logic                       mshr_upd_set_word;
  logic [WORD_W-1:0]          mshr_upd_word;
  logic                       mshr_upd_ack_dec;
  logic                       mshr_upd_ack_add;
  logic signed [ACK_CNT_W-1:0] mshr_upd_ack_val;
  logic                       mshr_upd_done;

  logic                       mshr_free_valid;
  logic [MSHR_IDX_W-1:0]      mshr_free_idx;

  mshr_e [MSHR_ENTRIES-1:0]   mshr;

  mshr_file #(.TIMEOUT (MSHR_TO)) u_mshr (
    .clk (clk), .clk_g (clk_g), .rst_n (rst_n),
    .alloc_valid_i (mshr_alloc_valid), .alloc_ready_o (mshr_alloc_ready),
    .alloc_addr_i (mshr_alloc_addr), .alloc_state_i (mshr_alloc_state),
    .alloc_op_i (mshr_alloc_op), .alloc_wdata_i (mshr_alloc_wdata),
    .alloc_be_i (mshr_alloc_be), .alloc_word_sel_i (mshr_alloc_word),
    .alloc_tag_i (mshr_alloc_tag), .alloc_way_i (mshr_alloc_way),
    .alloc_is_evict_i (mshr_alloc_is_evict),
    .alloc_has_wb_i (mshr_alloc_has_wb), .alloc_wb_idx_i (wb_alloc_idx),
    .alloc_idx_o (),
    .lookup_addr_i (mshr_lookup_addr), .lookup_hit_o (mshr_lookup_hit),
    .lookup_idx_o (),
    .upd_valid_i (mshr_upd_valid), .upd_idx_i (mshr_upd_idx),
    .upd_set_state_i (mshr_upd_set_state), .upd_state_i (mshr_upd_state),
    .upd_set_word_i (mshr_upd_set_word), .upd_word_i (mshr_upd_word),
    .upd_ack_dec_i (mshr_upd_ack_dec), .upd_ack_add_i (mshr_upd_ack_add),
    .upd_ack_val_i (mshr_upd_ack_val), .upd_done_i (mshr_upd_done),
    .free_valid_i (mshr_free_valid), .free_idx_i (mshr_free_idx),
    .entries_o (mshr)
  );

  // ---- home bank for a line: addr[6:5], as a tile id ----
  function automatic logic [TILE_ID_W-1:0] home_of(input logic [LINE_ADDR_W-1:0] a);
    return TILE_ID_W'(line_home_bank(a));
  endfunction

  // ---- VN2 in: the sink. Always accepted; owns the MSHR update port ----
  // A response is registered on the way in and handled the cycle after, so the
  // MSHR lookup and the state update start from flops, not from the network
  // interface. Nothing can make it wait, so the register is never full.
  logic                  vn2_valid_q;
  coh_msg_t              vn2_msg_q;
  logic                  vn2_hit;
  logic [MSHR_IDX_W-1:0] vn2_idx;
  l1_event_e             vn2_event;
  l1_state_e             vn2_next;
  l1_action_t            vn2_act;
  logic                  vn2_take;

  assign vn2_take = vn2_valid_q;
  assign vn2_ready_o = 1'b1;   // VN2 is a sink

  always_comb begin
    vn2_event = EV_INV_ACK;
    unique case (vn2_msg_q.msg_type)
      MSG_DATA_E:     vn2_event = EV_DATA_E_DIR;
      MSG_DATA_DIR:   vn2_event = (vn2_msg_q.ack_count == '0) ? EV_DATA_DIR_A0
                                                              : EV_DATA_DIR_AGT0;
      MSG_DATA_OWNER: vn2_event = EV_DATA_OWNER;
      MSG_INV_ACK:    vn2_event = EV_INV_ACK;
      default: begin
        vn2_event = EV_INV_ACK;
        // guarded on valid: the idle bus is all zeros and message type 0 is a
        // legal VN0 encoding. Guarded on reset: a cache without supply is
        // held in reset and its registers mean nothing.
`ifndef SYNTHESIS
        if (vn2_valid_q && rst_n) begin
          $error("l1_cache: tile %0d got VN2 message type %0d", tile_id_i, vn2_msg_q.msg_type);
        end
`endif
      end
    endcase
  end

  // The MSHR this response belongs to. It was allocated before the request was
  // sent, so the response can always be sunk.
  logic [MSHR_ENTRIES-1:0] vn2_match;
  always_comb begin
    vn2_match = '0;
    for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
      vn2_match[i] = mshr[i].valid && (mshr[i].addr == vn2_msg_q.addr);
    end
  end
  assign vn2_hit = |vn2_match;
  always_comb begin
    vn2_idx = '0;
    for (int unsigned i = MSHR_ENTRIES; i > 0; i--) begin
      if (vn2_match[i - 1]) vn2_idx = MSHR_IDX_W'(i - 1);
    end
  end

  // the responding line's way; its state is in the array
  logic [L1_IDX_W-1:0] vn2_set;
  logic [L1_TAG_W-1:0] vn2_tag;
  logic [L1_WAYS-1:0]  vn2_way_mask;
  logic [L1_WAY_W-1:0] vn2_way;
  assign vn2_set = line_l1_index(vn2_msg_q.addr);
  assign vn2_tag = line_l1_tag(vn2_msg_q.addr);
  always_comb begin
    vn2_way_mask = '0;
    for (int unsigned w = 0; w < L1_WAYS; w++) begin
      vn2_way_mask[w] = (row_state_q[ROW_VN2][w] != L1_I) && (row_tag_q[ROW_VN2][w] == vn2_tag);
    end
    vn2_way = '0;
    for (int unsigned w = 0; w < L1_WAYS; w++) begin
      if (vn2_way_mask[w]) vn2_way = L1_WAY_W'(w);
    end
  end

  l1_coh_fsm u_vn2_fsm (
    .state_i (row_state_q[ROW_VN2][vn2_way]),
    .event_i (vn2_event),
    .next_state_o (vn2_next),
    .action_o (vn2_act)
  );

  // The table has IM_A and SM_A decrement and stay. Promotion to M when ack_cnt
  // reaches zero is done here, not at retirement, so a forward arriving next
  // cycle sees M. Also covers the early-ack race (R1): if acks overtook the
  // data, ack_cnt is negative and the ack count brings it to zero, so IM_AD +
  // Data[ack>0] goes straight to M without resting in IM_A.
  logic signed [ACK_CNT_W-1:0] vn2_ack_next;
  l1_state_e                   vn2_state_eff;

  logic vn2_complete;

  always_comb begin
    vn2_ack_next = vn2_hit ? mshr[vn2_idx].ack_cnt : '0;
    if (vn2_act.ack_add) begin
      vn2_ack_next = vn2_ack_next + ACK_CNT_W'(vn2_msg_q.ack_count);
    end
    if (vn2_act.ack_dec) begin
      vn2_ack_next = vn2_ack_next - ACK_CNT_W'(1);
    end
    vn2_state_eff = vn2_next;
    vn2_complete  = vn2_act.complete;
    if (((vn2_next == L1_IM_A) || (vn2_next == L1_SM_A)) && (vn2_ack_next == '0)) begin
      vn2_state_eff = L1_M;
      vn2_complete  = 1'b1;
    end
  end

  // ---- VN1 in: forwards, invalidations, Put-Acks. May stall. ----
  logic [L1_IDX_W-1:0]     vn1_set;
  logic [L1_TAG_W-1:0]     vn1_tag;
  logic [L1_WAYS-1:0]      vn1_hit_way;
  logic                    vn1_in_array;
  logic [L1_WAY_W-1:0]     vn1_way;
  logic [MSHR_ENTRIES-1:0] vn1_match;
  logic                    vn1_in_mshr;
  logic [MSHR_IDX_W-1:0]   vn1_idx;
  typedef enum logic [1:0] {
    V1_IDLE  = 2'd0,
    V1_READ  = 2'd1,
    V1_SEND  = 2'd2,
    V1_RDREQ = 2'd3
  } vn1_fsm_e;

  // The message is registered on the way in. vn1_ready_o is then a flop, and
  // the lookup and the decision to take the forward start from flops instead
  // of from the network interface.
  logic                  vn1_buf_valid_q;
  coh_msg_t              vn1_buf_q;

  vn1_fsm_e              vn1_fsm_q;
  coh_msg_t              vn1_msg_q;
  logic [LINE_W-1:0]     vn1_line_q;
  logic [L1_WAY_W-1:0]   vn1_way_q;

  l1_state_e               vn1_state;
  l1_event_e               vn1_event;
  l1_state_e               vn1_next;
  l1_action_t              vn1_act;

  assign vn1_set = line_l1_index(vn1_buf_q.addr);
  assign vn1_tag = line_l1_tag(vn1_buf_q.addr);

  always_comb begin
    vn1_hit_way = '0;
    for (int unsigned w = 0; w < L1_WAYS; w++) begin
      vn1_hit_way[w] = (row_state_q[ROW_VN1][w] != L1_I) && (row_tag_q[ROW_VN1][w] == vn1_tag);
    end
    vn1_way = '0;
    for (int unsigned w = 0; w < L1_WAYS; w++) begin
      if (vn1_hit_way[w]) vn1_way = L1_WAY_W'(w);
    end
    // Eviction entries only. A line with a miss outstanding also has an MSHR,
    // but its state is in the array; the entry's state field is unused and
    // would read as I for a line in IS_D or SM_AD.
    vn1_match = '0;
    for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
      vn1_match[i] = mshr[i].valid && mshr[i].is_evict &&
                     (mshr[i].addr == vn1_buf_q.addr);
    end
    vn1_idx = '0;
    for (int unsigned i = MSHR_ENTRIES; i > 0; i--) begin
      if (vn1_match[i - 1]) vn1_idx = MSHR_IDX_W'(i - 1);
    end
  end

  assign vn1_in_array = |vn1_hit_way;
  // Only an eviction keeps its state in the MSHR; every other state, transient
  // included, is in the array. The victim way is invalidated when the eviction
  // is allocated, so a line is either resident (array) or being evicted (MSHR).
  assign vn1_in_mshr = |vn1_match;
  assign vn1_state = vn1_in_mshr ? mshr[vn1_idx].state
                   : vn1_in_array ? row_state_q[ROW_VN1][vn1_way]
                   : L1_I;

  always_comb begin
    vn1_event = EV_INV;
    unique case (vn1_buf_q.msg_type)
      MSG_FWD_GETS: vn1_event = EV_FWD_GETS;
      MSG_FWD_GETM: vn1_event = EV_FWD_GETM;
      MSG_RECALL:     vn1_event = EV_FWD_GETM; // reuses the Fwd-GetM arc
      MSG_INV:        vn1_event = EV_INV;
      MSG_RECALL_INV: vn1_event = EV_INV;      // reuses the Inv arc
      MSG_PUT_ACK:  vn1_event = EV_PUT_ACK;
      default: begin
        vn1_event = EV_INV;
`ifndef SYNTHESIS
        if (vn1_buf_valid_q && rst_n) begin
          $error("l1_cache: tile %0d got VN1 message type %0d", tile_id_i, vn1_buf_q.msg_type);
        end
`endif
      end
    endcase
  end

  l1_coh_fsm u_vn1_fsm (
    .state_i (vn1_state),
    .event_i (vn1_event),
    .next_state_o (vn1_next),
    .action_o (vn1_act)
  );

  // ---- Retirement ----
  logic [MSHR_ENTRIES-1:0] retire_req;
  logic                    retire_valid;
  logic [MSHR_IDX_W-1:0]   retire_idx;
  logic                    retire_now;

  always_comb begin
    for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
      // a data transaction retires when its data has arrived and no acks
      // remain; an eviction retires on its Put-Ack
      retire_req[i] = mshr[i].valid && mshr[i].done;
    end
  end

  rr_arbiter #(.N(MSHR_ENTRIES)) u_retire_arb (
    .clk (clk_g), .rst_n (rst_n),
    .req_i (retire_req), .take_i (retire_now),
    .gnt_o (), .gnt_valid_o (retire_valid), .gnt_idx_o (retire_idx)
  );

  // ---- Core pipeline ----
  // Two request registers. The head (s1_*) is the request S1 works on and it
  // stays there until it is answered or gets an MSHR; a request that cannot
  // proceed is simply tried again. The one behind it (nx_*) is what makes
  // core_req_ready_o a function of flops: the core is told "not ready" when
  // nx is occupied, not when S1 finds out late in the cycle that it has to
  // retry. With every MSHR in use the head may be a miss that has to wait, so
  // nothing is taken behind it: nx is there to cover the late answer, not to
  // hold requests the cache cannot act on.
  //
  // S0 reads the array for whichever request will be at the head next cycle
  // if S1 succeeds now: the head itself when its data is not at the array
  // outputs, otherwise the request behind it. That read is a guess. If S1
  // does not finish, the array outputs belong to the wrong request, s1_valid_q
  // drops and the head is read again. A wasted read has no side effect.
  logic                   head_valid_q;
  logic                   s1_valid_q;     // array outputs are the head's
  logic [ADDR_W-1:0]      s1_addr_q;
  core_op_e               s1_op_q;
  logic [WORD_W-1:0]      s1_wdata_q;
  logic [BE_W-1:0]        s1_be_q;
  logic [CORE_TAG_W-1:0]  s1_tag_q;

  // Flush walker. While s1_flush_q is set the head is not a core request but
  // the walker looking at the set in s1_addr_q.
  logic                   s1_flush_q;
  logic                   fl_done_q;
  logic                   fl_start;
  logic                   fl_step;
  logic                   fl_last;
  logic                   fl_clean;
  logic [L1_WAY_W-1:0]    fl_way;
  logic                   no_data_mshr;

  logic                   nx_valid_q;
  logic [ADDR_W-1:0]      nx_addr_q;
  core_op_e               nx_op_q;
  logic [WORD_W-1:0]      nx_wdata_q;
  logic [BE_W-1:0]        nx_be_q;
  logic [CORE_TAG_W-1:0]  nx_tag_q;

  // S2: a store's bytes on their way into the data array
  logic                   s2_wr_q;
  logic [L1_IDX_W-1:0]    s2_set_q;
  logic [L1_WAY_W-1:0]    s2_way_q;
  logic [WORD_SEL_W-1:0]  s2_word_q;
  logic [WORD_W-1:0]      s2_wdata_q;
  logic [BE_W-1:0]        s2_be_q;

  // Fill buffer. A line arriving on VN2 is registered here and written to its
  // way in the next cycle, ahead of everything else, so one entry is enough
  // even with data arriving back to back. The way was claimed when the miss
  // was issued and stays in a transient state until the MSHR retires, so
  // nothing reads the line in between.
  logic                   fb_valid_q;
  logic [L1_IDX_W-1:0]    fb_set_q;
  logic [L1_WAY_W-1:0]    fb_way_q;
  logic [LINE_W-1:0]      fb_line_q;

  // a store write that lost the array port to a fill waits a cycle; S1 and
  // retirement do nothing meanwhile, so the S2 register is not overwritten
  logic                   s2_hold;
  assign s2_hold = s2_wr_q && fb_valid_q;

  // a line with a store's bytes laid over it
  function automatic logic [LINE_W-1:0] put_bytes(
      input logic [LINE_W-1:0]     line,
      input logic [WORD_SEL_W-1:0] word,
      input logic [WORD_W-1:0]     wdata,
      input logic [BE_W-1:0]       be);
    logic [LINE_W-1:0] r;
    r = line;
    for (int unsigned b = 0; b < BE_W; b++) begin
      if (be[b]) r[word * WORD_W + b * 8 +: 8] = wdata[b * 8 +: 8];
    end
    return r;
  endfunction

  logic                   array_free;
  logic                   s0_issue;
  // declared here because array_free below uses them (slang requires
  // declare-before-use)
  logic                   vn1_take;
  logic                   vn1_needs_array;
  logic                   s1_resp;
  logic                   s1_alloc;
  logic                   s1_evict;
  logic                   s1_done;
  logic                   core_fire;
  logic                   s0_for_head;

  assign core_req_ready_o = !quiesce_i && !s1_flush_q &&
                            !nx_valid_q && !(head_valid_q && !mshr_alloc_ready);
  assign core_fire        = core_req_valid_i && core_req_ready_o;

  // every select here comes from a flop, so the array address does not wait
  // for S1
  logic [ADDR_W-1:0]      s0_addr;
  assign s0_for_head = head_valid_q && !s1_valid_q;
  assign s0_addr     = s0_for_head ? s1_addr_q
                     : nx_valid_q  ? nx_addr_q
                     :               core_addr_i;

  logic [L1_IDX_W-1:0]    s1_set;
  logic [L1_TAG_W-1:0]    s1_tag;
  logic [WORD_SEL_W-1:0]  s1_word;
  logic [L1_WAYS-1:0]     s1_hit_way;
  logic                   s1_hit;
  logic [L1_WAY_W-1:0]    s1_hit_idx;
  logic [L1_WAY_W-1:0]    s1_victim;
  logic                   s1_victim_ok;
  logic [L1_WAYS-1:0]     set_reserved;
  logic [LINE_W-1:0]      s1_hit_line;
  logic [LINE_W-1:0]      s1_victim_line;
  logic [WORD_W-1:0]      s1_hit_word;
  logic [WORD_W-1:0]      s1_merged;
  logic [LINE_W-1:0]      s2_fwd [L1_WAYS];
  logic [WORD_W-1:0]      s1_rword;
  l1_state_e              s1_state;
  l1_event_e              s1_event;
  l1_state_e              s1_next;
  l1_action_t             s1_act;

  assign s1_set   = addr_l1_index(s1_addr_q);
  assign s1_tag   = addr_l1_tag(s1_addr_q);
  assign s1_word  = addr_word_sel(s1_addr_q);
  assign s1_event = (s1_op_q == OP_ST) ? EV_STORE : EV_LOAD;

  always_comb begin
    s1_hit_way = '0;
    for (int unsigned w = 0; w < L1_WAYS; w++) begin
      s1_hit_way[w] = (row_state_q[ROW_S1][w] != L1_I) && (row_tag_q[ROW_S1][w] == s1_tag);
    end
    s1_hit_idx = '0;
    for (int unsigned w = 0; w < L1_WAYS; w++) begin
      if (s1_hit_way[w]) s1_hit_idx = L1_WAY_W'(w);
    end
  end
  // the walker has no line of its own, so it never hits
  assign s1_hit   = !s1_flush_q && (|s1_hit_way);
  // the array holds transient states too, so this is the line's state whether
  // it is stable, filling or upgrading
  assign s1_state = s1_hit ? row_state_q[ROW_S1][s1_hit_idx] : L1_I;

  l1_coh_fsm u_s1_fsm (
    .state_i (s1_state), .event_i (s1_event),
    .next_state_o (s1_next), .action_o (s1_act)
  );

  always_comb begin
    set_reserved = '0;
    for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
      if (mshr[i].valid && !mshr[i].is_evict &&
          (line_l1_index(mshr[i].addr) == s1_set)) begin
        set_reserved[mshr[i].victim_way] = 1'b1;
      end
    end
  end

  // the walker's victim: the lowest way of its set that still holds a line
  always_comb begin
    fl_clean = 1'b1;
    fl_way   = '0;
    for (int unsigned w = L1_WAYS; w > 0; w--) begin
      if (row_state_q[ROW_S1][w - 1] != L1_I) begin
        fl_clean = 1'b0;
        fl_way   = L1_WAY_W'(w - 1);
      end
    end
  end

  always_comb begin
    s1_victim    = L1_WAY_W'(row_plru_q[ROW_S1]);
    s1_victim_ok = 1'b0;
    if (s1_flush_q) begin
      s1_victim    = fl_way;
      s1_victim_ok = 1'b1;
    end else if (!set_reserved[L1_WAY_W'(row_plru_q[ROW_S1])]) begin
      s1_victim    = L1_WAY_W'(row_plru_q[ROW_S1]);
      s1_victim_ok = 1'b1;
    end else begin
      for (int unsigned w = L1_WAYS; w > 0; w--) begin
        if (!set_reserved[w - 1]) begin
          s1_victim    = L1_WAY_W'(w - 1);
          s1_victim_ok = 1'b1;
        end
      end
    end
  end

  // S1 read the array a cycle ago; a store still in S2 is not in that data
  always_comb begin
    for (int unsigned w = 0; w < L1_WAYS; w++) begin
      s2_fwd[w] = data_rdata[w];
      if (s2_wr_q && (s2_set_q == s1_set) && (s2_way_q == L1_WAY_W'(w))) begin
        s2_fwd[w] = put_bytes(data_rdata[w], s2_word_q, s2_wdata_q, s2_be_q);
      end
    end
  end
  assign s1_hit_line    = s2_fwd[s1_hit_idx];
  assign s1_victim_line = s2_fwd[s1_victim];
  assign s1_hit_word    = s1_hit_line[s1_word * WORD_W +: WORD_W];

  always_comb begin
    s1_merged = s1_hit_word;
    for (int unsigned b = 0; b < BE_W; b++) begin
      if (s1_be_q[b]) s1_merged[b * 8 +: 8] = s1_wdata_q[b * 8 +: 8];
    end
  end

  assign s1_rword = (s1_op_q == OP_ST) ? s1_merged : s1_hit_word;

  // the victim's state decides which Put to send
  l1_state_e    victim_state;
  l1_event_e    victim_event;
  l1_state_e    victim_next;
  l1_action_t   victim_act;
  assign victim_state = row_state_q[ROW_S1][s1_victim];
  assign victim_event = EV_EVICT;

  l1_coh_fsm u_victim_fsm (
    .state_i (victim_state), .event_i (victim_event),
    .next_state_o (victim_next), .action_o (victim_act)
  );

  // an M or E victim may still be asked for its data by a forward
  logic victim_has_line;
  assign victim_has_line = victim_act.send_putm || victim_act.send_pute;

  logic mshr_addr_busy;
  assign mshr_lookup_addr = addr_line(s1_addr_q);
  assign mshr_addr_busy   = mshr_lookup_hit;

  // a victim with a transaction in flight cannot be evicted again
  logic [MSHR_ENTRIES-1:0] victim_busy_match;
  logic                    victim_busy;
  always_comb begin
    victim_busy_match = '0;
    for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
      victim_busy_match[i] = mshr[i].valid &&
        (mshr[i].addr == l1_line_addr(row_tag_q[ROW_S1][s1_victim], s1_set));
    end
    victim_busy = |victim_busy_match;
  end

  logic needs_evict;
  assign needs_evict = !s1_hit && s1_victim_ok &&
                       (row_state_q[ROW_S1][s1_victim] != L1_I);

  // The VN1 path owns the line it is working on; S1 must keep off it. Both read
  // a line's state combinationally and write it at the same edge, and S1's
  // writes come later in the always_ff, so S1 would win. Two cases:
  //   - Fwd-GetS taken for a line in M in the same cycle as a hit on it. The
  //     forward moves the line to S and S1 writes M back. The cache later
  //     evicts with PutM a line the others hold shared, and the following Inv
  //     lands in MI_A, which has no arc for it.
  //   - Forward taken for the line S1 picked as eviction victim. The eviction
  //     reads the pre-update state and sends the wrong Put.
  //
  // Uses valid, not take: a forward can wait at the input for several cycles
  // and S1 touching the line in that window is the same bug.
  //
  // The request replays. A store must not complete on a line that is being
  // given away; on the retry it finds the line in S and issues a GetM.
  //
  // No livelock: a forward is only blocked by a response, a retirement or an
  // array write, none of which a replaying request can sustain.
  logic s1_vn1_conflict;
  assign s1_vn1_conflict = vn1_buf_valid_q && vn1_in_array && (vn1_set == s1_set) &&
                           (s1_hit ? (vn1_way == s1_hit_idx)
                                   : (vn1_way == s1_victim));

  // Same for the response path, the third writer of a line's state. It is a
  // sink and never blocked, so S1 yields. Case: a load hits a line in SM_AD
  // (legal, the shared copy is still readable) and writes SM_AD back over the
  // SM_A that Data + ack count just wrote. The count then reaches zero in a
  // state with no completion arc and the MSHR never retires.
  logic s1_vn2_conflict;
  assign s1_vn2_conflict = vn2_take && vn2_hit && (vn2_set == s1_set) &&
                           (s1_hit ? (vn2_way == s1_hit_idx)
                                   : (vn2_way == s1_victim));

  logic s1_coh_conflict;
  assign s1_coh_conflict = s1_vn1_conflict || s1_vn2_conflict;

  // while the handler is still reading the array for a forward it accepted,
  // that line is not a replacement candidate
  logic victim_is_vn1_line;
  assign victim_is_vn1_line =
      (vn1_fsm_q != V1_IDLE) && (line_l1_index(vn1_msg_q.addr) == s1_set) &&
      (vn1_way_q == s1_victim);

  assign array_free = !s2_wr_q && !fb_valid_q && (vn1_fsm_q != V1_RDREQ);

  // A core request is accepted only when nothing of higher priority needs the
  // pipeline. It needs a coherence transaction whenever the table says to send
  // GetS or GetM: a miss (from I) or an upgrade (from S, which is a tag hit).
  logic s1_needs_txn;
  logic s1_is_upgrade;
  assign s1_needs_txn  = s1_act.send_gets || s1_act.send_getm;
  assign s1_is_upgrade = s1_hit && s1_needs_txn;

  // a finished miss answers first: retirement is known from flops, S1's hit
  // is the last thing in the cycle, and a run of hits cannot hold a miss off
  assign s1_resp   = s1_valid_q && s1_act.hit && !s1_coh_conflict && !s2_hold &&
                     !retire_valid;
  assign s1_evict  = s1_valid_q && s1_needs_txn && !s1_is_upgrade && !s2_hold &&
                     s1_victim_ok && needs_evict && !victim_is_vn1_line &&
                     !s1_coh_conflict &&
                     (!victim_has_line || wb_avail) &&
                     !victim_busy && mshr_alloc_ready && vn0_q_wr_ready;
  // a way the forward handler has still to read is not claimed for a new line
  assign s1_alloc  = s1_valid_q && s1_needs_txn && !s1_evict && !s2_hold &&
                     !s1_flush_q &&
                     (s1_is_upgrade ||
                      (s1_victim_ok && !needs_evict && !victim_is_vn1_line)) &&
                     !s1_coh_conflict &&
                     !mshr_addr_busy && mshr_alloc_ready && vn0_q_wr_ready;
  // The head leaves when it was answered or got its own transaction. A request
  // that only triggered an eviction stays: the Put frees the way and the retry
  // takes it.
  //
  // The walker leaves a set when every way in it is invalid. The controller
  // starts it once quiet_o says no core request is left anywhere, so that
  // every line it meets is in a stable state and no new line can appear
  // behind it. a_flush_starts_quiet holds the controller to that.
  always_comb begin
    no_data_mshr = 1'b1;
    for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
      if (mshr[i].valid && !mshr[i].is_evict) no_data_mshr = 1'b0;
    end
  end
  assign fl_step  = s1_flush_q && s1_valid_q && fl_clean && !s2_hold;
  assign fl_last  = (s1_set == L1_IDX_W'(L1_SETS - 1));
  assign fl_start = flush_i && !fl_done_q && !s1_flush_q;

  assign s1_done  = s1_resp || s1_alloc || fl_step;

  assign quiet_o      = !head_valid_q && !nx_valid_q && no_data_mshr &&
                        !core_resp_valid_o;
  assign flush_done_o = fl_done_q;

  assign s0_issue = array_free && (s0_for_head || nx_valid_q || core_fire);

  // ---- MSHR allocation ----
  always_comb begin
    mshr_alloc_valid    = s1_evict || s1_alloc;
    mshr_alloc_is_evict = s1_evict;
    mshr_alloc_has_wb   = s1_evict && victim_has_line;
    if (s1_evict) begin
      mshr_alloc_addr  = l1_line_addr(row_tag_q[ROW_S1][s1_victim], s1_set);
      mshr_alloc_state = victim_next;
      mshr_alloc_way   = s1_victim;
    end else begin
      mshr_alloc_addr  = addr_line(s1_addr_q);
      // final state to install at retirement, filled in when the transaction
      // completes; until then the array holds the transient state
      mshr_alloc_state = L1_I;
      mshr_alloc_way   = s1_is_upgrade ? s1_hit_idx : s1_victim;
    end
    mshr_alloc_op    = s1_op_q;
    mshr_alloc_wdata = s1_wdata_q;
    mshr_alloc_be    = s1_be_q;
    mshr_alloc_word  = s1_word;
    mshr_alloc_tag   = s1_tag_q;
  end

  // ---- Outgoing message generation ----
  coh_msg_t vn0_msg_new;
  always_comb begin
    vn0_msg_new = '0;
    vn0_msg_new.src       = tile_id_i;
    vn0_msg_new.requester = tile_id_i;
    if (s1_evict) begin
      vn0_msg_new.addr = l1_line_addr(row_tag_q[ROW_S1][s1_victim], s1_set);
      vn0_msg_new.dst  = home_of(vn0_msg_new.addr);
      if (victim_act.send_putm)      vn0_msg_new.msg_type = MSG_PUTM;
      else if (victim_act.send_pute) vn0_msg_new.msg_type = MSG_PUTE;
      else                           vn0_msg_new.msg_type = MSG_PUTS;
    end else begin
      vn0_msg_new.addr = addr_line(s1_addr_q);
      vn0_msg_new.dst  = home_of(vn0_msg_new.addr);
      vn0_msg_new.msg_type = s1_act.send_getm ? MSG_GETM : MSG_GETS;
    end
  end

  assign vn0_q_wr_valid = s1_evict || s1_alloc;
  assign vn0_q_wr_msg   = vn0_msg_new;
  assign vn0_q_wr_has_data = s1_evict && victim_act.send_putm;

  // VN1 forwards go through a small FSM. M/E + Fwd-GetS sends two messages
  // (data to the requester, refreshed copy to the directory), and the line has
  // to be read from the array because the forwarded address is not the one the
  // core pipeline looked up. The forward takes the array port for a cycle,
  // ahead of the core.
  logic                  vn1_send_req_q;   // data to the requester
  logic                  vn1_send_dir_q;   // refreshed copy to the directory
  logic                  vn1_send_ack_q;   // Inv-Ack

  logic vn1_needs_line;

  assign vn1_needs_line  = vn1_act.send_data_req || vn1_act.send_data_dir;
  assign vn1_needs_array = vn1_needs_line && !vn1_in_mshr;

  // The forward is taken, and the line's state changed, in one cycle. The
  // array read for its data follows when the port is free. The data cannot
  // change in between: the line is no longer writable, and the way is kept
  // from reuse until the handler is done (victim_is_vn1_line).
  assign vn1_take = (vn1_fsm_q == V1_IDLE) && vn1_buf_valid_q &&
                    !vn1_act.stall && !vn1_act.illegal &&
                    !(vn2_take && vn2_hit) &&
                    !retire_now;

  assign vn1_ready_o = !vn1_buf_valid_q;

  // outgoing VN2 message, from the latched forward
  coh_msg_t vn2_msg_new;
  always_comb begin
    vn2_msg_new = '0;
    vn2_msg_new.addr      = vn1_msg_q.addr;
    vn2_msg_new.src       = tile_id_i;
    vn2_msg_new.requester = tile_id_i;
    vn2_msg_new.data      = vn1_line_q;
    if (vn1_send_ack_q) begin
      // Inv comes from a cache taking the line, Recall-Inv from the home bank
      // taking the way back. The ack type says which: a tile can host both and
      // the network interface routes on type alone.
      vn2_msg_new.msg_type = (vn1_msg_q.msg_type == MSG_RECALL_INV)
                             ? MSG_RECALL_ACK : MSG_INV_ACK;
      vn2_msg_new.dst      = (vn1_msg_q.msg_type == MSG_RECALL_INV)
                             ? home_of(vn1_msg_q.addr) : vn1_msg_q.requester;
      vn2_msg_new.data     = '0;
    end else if (vn1_send_req_q) begin
      if (vn1_msg_q.msg_type == MSG_RECALL) begin
        // Recall reuses the Fwd-GetM arc, but the directory is reclaiming the
        // line, so the reply is WB-Data to the home bank instead of owner data
        // to a requesting cache.
        vn2_msg_new.msg_type = MSG_WB_DATA;
        vn2_msg_new.dst      = home_of(vn1_msg_q.addr);
      end else begin
        vn2_msg_new.msg_type = MSG_DATA_OWNER;
        vn2_msg_new.dst      = vn1_msg_q.requester;
      end
    end else begin
      // refreshed copy for the directory. Always sent on Fwd-GetS from E or M:
      // the directory cannot tell whether this core upgraded E->M silently.
      vn2_msg_new.msg_type = MSG_WB_DATA;
      vn2_msg_new.dst      = home_of(vn1_msg_q.addr);
    end
  end

  logic vn1_has_send;
  assign vn1_has_send = vn1_send_ack_q || vn1_send_req_q || vn1_send_dir_q;

  assign vn2_q_wr_valid = (vn1_fsm_q == V1_SEND) && vn1_has_send;
  assign vn2_q_wr_msg   = vn2_msg_new;

  // ---- Retire / fill ----
  logic [L1_IDX_W-1:0]   fill_set;
  logic [L1_WAY_W-1:0]   fill_way;
  logic                  retire_is_store;

  assign fill_set  = line_l1_index(mshr[retire_idx].addr);
  assign fill_way  = mshr[retire_idx].victim_way;
  assign retire_is_store = !mshr[retire_idx].is_evict && (mshr[retire_idx].op == OP_ST);

  // The line itself went to the array when it arrived. Retirement installs
  // the stable state, answers the core and, for a store, sends the store's
  // bytes through S2. It shares the response port and S2 with S1 and goes
  // ahead of it.
  assign retire_now = retire_valid && !s2_hold;

  // word handed back to the core, with a store's bytes merged in. Kept in the
  // MSHR's wdata field, which a store only needs for these same bytes.
  logic [WORD_W-1:0] vn2_word;
  always_comb begin
    vn2_word = vn2_msg_q.data[mshr[vn2_idx].word_sel * WORD_W +: WORD_W];
    if (mshr[vn2_idx].op == OP_ST) begin
      for (int unsigned b = 0; b < BE_W; b++) begin
        if (mshr[vn2_idx].be[b]) vn2_word[b * 8 +: 8] = mshr[vn2_idx].wdata[b * 8 +: 8];
      end
    end
  end

  // ---- data array port: fill, then store write, then forward read, then lookup ----
  always_comb begin
    data_addr  = addr_l1_index(s0_addr);
    data_wdata = '0;
    data_wmask = '0;
    for (int unsigned w = 0; w < L1_WAYS; w++) begin
      data_en[w] = 1'b0;
      data_we[w] = 1'b0;
    end
    if (fb_valid_q) begin
      data_addr = fb_set_q; data_wdata = fb_line_q; data_wmask = '1;
      data_en[fb_way_q] = 1'b1; data_we[fb_way_q] = 1'b1;
    end else if (s2_wr_q) begin
      data_addr  = s2_set_q;
      data_wdata = {(LINE_W / WORD_W){s2_wdata_q}};
      data_wmask[s2_word_q * BE_W +: BE_W] = s2_be_q;
      data_en[s2_way_q] = 1'b1; data_we[s2_way_q] = 1'b1;
    end else if (vn1_fsm_q == V1_RDREQ) begin
      // a forward reads the line it names, not the line the core pipeline
      // looked up; S0 does not issue this cycle
      data_addr = line_l1_index(vn1_msg_q.addr);
      for (int unsigned w = 0; w < L1_WAYS; w++) data_en[w] = 1'b1;
    end else if (s0_issue) begin
      data_addr = addr_l1_index(s0_addr);
      for (int unsigned w = 0; w < L1_WAYS; w++) data_en[w] = 1'b1;
    end
  end

  // ---- MSHR update arbitration: VN2 first (cannot be refused), then VN1 ----
  always_comb begin
    mshr_upd_valid     = 1'b0;
    mshr_upd_idx       = '0;
    mshr_upd_set_state = 1'b0;
    mshr_upd_state     = L1_I;
    mshr_upd_set_word  = 1'b0;
    mshr_upd_word      = '0;
    mshr_upd_ack_dec   = 1'b0;
    mshr_upd_ack_add   = 1'b0;
    mshr_upd_ack_val   = '0;
    mshr_upd_done      = 1'b0;

    if (vn2_take && vn2_hit) begin
      mshr_upd_valid     = 1'b1;
      mshr_upd_idx       = vn2_idx;
      // only the final state is recorded, once the transaction completes; the
      // array holds the transient state until then
      mshr_upd_set_state = vn2_complete;
      mshr_upd_state     = vn2_state_eff;
      mshr_upd_done      = vn2_complete;
      mshr_upd_set_word  = vn2_act.fill_data;
      mshr_upd_word      = vn2_word;
      mshr_upd_ack_dec   = vn2_act.ack_dec;
      mshr_upd_ack_add   = vn2_act.ack_add;
      mshr_upd_ack_val   = ACK_CNT_W'(vn2_msg_q.ack_count);
    end else if (vn1_take && vn1_in_mshr) begin
      // only an eviction keeps its state in the MSHR
      mshr_upd_valid     = 1'b1;
      mshr_upd_idx       = vn1_idx;
      mshr_upd_set_state = 1'b1;
      mshr_upd_state     = vn1_next;
      mshr_upd_done      = vn1_act.complete;
    end
  end

  assign mshr_free_valid = retire_now;
  assign mshr_free_idx   = retire_idx;

  // ---- array write ports ----
  always_comb begin
    for (int unsigned k = 0; k < WR_PORTS; k++) begin
      wr_en[k]      = 1'b0;
      wr_set[k]     = s1_set;
      wr_way[k]     = '0;
      wr_state[k]   = L1_I;
      wr_tag_en[k]  = 1'b0;
      wr_tag[k]     = s1_tag;
      wr_plru_en[k] = 1'b0;
    end

    // the state changes when the forward is accepted, so a second forward
    // for the same line sees the new state
    wr_en[WR_VN1]    = vn1_take && !vn1_in_mshr && vn1_in_array;
    wr_set[WR_VN1]   = vn1_set;
    wr_way[WR_VN1]   = vn1_way;
    wr_state[WR_VN1] = vn1_next;

    wr_en[WR_VN2]    = vn2_take && vn2_hit && !vn2_complete;
    wr_set[WR_VN2]   = vn2_set;
    wr_way[WR_VN2]   = vn2_way;
    wr_state[WR_VN2] = vn2_state_eff;

    wr_en[WR_RETIRE]      = retire_now && !mshr[retire_idx].is_evict;
    wr_set[WR_RETIRE]     = fill_set;
    wr_way[WR_RETIRE]     = fill_way;
    wr_state[WR_RETIRE]   = mshr[retire_idx].state;
    wr_tag_en[WR_RETIRE]  = 1'b1;
    wr_tag[WR_RETIRE]     = line_l1_tag(mshr[retire_idx].addr);
    wr_plru_en[WR_RETIRE] = 1'b1;

    wr_en[WR_HIT]      = s1_resp;
    wr_way[WR_HIT]     = s1_hit_idx;
    wr_state[WR_HIT]   = s1_next;
    wr_plru_en[WR_HIT] = 1'b1;

    // the victim leaves the array when its Put is issued; its transient
    // state moves to the eviction MSHR
    wr_en[WR_EVICT]      = s1_evict;
    wr_way[WR_EVICT]     = s1_victim;
    wr_state[WR_EVICT]   = L1_I;
    wr_plru_en[WR_EVICT] = 1'b1;

    // An upgrade keeps its line resident and readable and only changes the
    // state. A miss claims its way now with the transient state, so a
    // forward for the line finds it while the fill is in flight.
    wr_en[WR_ALLOC]      = s1_alloc;
    wr_way[WR_ALLOC]     = s1_is_upgrade ? s1_hit_idx : s1_victim;
    wr_state[WR_ALLOC]   = s1_next;
    wr_tag_en[WR_ALLOC]  = !s1_is_upgrade;
    wr_plru_en[WR_ALLOC] = 1'b1;
  end

  // ---- array entries: enable and value, the ports in order ----
  always_comb begin
    for (int unsigned s = 0; s < L1_SETS; s++) begin
      plru_we[s] = 1'b0;
      plru_wd[s] = 1'b0;
      for (int unsigned w = 0; w < L1_WAYS; w++) begin
        state_we[s][w] = 1'b0;
        state_wd[s][w] = L1_I;
        tag_we[s][w]   = 1'b0;
        tag_wd[s][w]   = '0;
      end
    end
    for (int unsigned k = 0; k < WR_PORTS; k++) begin
      if (wr_en[k]) begin
        state_we[wr_set[k]][wr_way[k]] = 1'b1;
        state_wd[wr_set[k]][wr_way[k]] = wr_state[k];
        if (wr_tag_en[k]) begin
          tag_we[wr_set[k]][wr_way[k]] = 1'b1;
          tag_wd[wr_set[k]][wr_way[k]] = wr_tag[k];
        end
        if (wr_plru_en[k]) begin
          plru_we[wr_set[k]] = 1'b1;
          plru_wd[wr_set[k]] = ~wr_way[k][0];
        end
      end
    end
  end

  // ---- row registers: next value ----
  // The set each lookup uses next cycle is known from flops and the inputs:
  // the S0 read address, the forward held in or entering its input register,
  // the response entering its register.
  always_comb begin
    row_set[ROW_S1]  = addr_l1_index(s0_addr);
    row_set[ROW_VN1] = vn1_buf_valid_q ? vn1_set : line_l1_index(vn1_msg_i.addr);
    row_set[ROW_VN2] = line_l1_index(vn2_msg_i.addr);

    for (int unsigned r = 0; r < ROWS; r++) begin
      for (int unsigned w = 0; w < L1_WAYS; w++) begin
        row_state_d[r][w] = state_q[row_set[r]][w];
        row_tag_d[r][w]   = tag_q[row_set[r]][w];
      end
      row_plru_d[r] = plru_q[row_set[r]];

      for (int unsigned k = 0; k < WR_PORTS; k++) begin
        if (wr_en[k] && (wr_set[k] == row_set[r])) begin
          row_state_d[r][wr_way[k]] = wr_state[k];
          if (wr_tag_en[k])  row_tag_d[r][wr_way[k]] = wr_tag[k];
          if (wr_plru_en[k]) row_plru_d[r] = ~wr_way[k][0];
        end
      end
    end
  end

  // ---- Sequential ----
  always_ff @(posedge clk_g or negedge rst_n) begin
    if (!rst_n) begin
      head_valid_q <= 1'b0;
      s1_flush_q <= 1'b0; fl_done_q <= 1'b0;
      s1_valid_q <= 1'b0; s1_addr_q <= '0; s1_op_q <= OP_LD;
      s1_wdata_q <= '0; s1_be_q <= '0; s1_tag_q <= '0;
      nx_valid_q <= 1'b0; nx_addr_q <= '0; nx_op_q <= OP_LD;
      nx_wdata_q <= '0; nx_be_q <= '0; nx_tag_q <= '0;
      vn1_buf_valid_q <= 1'b0; vn1_buf_q <= '0;
      vn2_valid_q <= 1'b0; vn2_msg_q <= '0;
      s2_wr_q <= 1'b0; s2_set_q <= '0; s2_way_q <= '0;
      s2_word_q <= '0; s2_wdata_q <= '0; s2_be_q <= '0;
      fb_valid_q <= 1'b0; fb_set_q <= '0; fb_way_q <= '0; fb_line_q <= '0;
      vn1_fsm_q <= V1_IDLE; vn1_msg_q <= '0; vn1_line_q <= '0;
      vn1_way_q <= '0; vn1_send_req_q <= 1'b0; vn1_send_dir_q <= 1'b0;
      vn1_send_ack_q <= 1'b0;
      core_resp_valid_o <= 1'b0; core_resp_tag_o <= '0; core_resp_rdata_o <= '0;
      wb_valid_q <= '0;
      for (int unsigned i = 0; i < WB_ENTRIES; i++) wb_line_q[i] <= '0;
      for (int unsigned r = 0; r < ROWS; r++) begin
        row_plru_q[r] <= 1'b0;
        for (int unsigned w = 0; w < L1_WAYS; w++) begin
          row_state_q[r][w] <= L1_I;
          row_tag_q[r][w]   <= '0;
        end
      end
      for (int unsigned s = 0; s < L1_SETS; s++) begin
        plru_q[s] <= 1'b0;
        for (int unsigned w = 0; w < L1_WAYS; w++) begin
          state_q[s][w] <= L1_I;
          tag_q[s][w]   <= '0;
        end
      end
    end else begin
      core_resp_valid_o <= 1'b0;
      s2_wr_q           <= s2_hold;

      // ---- VN1 input register ----
      if (vn1_valid_i && vn1_ready_o) begin
        vn1_buf_valid_q <= 1'b1;
        vn1_buf_q       <= vn1_msg_i;
      end else if (vn1_take) begin
        vn1_buf_valid_q <= 1'b0;
      end

      // ---- VN2 input register ----
      vn2_valid_q <= vn2_valid_i;
      if (vn2_valid_i) vn2_msg_q <= vn2_msg_i;

      // ---- Fill buffer: loaded by arriving data, drained the cycle after ----
      fb_valid_q <= vn2_take && vn2_hit && vn2_act.fill_data;
      if (vn2_take && vn2_hit && vn2_act.fill_data) begin
        fb_set_q  <= vn2_set;
        fb_way_q  <= mshr[vn2_idx].victim_way;
        fb_line_q <= vn2_msg_q.data;
      end

      // ---- VN1 forward FSM ----
      unique case (vn1_fsm_q)
        V1_IDLE: begin
          if (vn1_take) begin
            vn1_msg_q      <= vn1_buf_q;
            vn1_way_q      <= vn1_way;
            vn1_send_req_q <= vn1_act.send_data_req;
            vn1_send_dir_q <= vn1_act.send_data_dir;
            vn1_send_ack_q <= vn1_act.send_inv_ack;
            if (vn1_needs_line && vn1_in_mshr) begin
              vn1_line_q <= wb_line_q[mshr[vn1_idx].wb_idx];
              vn1_fsm_q  <= V1_SEND;
            end else if (vn1_needs_array) begin
              vn1_fsm_q <= V1_RDREQ;
            end else if (vn1_act.send_inv_ack) begin
              vn1_fsm_q <= V1_SEND;
            end
            // Put-Ack and anything else with no send finishes here
          end
        end

        V1_RDREQ: begin
          // the read goes out in the first cycle with no array write
          if (!fb_valid_q && !s2_wr_q) vn1_fsm_q <= V1_READ;
        end

        V1_READ: begin
          vn1_line_q <= data_rdata[vn1_way_q];
          vn1_fsm_q  <= V1_SEND;
        end

        V1_SEND: begin
          if (vn1_has_send) begin
            if (vn2_q_wr_ready) begin
              if (vn1_send_ack_q)      vn1_send_ack_q <= 1'b0;
              else if (vn1_send_req_q) vn1_send_req_q <= 1'b0;
              else                     vn1_send_dir_q <= 1'b0;
            end
          end else begin
            vn1_fsm_q <= V1_IDLE;
          end
        end

        default: begin
          vn1_fsm_q <= V1_IDLE;
`ifndef SYNTHESIS
          $error("l1_cache: tile %0d illegal VN1 state", tile_id_i);
`endif
        end
      endcase

      // ---- Retire ----
      if (retire_now) begin
        if (!mshr[retire_idx].is_evict) begin
          core_resp_valid_o           <= 1'b1;
          core_resp_tag_o             <= mshr[retire_idx].core_tag;
          core_resp_rdata_o           <= mshr[retire_idx].wdata;
        end
        if (retire_is_store) begin
          // the stable state and the store's bytes land a cycle apart; S1
          // forwards from S2 and a forward waits for S2 to drain
          s2_wr_q    <= 1'b1;
          s2_set_q   <= fill_set;
          s2_way_q   <= fill_way;
          s2_word_q  <= mshr[retire_idx].word_sel;
          s2_wdata_q <= mshr[retire_idx].wdata;
          s2_be_q    <= mshr[retire_idx].be;
        end
      end

      // ---- S1 ----
      if (s1_resp) begin
        core_resp_valid_o <= 1'b1;
        core_resp_tag_o   <= s1_tag_q;
        core_resp_rdata_o <= s1_rword;
        if (s1_op_q == OP_ST) begin
          s2_wr_q    <= 1'b1;
          s2_set_q   <= s1_set;
          s2_way_q   <= s1_hit_idx;
          s2_word_q  <= s1_word;
          s2_wdata_q <= s1_wdata_q;
          s2_be_q    <= s1_be_q;
        end
      end

      // ---- Writeback buffer ----
      for (int unsigned i = 0; i < WB_ENTRIES; i++) begin
        if (retire_now && mshr[retire_idx].is_evict && mshr[retire_idx].has_wb &&
            (mshr[retire_idx].wb_idx == WB_IDX_W'(i))) begin
          wb_valid_q[i] <= 1'b0;
        end
        if (s1_evict && victim_has_line && (wb_alloc_idx == WB_IDX_W'(i))) begin
          wb_valid_q[i] <= 1'b1;
          wb_line_q[i]  <= s1_victim_line;
        end
      end

      // ---- tag, state and replacement bit: each entry on its own enable ----
      for (int unsigned s = 0; s < L1_SETS; s++) begin
        if (plru_we[s]) plru_q[s] <= plru_wd[s];
        for (int unsigned w = 0; w < L1_WAYS; w++) begin
          if (state_we[s][w]) state_q[s][w] <= state_wd[s][w];
          if (tag_we[s][w])   tag_q[s][w]   <= tag_wd[s][w];
        end
      end

      for (int unsigned r = 0; r < ROWS; r++) begin
        for (int unsigned w = 0; w < L1_WAYS; w++) begin
          row_state_q[r][w] <= row_state_d[r][w];
          row_tag_q[r][w]   <= row_tag_d[r][w];
        end
        row_plru_q[r] <= row_plru_d[r];
      end

      // ---- request registers ----
      if (s1_done || !head_valid_q) begin
        // the head is free: the request behind it moves up, or a new one
        // lands there directly
        if (nx_valid_q) begin
          head_valid_q <= 1'b1;
          s1_addr_q <= nx_addr_q; s1_op_q <= nx_op_q; s1_wdata_q <= nx_wdata_q;
          s1_be_q <= nx_be_q; s1_tag_q <= nx_tag_q;
          nx_valid_q <= 1'b0;
        end else begin
          head_valid_q <= core_fire;
          if (core_fire) begin
            s1_addr_q <= core_addr_i; s1_op_q <= core_op_i; s1_wdata_q <= core_wdata_i;
            s1_be_q <= core_be_i; s1_tag_q <= core_tag_i;
          end
        end
        // ---- flush walker: first set, next set, or done ----
        if (fl_start) begin
          head_valid_q <= 1'b1;
          s1_flush_q   <= 1'b1;
          s1_addr_q    <= '0;
          s1_op_q      <= OP_LD;
        end else if (fl_step && !fl_last) begin
          head_valid_q <= 1'b1;
          s1_addr_q    <= ADDR_W'(s1_set + L1_IDX_W'(1)) << IDX_LSB;
        end else if (fl_step) begin
          head_valid_q <= 1'b0;
          s1_flush_q   <= 1'b0;
          fl_done_q    <= 1'b1;
        end
      end else if (core_fire) begin
        nx_valid_q <= 1'b1;
        nx_addr_q <= core_addr_i; nx_op_q <= core_op_i; nx_wdata_q <= core_wdata_i;
        nx_be_q <= core_be_i; nx_tag_q <= core_tag_i;
      end

      // The array outputs are the head's next cycle if a read went out now and
      // it was for the request that ends up at the head: the head itself, or
      // the one behind a head that finished.
      s1_valid_q <= s0_issue && (!s1_valid_q || s1_done);

      // The controller took the flush back: the walker gives up the head
      // where it stands. Evictions it started finish like any other.
      if (!flush_i) begin
        fl_done_q <= 1'b0;
        if (s1_flush_q) begin
          head_valid_q <= 1'b0;
          s1_flush_q   <= 1'b0;
          s1_valid_q   <= 1'b0;
        end
      end
    end
  end

  // ---- clock enable ----
  // Idle means every flop would keep its value at the next edge. The row
  // registers are the exception: they follow the address on the input buses,
  // but nothing reads a row unless a request, forward or response was
  // registered at the same edge, and that edge has the clock on.
  //
  // A miss that is waiting for the network needs no clock: the response turns
  // it on. An MSHR only counts as work once it is done and has to retire.
  //
  // A flush that has not finished is work, and so is one that was taken back
  // and still has its done flag to clear.
  logic busy;
  always_comb begin
    busy = head_valid_q || nx_valid_q || vn1_buf_valid_q || vn2_valid_q ||
           fb_valid_q || s2_wr_q || (vn1_fsm_q != V1_IDLE) ||
           core_resp_valid_o || vn0_valid_o || vn2_valid_o;
    for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
      if (mshr[i].valid && mshr[i].done) busy = 1'b1;
    end
  end
  // The clock also runs while reset is asserted, so every flop sees a clock
  // edge in reset and does not depend on the asynchronous reset alone.
  assign clk_en = !rst_n || core_req_valid_i || vn1_valid_i || vn2_valid_i ||
                  (flush_i != fl_done_q) || busy;

  // Nothing left that could still send, receive or change: the condition for
  // stopping the clock for good.
  logic any_mshr;
  always_comb begin
    any_mshr = 1'b0;
    for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
      if (mshr[i].valid) any_mshr = 1'b1;
    end
  end
  // A message arriving this cycle is not in any register yet, so it counts
  // here by its valid. The writeback buffer needs no term of its own: an
  // entry belongs to an eviction MSHR and is released with it.
  assign idle_o = !busy && !any_mshr && !vn1_valid_i && !vn2_valid_i;

  always_comb begin
    for (int unsigned w = 0; w < L1_WAYS; w++) begin
      dbg_state_o[w] = 4'(state_q[dbg_set_i][w]);
      dbg_tag_o[w]   = tag_q[dbg_set_i][w];
    end
  end
  always_comb begin
    for (int unsigned i = 0; i < MSHR_ENTRIES; i++) begin
      dbg_mshr_valid_o[i] = mshr[i].valid;
    end
  end

`ifndef SYNTHESIS
  a_s1_needs_head : assert property (@(posedge clk) disable iff (!rst_n)
    s1_valid_q |-> head_valid_q)
    else $error("l1_cache: tile %0d S1 valid with no request at the head", tile_id_i);

  a_flush_starts_quiet : assert property (@(posedge clk) disable iff (!rst_n)
    fl_start |-> (quiesce_i && quiet_o))
    else $error("l1_cache: tile %0d flush started with a core request in flight", tile_id_i);

  a_walker_owns_head : assert property (@(posedge clk) disable iff (!rst_n)
    s1_flush_q |-> (head_valid_q && !nx_valid_q && no_data_mshr))
    else $error("l1_cache: tile %0d flush walker without the head to itself", tile_id_i);

  // the eviction path assumes a stable victim; the walker must only meet those
  a_walker_sees_stable : assert property (@(posedge clk) disable iff (!rst_n)
    (s1_flush_q && s1_valid_q) |->
      (is_stable_l1(row_state_q[ROW_S1][0]) && is_stable_l1(row_state_q[ROW_S1][1])))
    else $error("l1_cache: tile %0d flush walker met a transient line at set %0d", tile_id_i, s1_set);

  a_wb_has_owner : assert property (@(posedge clk) disable iff (!rst_n)
    (wb_valid_q != '0) |-> any_mshr)
    else $error("l1_cache: tile %0d writeback buffer entry with no eviction", tile_id_i);

  a_no_request_while_quiesced : assert property (@(posedge clk) disable iff (!rst_n)
    quiesce_i |-> !core_fire)
    else $error("l1_cache: tile %0d took a core request while quiesced", tile_id_i);

  a_nx_behind_head : assert property (@(posedge clk) disable iff (!rst_n)
    nx_valid_q |-> head_valid_q)
    else $error("l1_cache: tile %0d request queued behind an empty head", tile_id_i);

  // a row register in use holds what the array holds for that set
  logic [ROWS-1:0] row_ok;
  always_comb begin
    logic [L1_IDX_W-1:0] used_set [ROWS];
    used_set[ROW_S1]  = s1_set;
    used_set[ROW_VN1] = vn1_set;
    used_set[ROW_VN2] = vn2_set;
    for (int unsigned r = 0; r < ROWS; r++) begin
      row_ok[r] = (row_plru_q[r] == plru_q[used_set[r]]);
      for (int unsigned w = 0; w < L1_WAYS; w++) begin
        if ((row_state_q[r][w] != state_q[used_set[r]][w]) ||
            (row_tag_q[r][w] != tag_q[used_set[r]][w])) begin
          row_ok[r] = 1'b0;
        end
      end
    end
  end

  a_s1_row_current : assert property (@(posedge clk) disable iff (!rst_n)
    s1_valid_q |-> row_ok[ROW_S1])
    else $error("l1_cache: tile %0d core row register differs from the array at set %0d", tile_id_i, s1_set);

  a_vn1_row_current : assert property (@(posedge clk) disable iff (!rst_n)
    vn1_buf_valid_q |-> row_ok[ROW_VN1])
    else $error("l1_cache: tile %0d forward row register differs from the array at set %0d", tile_id_i, vn1_set);

  a_vn2_row_current : assert property (@(posedge clk) disable iff (!rst_n)
    vn2_valid_q |-> row_ok[ROW_VN2])
    else $error("l1_cache: tile %0d response row register differs from the array at set %0d", tile_id_i, vn2_set);

  a_one_hit_way : assert property (@(posedge clk) disable iff (!rst_n)
    s1_valid_q |-> $onehot0(s1_hit_way))
    else $error("l1_cache: tile %0d has one line in two ways at set %0d", tile_id_i, s1_set);

  a_vn2_event_legal : assert property (@(posedge clk) disable iff (!rst_n)
    (vn2_take && vn2_hit) |-> !vn2_act.illegal)
    else $error("l1_cache: tile %0d illegal VN2 event %0d in state %0d", tile_id_i, vn2_event, mshr[vn2_idx].state);

  a_vn1_event_legal : assert property (@(posedge clk) disable iff (!rst_n)
    vn1_buf_valid_q |-> !vn1_act.illegal)
    else $error("l1_cache: tile %0d illegal VN1 event %0d in state %0d (a forward into II_A is R8, a directory bug)", tile_id_i, vn1_event, vn1_state);

  a_vn2_always_lands : assert property (@(posedge clk) disable iff (!rst_n)
    vn2_take |-> vn2_hit)
    else $error("l1_cache: tile %0d VN2 response for line %0h with no MSHR", tile_id_i, vn2_msg_q.addr);

  // $signed is required: a member read from a packed struct does not reliably
  // keep its signedness, and an unsigned compare sees -1 as 15 and fires on the
  // early-ack case. Completion tests == 0, so the protocol is not affected.
  a_ack_never_positive_after_data : assert property (@(posedge clk) disable iff (!rst_n)
    (vn2_take && vn2_hit && vn2_act.ack_add) |-> ($signed(mshr[vn2_idx].ack_cnt) <= 0))
    else $error("l1_cache: tile %0d ack count added onto a count of %0d, Data arrived twice", tile_id_i, $signed(mshr[vn2_idx].ack_cnt));
`endif

endmodule : l1_cache
