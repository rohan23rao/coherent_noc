// Isolation for one tile's L1 domain. Always on.
//
// Every output of l1_cache passes through here and nowhere else. With iso_i
// high each bit is clamped to 0, whatever the L1 drives. upf/tile.upf names
// this instance as the isolation of PD_L1, so the power intent and the RTL
// describe the same cells and no tool inserts a second set.
//
// Why 0 on every output:
//   valids             no message and no response comes out of a dead cache
//   readys             nothing is accepted; a sender keeps what it has
//   payloads, debug    not read while the valid is low, but a floating input
//                      to an always-on gate still draws current, so they are
//                      clamped as well. Debug reads state 0, which is Invalid.
//   quiet, flushed,    the controller reads these only while the L1 is on
//   idle

module l1_iso
  import coh_pkg::*;
(
  input  logic                        iso_i,

  input  logic                        core_req_ready_i,
  output logic                        core_req_ready_o,
  input  logic                        core_resp_valid_i,
  output logic                        core_resp_valid_o,
  input  logic [CORE_TAG_W-1:0]       core_resp_tag_i,
  output logic [CORE_TAG_W-1:0]       core_resp_tag_o,
  input  logic [WORD_W-1:0]           core_resp_rdata_i,
  output logic [WORD_W-1:0]           core_resp_rdata_o,

  input  logic                        vn0_valid_i,
  output logic                        vn0_valid_o,
  input  coh_msg_t                    vn0_msg_i,
  output coh_msg_t                    vn0_msg_o,
  input  logic                        vn1_ready_i,
  output logic                        vn1_ready_o,
  input  logic                        vn2_ready_i,
  output logic                        vn2_ready_o,
  input  logic                        vn2_valid_i,
  output logic                        vn2_valid_o,
  input  coh_msg_t                    vn2_msg_i,
  output coh_msg_t                    vn2_msg_o,

  input  logic [L1_WAYS-1:0][3:0]     dbg_state_i,
  output logic [L1_WAYS-1:0][3:0]     dbg_state_o,
  input  logic [L1_WAYS-1:0][L1_TAG_W-1:0] dbg_tag_i,
  output logic [L1_WAYS-1:0][L1_TAG_W-1:0] dbg_tag_o,
  input  logic [MSHR_ENTRIES-1:0]     dbg_mshr_valid_i,
  output logic [MSHR_ENTRIES-1:0]     dbg_mshr_valid_o,

  input  logic                        quiet_i,
  output logic                        quiet_o,
  input  logic                        flush_done_i,
  output logic                        flush_done_o,
  input  logic                        idle_i,
  output logic                        idle_o
);

  logic pass;
`ifdef UPF_ISOLATION
  // The isolation cells come from upf/tile.upf. This module is then wires,
  // so that the design never has two sets of clamps.
  logic unused_iso;
  assign unused_iso = iso_i;
  assign pass = 1'b1;
`else
  assign pass = !iso_i;
`endif

  assign core_req_ready_o  = core_req_ready_i  && pass;
  assign core_resp_valid_o = core_resp_valid_i && pass;
  assign core_resp_tag_o   = core_resp_tag_i   & {CORE_TAG_W{pass}};
  assign core_resp_rdata_o = core_resp_rdata_i & {WORD_W{pass}};

  assign vn0_valid_o = vn0_valid_i && pass;
  assign vn0_msg_o   = coh_msg_t'(COH_MSG_W'(vn0_msg_i) & {COH_MSG_W{pass}});
  assign vn1_ready_o = vn1_ready_i && pass;
  assign vn2_ready_o = vn2_ready_i && pass;
  assign vn2_valid_o = vn2_valid_i && pass;
  assign vn2_msg_o   = coh_msg_t'(COH_MSG_W'(vn2_msg_i) & {COH_MSG_W{pass}});

  assign dbg_state_o      = dbg_state_i      & {(L1_WAYS * 4){pass}};
  assign dbg_tag_o        = dbg_tag_i        & {(L1_WAYS * L1_TAG_W){pass}};
  assign dbg_mshr_valid_o = dbg_mshr_valid_i & {MSHR_ENTRIES{pass}};

  assign quiet_o      = quiet_i      && pass;
  assign flush_done_o = flush_done_i && pass;
  assign idle_o       = idle_i       && pass;

endmodule : l1_iso
