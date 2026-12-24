// Top level: four tiles on a 2x2 mesh (L1, directory bank, memory and NIC in
// each), the reset synchronizer and a free-running cycle counter.
//
// Reset is synchronized once, here, and fanned out. No module below
// synchronizes its own, so every block leaves reset on the same cycle.

module system_top
  import coh_pkg::*;
#(
  parameter int unsigned MEM_LINES   = 1024,
  parameter int unsigned MEM_LAT     = 8,
  parameter bit          ENABLE_E    = 1'b1,
  parameter int unsigned TBE_TO      = TBE_TIMEOUT,
  parameter int unsigned MSHR_TO     = MSHR_TIMEOUT,
  parameter int unsigned CYCLE_CNT_W = 48,
  // 0 leaves every clock free-running; the result is the same cycle for cycle
  parameter bit          CLK_GATE_EN = 1'b1,
  // 0 builds no power controller, clock gate or isolation around the L1s
  parameter bit          PWR_GATE_EN = 1'b1
) (
  input  logic                                     clk,
  input  logic                                     arst_n,
  output logic                                     rst_n_o,
  output logic [CYCLE_CNT_W-1:0]                   cycle_count_o,

  input  logic [NUM_TILES-1:0]                     core_req_valid_i,
  output logic [NUM_TILES-1:0]                     core_req_ready_o,
  input  logic [NUM_TILES-1:0][1:0]                core_op_i,
  input  logic [NUM_TILES-1:0][ADDR_W-1:0]         core_addr_i,
  input  logic [NUM_TILES-1:0][WORD_W-1:0]         core_wdata_i,
  input  logic [NUM_TILES-1:0][BE_W-1:0]           core_be_i,
  input  logic [NUM_TILES-1:0][CORE_TAG_W-1:0]     core_tag_i,

  output logic [NUM_TILES-1:0]                     core_resp_valid_o,
  output logic [NUM_TILES-1:0][CORE_TAG_W-1:0]     core_resp_tag_o,
  output logic [NUM_TILES-1:0][WORD_W-1:0]         core_resp_rdata_o,

  // power: one request per tile that its L1 may be off, the idle time
  // after which a tile asks by itself (0 = never), each tile's power state,
  // and the delay of the switch model in cycles
  input  logic [NUM_TILES-1:0]                     sleep_req_i,
  input  logic [NUM_TILES-1:0][SLEEP_TO_W-1:0]     sleep_timeout_i,
  output logic [NUM_TILES-1:0][3:0]                pwr_state_o,
  input  logic [7:0]                               sw_delay_i,

  input  logic [NUM_TILES-1:0][7:0]                hold_vn0_i,
  input  logic [NUM_TILES-1:0][7:0]                hold_vn1_i,
  input  logic [NUM_TILES-1:0][7:0]                hold_vn2_i,
  input  logic [NUM_TILES-1:0][7:0]                hold_vn2_dir_i,

  input  logic [L1_IDX_W-1:0]                      dbg_set_i,
  output logic [NUM_TILES-1:0][L1_WAYS-1:0][3:0]   dbg_state_o,
  output logic [NUM_TILES-1:0][L1_WAYS-1:0][L1_TAG_W-1:0] dbg_tag_o,
  output logic [NUM_TILES-1:0][MSHR_ENTRIES-1:0]   dbg_mshr_valid_o,
  input  logic [L2_IDX_W-1:0]                      dbg_dir_set_i,
  input  logic [L2_WAY_W-1:0]                      dbg_dir_way_i,
  output dir_meta_t [NUM_TILES-1:0]                dbg_dir_meta_o
);

  logic rst_n;

  reset_sync #(.STAGES (2)) u_reset_sync (
    .clk (clk), .arst_n (arst_n), .rst_n (rst_n)
  );

  logic [CYCLE_CNT_W-1:0] cycle_count_q;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      cycle_count_q <= '0;
    end else begin
      cycle_count_q <= cycle_count_q + CYCLE_CNT_W'(1);
    end
  end

  assign rst_n_o       = rst_n;
  assign cycle_count_o = cycle_count_q;

  logic  [NUM_TILES-1:0]                 inj_valid, eje_valid;
  flit_t [NUM_TILES-1:0]                 inj_flit,  eje_flit;
  logic  [NUM_TILES-1:0]                 inj_cr_valid, eje_cr_valid;
  logic  [NUM_TILES-1:0][VC_SEL_W-1:0]   inj_cr_vc,    eje_cr_vc;
  logic  [NUM_TILES-1:0]                 inj_cr_tail,  eje_cr_tail;

  logic [NUM_TILES-1:0] l1_sw_en;
  logic [NUM_TILES-1:0] l1_sw_ack;

  for (genvar t = 0; t < int'(NUM_TILES); t++) begin : gen_tile
    pwr_state_e pwr_state;
    assign pwr_state_o[t] = 4'(pwr_state);

    // the switch of this tile's L1 domain, as far as its acknowledge goes
    pwr_switch_model u_sw (
      .clk (clk), .rst_n (rst_n),
      .en_i (l1_sw_en[t]), .delay_i (sw_delay_i), .ack_o (l1_sw_ack[t])
    );

    tile_top #(
      .TILE_ID   (t),
      .MEM_LINES (MEM_LINES),
      .MEM_LAT   (MEM_LAT),
      .ENABLE_E  (ENABLE_E),
      .TBE_TO    (TBE_TO),
      .MSHR_TO   (MSHR_TO),
      .CLK_GATE_EN (CLK_GATE_EN),
      .PWR_GATE_EN (PWR_GATE_EN)
    ) u_tile (
      .clk (clk), .rst_n (rst_n),
      .sleep_req_i (sleep_req_i[t]),
      .sleep_timeout_i (sleep_timeout_i[t]),
      .l1_sw_en_o  (l1_sw_en[t]),
      .l1_sw_ack_i (l1_sw_ack[t]),
      .pwr_state_o (pwr_state),
      .core_req_valid_i (core_req_valid_i[t]),
      .core_req_ready_o (core_req_ready_o[t]),
      .core_op_i        (core_op_e'(core_op_i[t])),
      .core_addr_i      (core_addr_i[t]),
      .core_wdata_i     (core_wdata_i[t]),
      .core_be_i        (core_be_i[t]),
      .core_tag_i       (core_tag_i[t]),
      .core_resp_valid_o(core_resp_valid_o[t]),
      .core_resp_tag_o  (core_resp_tag_o[t]),
      .core_resp_rdata_o(core_resp_rdata_o[t]),
      .flit_valid_o   (inj_valid[t]),
      .flit_o         (inj_flit[t]),
      .credit_valid_i (inj_cr_valid[t]),
      .credit_vc_i    (inj_cr_vc[t]),
      .credit_tail_i  (inj_cr_tail[t]),
      .flit_valid_i   (eje_valid[t]),
      .flit_i         (eje_flit[t]),
      .credit_valid_o (eje_cr_valid[t]),
      .credit_vc_o    (eje_cr_vc[t]),
      .credit_tail_o  (eje_cr_tail[t]),
      .hold_vn0_i (hold_vn0_i[t]),
      .hold_vn1_i (hold_vn1_i[t]),
      .hold_vn2_i (hold_vn2_i[t]),
      .hold_vn2_dir_i (hold_vn2_dir_i[t]),
      .dbg_set_i (dbg_set_i),
      .dbg_state_o (dbg_state_o[t]),
      .dbg_tag_o (dbg_tag_o[t]),
      .dbg_mshr_valid_o (dbg_mshr_valid_o[t]),
      .dbg_dir_set_i (dbg_dir_set_i),
      .dbg_dir_way_i (dbg_dir_way_i),
      .dbg_dir_meta_o (dbg_dir_meta_o[t])
    );
  end

  noc_top #(.CLK_GATE_EN (CLK_GATE_EN)) u_noc (
    .clk (clk), .rst_n (rst_n),
    .inject_valid_i         (inj_valid),
    .inject_flit_i          (inj_flit),
    .inject_credit_valid_o  (inj_cr_valid),
    .inject_credit_vc_o     (inj_cr_vc),
    .inject_credit_tail_o   (inj_cr_tail),
    .eject_valid_o          (eje_valid),
    .eject_flit_o           (eje_flit),
    .eject_credit_valid_i   (eje_cr_valid),
    .eject_credit_vc_i      (eje_cr_vc),
    .eject_credit_tail_i    (eje_cr_tail)
  );

  // ---- elaboration-time parameter checks ----
  // Each block instantiates a module that does not exist, so a violated
  // condition stops every tool with the module name in the error. A package
  // cannot hold procedural code, hence generate blocks here. The ack widths
  // are derived from NUM_TILES and also checked.
  if (NUM_TILES != MESH_X * MESH_Y) begin : gen_chk_mesh
    NUM_TILES_must_equal_MESH_X_times_MESH_Y u_check ();
  end
  if (ACK_FIELD_W < $clog2(NUM_TILES)) begin : gen_chk_ack_field
    ACK_FIELD_W_too_narrow_for_NUM_TILES_minus_1_invalidation_acks u_check ();
  end
  if (ACK_CNT_W < $clog2(NUM_TILES) + 1) begin : gen_chk_ack_cnt
    ACK_CNT_W_too_narrow_for_signed_plus_or_minus_NUM_TILES_minus_1 u_check ();
  end
  if (TILE_ID_W < $clog2(NUM_TILES)) begin : gen_chk_tile_id
    TILE_ID_W_too_narrow_to_name_every_tile u_check ();
  end
  if (VCS_PER_VNET < 2) begin : gen_chk_vcs
    VCS_PER_VNET_must_be_at_least_2_for_src_vc_id_to_separate_tiles u_check ();
  end
  if (VC_DEPTH < 1 + FLITS_PER_LINE) begin : gen_chk_vc_depth
    VC_DEPTH_must_hold_a_whole_data_packet_head_plus_FLITS_PER_LINE u_check ();
  end

endmodule : system_top
