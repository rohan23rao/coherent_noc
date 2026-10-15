// Separable input-first switch allocator, two round-robin stages.
//   stage 1: one VC per input port
//   stage 2: one input port per output port
// Combinational.
//
// There is no VC allocation. A packet keeps its VC index on every hop, so
// input VC v can only use VC v of its routed output port and never leaves its
// vnet. A head claims that output VC by winning the switch: at most one flit
// is granted per output port per cycle, so two heads cannot claim the same
// output VC.

module switch_allocator
  import coh_pkg::*;
(
  input  logic                                                clk,
  input  logic                                                rst_n,

  // per input port, per input VC: a flit is waiting, and it is a head
  input  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]              req_i,
  input  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]              head_i,
  input  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0][PORT_W-1:0]  out_port_i,

  // output VC state, [output port][VC]
  input  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]              out_vc_busy_i,
  input  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]              has_credit_i,

  output logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]              grant_o,

  // crossbar control, one entry per output port
  output logic [NUM_PORTS-1:0]                                xbar_valid_o,
  output logic [NUM_PORTS-1:0][PORT_W-1:0]                    xbar_sel_o
);

  // ---- eligibility, for every input VC, before stage 1 ----
  // The stage-1 pointer only advances on a taken grant. A VC that cannot send
  // (no credit, or a head whose output VC another packet holds) would win
  // stage 1, lose every cycle and hold the pointer, starving the other VCs on
  // that input port, including other vnets. Masking the request keeps a
  // blocked VC out of the arbitration.
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0] eligible;

  always_comb begin
    for (int unsigned p = 0; p < NUM_PORTS; p++) begin
      for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
        // Output VC index = input VC index, not the lowest free VC in the
        // vnet. Each VC id is then an independent XY-routed subnetwork, FIFO
        // between any pair of tiles. The coherence protocol needs that order:
        // a Put-Ack that passes a forward retires the cache's transaction
        // before the forward lands.
        eligible[p][v] = req_i[p][v]
                         && has_credit_i[out_port_i[p][v]][v]
                         && !(head_i[p][v] && out_vc_busy_i[out_port_i[p][v]][v]);
      end
    end
  end

  // ---- stage 1: one eligible VC per input port ----
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0] s1_gnt;
  logic [NUM_PORTS-1:0]                   s1_valid;
  logic [NUM_PORTS-1:0][VC_SEL_W-1:0]     s1_vc;
  logic [NUM_PORTS-1:0]                   s1_take;
  logic [NUM_PORTS-1:0][PORT_W-1:0]       s1_port;

  // advance only when stage 2 takes the winner, so a VC that loses stage 2 is
  // not rotated past
  for (genvar p = 0; p < int'(NUM_PORTS); p++) begin : gen_s1
    rr_arbiter #(
      .N (VCS_PER_PORT)
    ) u_s1 (
      .clk         (clk),
      .rst_n       (rst_n),
      .req_i       (eligible[p]),
      .take_i      (s1_take[p]),
      .gnt_o       (s1_gnt[p]),
      .gnt_valid_o (s1_valid[p]),
      .gnt_idx_o   (s1_vc[p])
    );
    assign s1_port[p] = out_port_i[p][s1_vc[p]];
  end

  // ---- stage 2: one input port per output port ----
  logic [NUM_PORTS-1:0][NUM_PORTS-1:0] s2_req;
  logic [NUM_PORTS-1:0][NUM_PORTS-1:0] s2_gnt;
  logic [NUM_PORTS-1:0]                s2_valid;
  logic [NUM_PORTS-1:0][PORT_W-1:0]    s2_idx;

  always_comb begin
    for (int unsigned o = 0; o < NUM_PORTS; o++) begin
      for (int unsigned p = 0; p < NUM_PORTS; p++) begin
        s2_req[o][p] = s1_valid[p] && (s1_port[p] == PORT_W'(o));
      end
    end
  end

  for (genvar o = 0; o < int'(NUM_PORTS); o++) begin : gen_s2
    rr_arbiter #(
      .N (NUM_PORTS)
    ) u_s2 (
      .clk         (clk),
      .rst_n       (rst_n),
      .req_i       (s2_req[o]),
      .take_i      (1'b1),
      .gnt_o       (s2_gnt[o]),
      .gnt_valid_o (s2_valid[o]),
      .gnt_idx_o   (s2_idx[o])
    );
  end

  // ---- collect grants, drive the crossbar ----
  always_comb begin
    grant_o      = '0;
    s1_take      = '0;
    xbar_valid_o = '0;
    xbar_sel_o   = '0;

    for (int unsigned o = 0; o < NUM_PORTS; o++) begin
      xbar_valid_o[o] = s2_valid[o];
      xbar_sel_o[o]   = s2_idx[o];
      for (int unsigned p = 0; p < NUM_PORTS; p++) begin
        if (s2_gnt[o][p]) begin
          grant_o[p] = s1_gnt[p];
          s1_take[p] = 1'b1;
        end
      end
    end
  end

`ifndef SYNTHESIS
  for (genvar p = 0; p < int'(NUM_PORTS); p++) begin : gen_sa_in_asserts
    a_grant_onehot : assert property (@(posedge clk) disable iff (!rst_n)
      $onehot0(grant_o[p]))
      else $error("switch_allocator: input port %0d granted more than one VC", p);

    a_grant_implies_req : assert property (@(posedge clk) disable iff (!rst_n)
      (|grant_o[p]) |-> ((grant_o[p] & req_i[p]) == grant_o[p]))
      else $error("switch_allocator: input port %0d granted a VC that was not requesting", p);

    a_grant_implies_eligible : assert property (@(posedge clk) disable iff (!rst_n)
      (|grant_o[p]) |-> ((grant_o[p] & eligible[p]) == grant_o[p]))
      else $error("switch_allocator: input port %0d granted a VC that could not send", p);
  end

  for (genvar o = 0; o < int'(NUM_PORTS); o++) begin : gen_sa_out_asserts
    // the crossbar does no arbitration and relies on this
    a_one_input_per_output : assert property (@(posedge clk) disable iff (!rst_n)
      $onehot0(s2_gnt[o]))
      else $error("switch_allocator: output port %0d granted to more than one input", o);
  end
`endif

endmodule : switch_allocator
