// One tile: L1 data cache, the directory bank that is home for a quarter of
// the address space, the memory behind that bank, and the NIC that connects
// both to the tile's router.
//
// The L1 is a power domain of its own (PD_L1 in upf/tile.upf). Everything
// else here is always on: the bank is home for lines other tiles use, and
// the NIC is on the path of their messages. The power controller, the clock
// gate in front of the L1 and the isolation on its outputs are always on too
// and sit in this module. With PWR_GATE_EN = 0 none of them is built and the
// L1 is wired as before.
//
// The message path from the caches to the NIC is registered through msg_hold,
// with a programmable hold per vnet. At zero it is a plain pipeline register;
// the directed race tests raise it to force an interleaving on the same
// hardware.

module tile_top
  import coh_pkg::*;
#(
  parameter int unsigned TILE_ID   = 0,
  parameter int unsigned MEM_LINES = 1024,
  parameter int unsigned MEM_LAT   = 8,
  parameter bit          ENABLE_E  = 1'b1,
  parameter int unsigned TBE_TO    = TBE_TIMEOUT,
  parameter int unsigned MSHR_TO   = MSHR_TIMEOUT,
  parameter bit          CLK_GATE_EN = 1'b1,
  parameter bit          PWR_GATE_EN = 1'b1
) (
  input  logic                      clk,
  input  logic                      rst_n,

  // power: the L1 may be switched off, on request or after the core has
  // been idle for sleep_timeout_i cycles (0 = never); switch enable and its
  // acknowledge
  input  logic                      sleep_req_i,
  input  logic [SLEEP_TO_W-1:0]     sleep_timeout_i,
  output logic                      l1_sw_en_o,
  input  logic                      l1_sw_ack_i,
  output pwr_state_e                pwr_state_o,

  input  logic                      core_req_valid_i,
  output logic                      core_req_ready_o,
  input  core_op_e                  core_op_i,
  input  logic [ADDR_W-1:0]         core_addr_i,
  input  logic [WORD_W-1:0]         core_wdata_i,
  input  logic [BE_W-1:0]           core_be_i,
  input  logic [CORE_TAG_W-1:0]     core_tag_i,

  output logic                      core_resp_valid_o,
  output logic [CORE_TAG_W-1:0]     core_resp_tag_o,
  output logic [WORD_W-1:0]         core_resp_rdata_o,

  // router local port
  output logic                      flit_valid_o,
  output flit_t                     flit_o,
  input  logic                      credit_valid_i,
  input  logic [VC_SEL_W-1:0]       credit_vc_i,
  input  logic                      credit_tail_i,
  input  logic                      flit_valid_i,
  input  flit_t                     flit_i,
  output logic                      credit_valid_o,
  output logic [VC_SEL_W-1:0]       credit_vc_o,
  output logic                      credit_tail_o,

  // message-path hold in cycles, per virtual network
  input  logic [7:0]                hold_vn0_i,
  input  logic [7:0]                hold_vn1_i,
  input  logic [7:0]                hold_vn2_i,
  input  logic [7:0]                hold_vn2_dir_i,

  // debug
  input  logic [L1_IDX_W-1:0]       dbg_set_i,
  output logic [L1_WAYS-1:0][3:0]   dbg_state_o,
  output logic [L1_WAYS-1:0][L1_TAG_W-1:0] dbg_tag_o,
  output logic [MSHR_ENTRIES-1:0]   dbg_mshr_valid_o,
  input  logic [L2_IDX_W-1:0]       dbg_dir_set_i,
  input  logic [L2_WAY_W-1:0]       dbg_dir_way_i,
  output dir_meta_t                 dbg_dir_meta_o
);

  // module outputs, before the hold
  logic     l1_vn0_rv, l1_vn0_rr;  coh_msg_t l1_vn0_rm;
  logic     l1_vn2_rv, l1_vn2_rr;  coh_msg_t l1_vn2_rm;
  logic     d_vn1_rv,  d_vn1_rr;   coh_msg_t d_vn1_rm;
  logic     d_vn2_rv,  d_vn2_rr;   coh_msg_t d_vn2_rm;

  // held versions, as seen by the NIC
  logic     l1_vn0_v, l1_vn0_r;    coh_msg_t l1_vn0_m;
  logic     l1_vn2_v, l1_vn2_r;    coh_msg_t l1_vn2_m;
  logic     d_vn1_v,  d_vn1_r;     coh_msg_t d_vn1_m;
  logic     d_vn2_v,  d_vn2_r;     coh_msg_t d_vn2_m;

  // inbound from the NIC
  logic     l1_vn1_iv, l1_vn1_ir;  coh_msg_t l1_vn1_im;
  logic     l1_vn2_iv, l1_vn2_ir;  coh_msg_t l1_vn2_im;
  logic     d_vn0_iv,  d_vn0_ir;   coh_msg_t d_vn0_im;
  logic     d_vn2_iv,  d_vn2_ir;   coh_msg_t d_vn2_im;

  // ---- L1 power domain ----
  // What the L1 drives, before isolation. Nothing but u_l1_iso reads these.
  // The l1o_* nets are the L1's own pins; in simulation the raw_* nets carry
  // noise instead while the L1 has no supply.
  logic                             l1o_core_req_ready;
  logic                             l1o_core_resp_valid;
  logic [CORE_TAG_W-1:0]            l1o_core_resp_tag;
  logic [WORD_W-1:0]                l1o_core_resp_rdata;
  logic                             l1o_vn0_valid;
  coh_msg_t                         l1o_vn0_msg;
  logic                             l1o_vn1_ready;
  logic                             l1o_vn2_ready;
  logic                             l1o_vn2_valid;
  coh_msg_t                         l1o_vn2_msg;
  logic [L1_WAYS-1:0][3:0]          l1o_dbg_state;
  logic [L1_WAYS-1:0][L1_TAG_W-1:0] l1o_dbg_tag;
  logic [MSHR_ENTRIES-1:0]          l1o_dbg_mshr_valid;
  logic                             l1o_quiet, l1o_flush_done, l1o_idle;

  logic                             raw_core_req_ready;
  logic                             raw_core_resp_valid;
  logic [CORE_TAG_W-1:0]            raw_core_resp_tag;
  logic [WORD_W-1:0]                raw_core_resp_rdata;
  logic                             raw_vn0_valid;
  coh_msg_t                         raw_vn0_msg;
  logic                             raw_vn1_ready;
  logic                             raw_vn2_ready;
  logic                             raw_vn2_valid;
  coh_msg_t                         raw_vn2_msg;
  logic [L1_WAYS-1:0][3:0]          raw_dbg_state;
  logic [L1_WAYS-1:0][L1_TAG_W-1:0] raw_dbg_tag;
  logic [MSHR_ENTRIES-1:0]          raw_dbg_mshr_valid;
  logic                             raw_quiet, raw_flush_done, raw_idle;

  // the L1's clock, reset and controls, all from the always-on side
  logic clk_g;
  logic l1_rst_n;
  logic l1_quiesce;
  logic l1_flush;

  l1_cache #(.MSHR_TO (MSHR_TO), .CLK_GATE_EN (CLK_GATE_EN)) u_l1 (
    .clk (clk_g), .rst_n (l1_rst_n), .tile_id_i (TILE_ID_W'(TILE_ID)),
    .core_req_valid_i (core_req_valid_i), .core_req_ready_o (l1o_core_req_ready),
    .core_op_i (core_op_i), .core_addr_i (core_addr_i),
    .core_wdata_i (core_wdata_i), .core_be_i (core_be_i),
    .core_tag_i (core_tag_i),
    .core_resp_valid_o (l1o_core_resp_valid), .core_resp_tag_o (l1o_core_resp_tag),
    .core_resp_rdata_o (l1o_core_resp_rdata),
    .quiesce_i (l1_quiesce), .flush_i (l1_flush),
    .quiet_o (l1o_quiet), .flush_done_o (l1o_flush_done), .idle_o (l1o_idle),
    .vn0_valid_o (l1o_vn0_valid), .vn0_ready_i (l1_vn0_rr), .vn0_msg_o (l1o_vn0_msg),
    .vn1_valid_i (l1_vn1_iv), .vn1_ready_o (l1o_vn1_ready), .vn1_msg_i (l1_vn1_im),
    .vn2_valid_i (l1_vn2_iv), .vn2_ready_o (l1o_vn2_ready), .vn2_msg_i (l1_vn2_im),
    .vn2_valid_o (l1o_vn2_valid), .vn2_ready_i (l1_vn2_rr), .vn2_msg_o (l1o_vn2_msg),
    .dbg_set_i (dbg_set_i), .dbg_state_o (l1o_dbg_state), .dbg_tag_o (l1o_dbg_tag),
    .dbg_mshr_valid_o (l1o_dbg_mshr_valid)
  );

  // every output of the L1, as one vector
  localparam int unsigned L1_OUT_W = 1 + 1 + CORE_TAG_W + WORD_W + 1 + COH_MSG_W +
                                     1 + 1 + 1 + COH_MSG_W + L1_WAYS * 4 +
                                     L1_WAYS * L1_TAG_W + MSHR_ENTRIES + 3;
  logic [L1_OUT_W-1:0] l1o_all, raw_all;
  assign l1o_all = {l1o_core_req_ready, l1o_core_resp_valid, l1o_core_resp_tag,
                    l1o_core_resp_rdata, l1o_vn0_valid, l1o_vn0_msg,
                    l1o_vn1_ready, l1o_vn2_ready, l1o_vn2_valid, l1o_vn2_msg,
                    l1o_dbg_state, l1o_dbg_tag, l1o_dbg_mshr_valid,
                    l1o_quiet, l1o_flush_done, l1o_idle};
  assign {raw_core_req_ready, raw_core_resp_valid, raw_core_resp_tag,
          raw_core_resp_rdata, raw_vn0_valid, raw_vn0_msg,
          raw_vn1_ready, raw_vn2_ready, raw_vn2_valid, raw_vn2_msg,
          raw_dbg_state, raw_dbg_tag, raw_dbg_mshr_valid,
          raw_quiet, raw_flush_done, raw_idle} = raw_all;

