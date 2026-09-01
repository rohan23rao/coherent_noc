// Separable input-first VC allocator, two round-robin stages.
//   stage 1: one winning input VC per input port
//   stage 2: one winner per output VC, across input ports
// Combinational; shares the VA/SA pipeline stage.
//
// A packet is only offered the output VC with its own index, so it never
// leaves its vnet. A response in a request-class buffer could be blocked by a
// request, which would break the vnet dependency order.

module vc_allocator
  import coh_pkg::*;
(
  input  logic                                                  clk,
  input  logic                                                  rst_n,

  // per input port, per input VC
  input  logic  [NUM_PORTS-1:0][VCS_PER_PORT-1:0]               req_i,
  input  logic  [NUM_PORTS-1:0][VCS_PER_PORT-1:0][PORT_W-1:0]   out_port_i,

  // output VC occupancy, [output port][output VC]
  input  logic  [NUM_PORTS-1:0][VCS_PER_PORT-1:0]               out_vc_busy_i,

  // grants back to the input units
  output logic  [NUM_PORTS-1:0][VCS_PER_PORT-1:0]               grant_o,
  output logic  [NUM_PORTS-1:0][VC_SEL_W-1:0]                   grant_vc_o,

  // output VCs allocated this cycle, for the router to mark busy
  output logic  [NUM_PORTS-1:0][VCS_PER_PORT-1:0]               alloc_o
);

  // ---- eligibility, for every input VC, before stage 1 ----
  // The stage-1 pointer only advances on a taken grant. A VC whose output VC
  // is busy would win stage 1, lose stage 2 every cycle and hold the pointer,
  // starving the other VCs on that input port, including other vnets. Masking
  // the request keeps a blocked VC out of the arbitration.
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0][VC_SEL_W-1:0] vc_cand;
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]               vc_cand_valid;
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]               eligible;

  always_comb begin
    for (int unsigned p = 0; p < NUM_PORTS; p++) begin
      for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
        // Output VC index = input VC index, not the lowest free VC in the
        // vnet. A packet keeps its VC from injection to ejection, so each VC
        // id is an independent XY-routed subnetwork, FIFO between any pair of
        // tiles. The coherence protocol needs that order: a Put-Ack that
        // passes a forward retires the cache's transaction before the forward
        // lands.
        vc_cand[p][v]       = VC_SEL_W'(v);
        vc_cand_valid[p][v] = !out_vc_busy_i[out_port_i[p][v]][VC_SEL_W'(v)];
        eligible[p][v] = req_i[p][v] && vc_cand_valid[p][v];
      end
    end
  end

  // ---- stage 1: one eligible VC per input port ----
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0] s1_gnt;
  logic [NUM_PORTS-1:0]                   s1_valid;
  logic [NUM_PORTS-1:0][VC_SEL_W-1:0]     s1_vc;

  // advance only when stage 2 takes the winner, so a VC that loses stage 2 is
  // not rotated past
  logic [NUM_PORTS-1:0]                   s1_take;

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
  end

  // ---- candidate of the stage-1 winner ----
  logic [NUM_PORTS-1:0][PORT_W-1:0]   cand_port;
  logic [NUM_PORTS-1:0][VC_SEL_W-1:0] cand_vc;
  logic [NUM_PORTS-1:0]               cand_valid;

  always_comb begin
    for (int unsigned p = 0; p < NUM_PORTS; p++) begin
      cand_port[p]  = out_port_i[p][s1_vc[p]];
      cand_vc[p]    = vc_cand[p][s1_vc[p]];
      cand_valid[p] = s1_valid[p] && vc_cand_valid[p][s1_vc[p]];
    end
  end

  // ---- stage 2: one winner per output VC, across input ports ----
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0][NUM_PORTS-1:0] s2_req;
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0][NUM_PORTS-1:0] s2_gnt;

  always_comb begin
    for (int unsigned o = 0; o < NUM_PORTS; o++) begin
      for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
        for (int unsigned p = 0; p < NUM_PORTS; p++) begin
          s2_req[o][v][p] = cand_valid[p]
                            && (cand_port[p] == PORT_W'(o))
                            && (cand_vc[p]   == VC_SEL_W'(v));
        end
      end
    end
  end

  for (genvar o = 0; o < int'(NUM_PORTS); o++) begin : gen_s2_port
    for (genvar v = 0; v < int'(VCS_PER_PORT); v++) begin : gen_s2_vc
      rr_arbiter #(
        .N (NUM_PORTS)
      ) u_s2 (
        .clk         (clk),
        .rst_n       (rst_n),
        .req_i       (s2_req[o][v]),
        .take_i      (1'b1),
        .gnt_o       (s2_gnt[o][v]),
        .gnt_valid_o (),
        .gnt_idx_o   ()
      );
    end
  end

  // ---- collect grants ----
  always_comb begin
    grant_o    = '0;
    grant_vc_o = '0;
    alloc_o    = '0;
    s1_take    = '0;

    for (int unsigned p = 0; p < NUM_PORTS; p++) begin
      for (int unsigned o = 0; o < NUM_PORTS; o++) begin
        for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
          if (s2_gnt[o][v][p]) begin
            grant_o[p]    = s1_gnt[p];
            grant_vc_o[p] = VC_SEL_W'(v);
            alloc_o[o][v] = 1'b1;
            s1_take[p]    = 1'b1;
          end
        end
      end
    end
  end

`ifndef SYNTHESIS
  for (genvar p = 0; p < int'(NUM_PORTS); p++) begin : gen_va_asserts
    a_grant_onehot : assert property (@(posedge clk) disable iff (!rst_n)
      $onehot0(grant_o[p]))
      else $error("vc_allocator: input port %0d granted more than one VC", p);

    a_grant_implies_req : assert property (@(posedge clk) disable iff (!rst_n)
      (|grant_o[p]) |-> ((grant_o[p] & req_i[p]) == grant_o[p]))
      else $error("vc_allocator: input port %0d granted a VC that was not requesting", p);

    a_same_vnet : assert property (@(posedge clk) disable iff (!rst_n)
      (|grant_o[p]) |-> (vc_to_vnet(grant_vc_o[p]) == vc_to_vnet(s1_vc[p])))
      else $error("vc_allocator: input port %0d would move a packet out of its vnet", p);

    // a packet keeps its VC index, not just its vnet; this is what gives
    // per-VC FIFO order
    a_same_vc : assert property (@(posedge clk) disable iff (!rst_n)
      (|grant_o[p]) |-> (grant_vc_o[p] == s1_vc[p]))
      else $error("vc_allocator: input port %0d moved a packet from VC %0d to VC %0d, point-to-point order is lost", p, s1_vc[p], grant_vc_o[p]);
  end

  for (genvar o = 0; o < int'(NUM_PORTS); o++) begin : gen_va_out_asserts
    for (genvar v = 0; v < int'(VCS_PER_PORT); v++) begin : gen_va_out_vc
      a_no_busy_realloc : assert property (@(posedge clk) disable iff (!rst_n)
        alloc_o[o][v] |-> !out_vc_busy_i[o][v])
        else $error("vc_allocator: allocated output port %0d VC %0d while it was still busy", o, v);

      a_s2_onehot : assert property (@(posedge clk) disable iff (!rst_n)
        $onehot0(s2_gnt[o][v]))
        else $error("vc_allocator: output port %0d VC %0d granted to more than one input", o, v);
    end
  end
`endif

endmodule : vc_allocator