`ifdef SYNTHESIS
  assign raw_all = l1o_all;
`else
  logic l1_off;       // the L1 has no good supply; set where the switch is
  pwr_off_model #(
    .W (L1_OUT_W), .SEED (64'h9E37_79B9_7F4A_7C15 ^ 64'(TILE_ID + 1))
  ) u_l1_off (
    .clk (clk), .rst_n (rst_n),
    .off_i (l1_off),
    .d_i (l1o_all), .d_o (raw_all)
  );
`endif

  if (PWR_GATE_EN) begin : gen_pwr
    logic l1_clk_en;
    logic l1_iso;
    logic l1_quiet, l1_flush_done, l1_idle;

    logic sleep_req;

    sleep_policy #(.W (SLEEP_TO_W), .CLK_GATE_EN (CLK_GATE_EN)) u_policy (
      .clk (clk), .rst_n (rst_n),
      .timeout_i (sleep_timeout_i), .force_i (sleep_req_i),
      .core_req_valid_i (core_req_valid_i),
      .l1_quiet_i (l1_quiet), .l1_run_i (pwr_state_o == PWR_RUN),
      .sleep_req_o (sleep_req)
    );

    pwr_ctrl u_pwr (
      .clk (clk), .rst_n (rst_n),
      .sleep_req_i (sleep_req), .wake_i (core_req_valid_i),
      .l1_quiet_i (l1_quiet), .l1_flush_done_i (l1_flush_done),
      .l1_idle_i (l1_idle),
      .l1_quiesce_o (l1_quiesce), .l1_flush_o (l1_flush),
      .l1_clk_en_o (l1_clk_en), .l1_iso_o (l1_iso), .l1_rst_n_o (l1_rst_n),
      .l1_sw_en_o (l1_sw_en_o), .l1_sw_ack_i (l1_sw_ack_i),
      .state_o (pwr_state_o)
    );

    // The clock stops on the always-on side, so no clock pin inside the
    // domain toggles while it is off or while it powers up.
    clk_gate u_l1_clk_gate (
      .clk_i     (clk),
      .en_i      (l1_clk_en),
      .test_en_i (1'b0),
      .clk_o     (clk_g)
    );

    l1_iso u_l1_iso (
      .iso_i (l1_iso),
      .core_req_ready_i (raw_core_req_ready), .core_req_ready_o (core_req_ready_o),
      .core_resp_valid_i (raw_core_resp_valid), .core_resp_valid_o (core_resp_valid_o),
      .core_resp_tag_i (raw_core_resp_tag), .core_resp_tag_o (core_resp_tag_o),
      .core_resp_rdata_i (raw_core_resp_rdata), .core_resp_rdata_o (core_resp_rdata_o),
      .vn0_valid_i (raw_vn0_valid), .vn0_valid_o (l1_vn0_rv),
      .vn0_msg_i (raw_vn0_msg), .vn0_msg_o (l1_vn0_rm),
      .vn1_ready_i (raw_vn1_ready), .vn1_ready_o (l1_vn1_ir),
      .vn2_ready_i (raw_vn2_ready), .vn2_ready_o (l1_vn2_ir),
      .vn2_valid_i (raw_vn2_valid), .vn2_valid_o (l1_vn2_rv),
      .vn2_msg_i (raw_vn2_msg), .vn2_msg_o (l1_vn2_rm),
      .dbg_state_i (raw_dbg_state), .dbg_state_o (dbg_state_o),
      .dbg_tag_i (raw_dbg_tag), .dbg_tag_o (dbg_tag_o),
      .dbg_mshr_valid_i (raw_dbg_mshr_valid), .dbg_mshr_valid_o (dbg_mshr_valid_o),
      .quiet_i (raw_quiet), .quiet_o (l1_quiet),
      .flush_done_i (raw_flush_done), .flush_done_o (l1_flush_done),
      .idle_i (raw_idle), .idle_o (l1_idle)
    );

`ifndef SYNTHESIS
    // The supply is good only with the switch closed and acknowledged.
    assign l1_off = !(l1_sw_en_o && l1_sw_ack_i);

    // The flush leaves nothing that could address this L1, so nothing may
    // arrive for it from CLK_OFF until it is back in RUN.
    a_no_message_to_off_l1 : assert property (@(posedge clk) disable iff (!rst_n)
      (l1_vn1_iv || l1_vn2_iv) |->
        ((pwr_state_o == PWR_RUN) || (pwr_state_o == PWR_QUIESCE) ||
         (pwr_state_o == PWR_FLUSH) || (pwr_state_o == PWR_DRAIN)))
      else $error("tile_top: tile %0d message for the L1 in power state %0d", TILE_ID, pwr_state_o);

    a_clamps_hold : assert property (@(posedge clk) disable iff (!rst_n)
      l1_iso |-> (!core_req_ready_o && !core_resp_valid_o && !l1_vn0_rv &&
                  !l1_vn1_ir && !l1_vn2_ir && !l1_vn2_rv &&
                  (core_resp_tag_o == '0) && (core_resp_rdata_o == '0) &&
                  (l1_vn0_rm == '0) && (l1_vn2_rm == '0) &&
                  (dbg_state_o == '0) && (dbg_tag_o == '0) &&
                  (dbg_mshr_valid_o == '0) &&
                  !l1_quiet && !l1_flush_done && !l1_idle))
      else $error("tile_top: tile %0d an L1 output is not clamped", TILE_ID);

    // The coherence claim, checked here on every shutdown: once the walk is
    // done and the last eviction has its Put-Ack, nobody has a reason to send
    // this L1 anything.
    a_flushed_l1_gets_no_message : assert property (@(posedge clk) disable iff (!rst_n)
      ((pwr_state_o == PWR_DRAIN) && raw_flush_done && (raw_dbg_mshr_valid == '0)) |->
        (!l1_vn1_iv && !l1_vn2_iv))
      else $error("tile_top: tile %0d message for an L1 that has given every line back", TILE_ID);

    // what leaves the L1 after its clock stops would be lost
    a_l1_empty_at_clock_off : assert property (@(posedge clk) disable iff (!rst_n)
      (pwr_state_o == PWR_CLK_OFF) |-> (!raw_vn0_valid && !raw_vn2_valid &&
                                        !raw_core_resp_valid &&
                                        (raw_dbg_mshr_valid == '0)))
      else $error("tile_top: tile %0d L1 clock stopped with something in flight", TILE_ID);
`endif
  end else begin : gen_no_pwr
    assign clk_g = clk;
    assign l1_rst_n    = rst_n;
    assign l1_quiesce  = 1'b0;
    assign l1_flush    = 1'b0;
    assign l1_sw_en_o  = 1'b1;
    assign pwr_state_o = PWR_RUN;

    assign core_req_ready_o  = raw_core_req_ready;
    assign core_resp_valid_o = raw_core_resp_valid;
    assign core_resp_tag_o   = raw_core_resp_tag;
    assign core_resp_rdata_o = raw_core_resp_rdata;
    assign l1_vn0_rv         = raw_vn0_valid;
    assign l1_vn0_rm         = raw_vn0_msg;
    assign l1_vn1_ir         = raw_vn1_ready;
    assign l1_vn2_ir         = raw_vn2_ready;
    assign l1_vn2_rv         = raw_vn2_valid;
    assign l1_vn2_rm         = raw_vn2_msg;
    assign dbg_state_o       = raw_dbg_state;
    assign dbg_tag_o         = raw_dbg_tag;
    assign dbg_mshr_valid_o  = raw_dbg_mshr_valid;

`ifndef SYNTHESIS
    assign l1_off = 1'b0;
`endif

    logic unused_pwr;
    assign unused_pwr = &{1'b0, sleep_req_i, sleep_timeout_i, l1_sw_ack_i,
                          raw_quiet, raw_flush_done, raw_idle};
  end

  logic                   mem_rv, mem_rr, mem_we, mem_pv;
  logic [LINE_ADDR_W-1:0] mem_addr;
  logic [LINE_W-1:0]      mem_wd, mem_rd;

  dir_ctrl #(.BANK_ID (TILE_ID), .ENABLE_E (ENABLE_E),
             .TBE_TIMEOUT_P (TBE_TO), .CLK_GATE_EN (CLK_GATE_EN)) u_dir (
    .clk (clk), .rst_n (rst_n),
    .vn0_valid_i (d_vn0_iv), .vn0_ready_o (d_vn0_ir), .vn0_msg_i (d_vn0_im),
    .vn2_valid_i (d_vn2_iv), .vn2_ready_o (d_vn2_ir), .vn2_msg_i (d_vn2_im),
    .vn1_valid_o (d_vn1_rv), .vn1_ready_i (d_vn1_rr), .vn1_msg_o (d_vn1_rm),
    .vn2_valid_o (d_vn2_rv), .vn2_ready_i (d_vn2_rr), .vn2_msg_o (d_vn2_rm),
    .mem_req_valid_o (mem_rv), .mem_req_ready_i (mem_rr),
    .mem_req_addr_o (mem_addr), .mem_req_we_o (mem_we), .mem_req_wdata_o (mem_wd),
    .mem_resp_valid_i (mem_pv), .mem_resp_rdata_i (mem_rd),
    .dbg_set_i (dbg_dir_set_i), .dbg_way_i (dbg_dir_way_i),
    .dbg_meta_o (dbg_dir_meta_o)
  );

  mem_model #(.MEM_LINES (MEM_LINES), .LATENCY (MEM_LAT)) u_mem (
    .clk (clk), .rst_n (rst_n),
    .req_valid_i (mem_rv), .req_ready_o (mem_rr), .req_addr_i (mem_addr),
    .req_we_i (mem_we), .req_wdata_i (mem_wd),
    .resp_valid_o (mem_pv), .resp_rdata_o (mem_rd)
  );

  msg_hold u_hold_vn0 (
    .clk (clk), .rst_n (rst_n), .hold_i (hold_vn0_i),
    .in_valid_i (l1_vn0_rv), .in_ready_o (l1_vn0_rr), .in_msg_i (l1_vn0_rm),
    .out_valid_o (l1_vn0_v), .out_ready_i (l1_vn0_r), .out_msg_o (l1_vn0_m)
  );
  msg_hold u_hold_vn1 (
    .clk (clk), .rst_n (rst_n), .hold_i (hold_vn1_i),
    .in_valid_i (d_vn1_rv), .in_ready_o (d_vn1_rr), .in_msg_i (d_vn1_rm),
    .out_valid_o (d_vn1_v), .out_ready_i (d_vn1_r), .out_msg_o (d_vn1_m)
  );
  msg_hold u_hold_vn2_l1 (
    .clk (clk), .rst_n (rst_n), .hold_i (hold_vn2_i),
    .in_valid_i (l1_vn2_rv), .in_ready_o (l1_vn2_rr), .in_msg_i (l1_vn2_rm),
    .out_valid_o (l1_vn2_v), .out_ready_i (l1_vn2_r), .out_msg_o (l1_vn2_m)
  );
  // The directory's VN2 responses have their own hold. R1 needs Data+AckCount
  // to arrive after the Inv-Acks it counts, so the directory has to be delayed
  // without delaying the sharers.
  msg_hold u_hold_vn2_dir (
    .clk (clk), .rst_n (rst_n), .hold_i (hold_vn2_dir_i),
    .in_valid_i (d_vn2_rv), .in_ready_o (d_vn2_rr), .in_msg_i (d_vn2_rm),
    .out_valid_o (d_vn2_v), .out_ready_i (d_vn2_r), .out_msg_o (d_vn2_m)
  );

  tile_nic #(.TILE_ID (TILE_ID), .CLK_GATE_EN (CLK_GATE_EN)) u_nic (
    .clk (clk), .rst_n (rst_n),
    .l1_vn0_valid_i (l1_vn0_v), .l1_vn0_ready_o (l1_vn0_r), .l1_vn0_msg_i (l1_vn0_m),
    .l1_vn2_valid_i (l1_vn2_v), .l1_vn2_ready_o (l1_vn2_r), .l1_vn2_msg_i (l1_vn2_m),
    .l1_vn1_valid_o (l1_vn1_iv), .l1_vn1_ready_i (l1_vn1_ir), .l1_vn1_msg_o (l1_vn1_im),
    .l1_vn2_valid_o (l1_vn2_iv), .l1_vn2_ready_i (l1_vn2_ir), .l1_vn2_msg_o (l1_vn2_im),
    .dir_vn1_valid_i (d_vn1_v), .dir_vn1_ready_o (d_vn1_r), .dir_vn1_msg_i (d_vn1_m),
    .dir_vn2_valid_i (d_vn2_v), .dir_vn2_ready_o (d_vn2_r), .dir_vn2_msg_i (d_vn2_m),
    .dir_vn0_valid_o (d_vn0_iv), .dir_vn0_ready_i (d_vn0_ir), .dir_vn0_msg_o (d_vn0_im),
    .dir_vn2_valid_o (d_vn2_iv), .dir_vn2_ready_i (d_vn2_ir), .dir_vn2_msg_o (d_vn2_im),
    .flit_valid_o (flit_valid_o), .flit_o (flit_o),
    .credit_valid_i (credit_valid_i), .credit_vc_i (credit_vc_i),
    .credit_tail_i (credit_tail_i),
    .flit_valid_i (flit_valid_i), .flit_i (flit_i),
    .credit_valid_o (credit_valid_o), .credit_vc_o (credit_vc_o),
    .credit_tail_o (credit_tail_o)
  );

endmodule : tile_top
