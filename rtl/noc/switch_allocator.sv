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
//
// This is the router's longest path. Routes and grants are one-hot from the
// route latch to the crossbar select, so every step is an AND-OR and nothing
// is encoded and decoded again on the way.

module switch_allocator
  import coh_pkg::*;
(
  input  logic                                                  clk,
  input  logic                                                  rst_n,

  // per input port, per input VC: a flit is waiting, it is a head, and the
  // output port it is routed to (one-hot)
  input  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]                req_i,
  input  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]                head_i,
  input  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0][NUM_PORTS-1:0] route_i,

  // output VC state, [output port][VC]
  input  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]                out_vc_busy_i,
  input  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]                has_credit_i,

  // sel_o is the stage-1 winner of each input port, grant_o the winner that
  // also took stage 2. The flit mux runs on sel_o so it does not wait for
  // stage 2; grant_o pops the buffer.
  output logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]                sel_o,
  output logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]                grant_o,

  // per output VC: a flit leaves on it this cycle, and that flit is a head
  output logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]                send_o,
  output logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]                claim_o,

  // crossbar control, [output port][input port], one-hot or zero
  output logic [NUM_PORTS-1:0]                                  xbar_valid_o,
  output logic [NUM_PORTS-1:0][NUM_PORTS-1:0]                   xbar_sel_o
);

  // ---- eligibility, for every input VC, before stage 1 ----
  // The stage-1 pointer only advances on a taken grant. A VC that cannot send
  // (no credit, or a head whose output VC another packet holds) would win
  // stage 1, lose every cycle and hold the pointer, starving the other VCs on
  // that input port, including other vnets. Masking the request keeps a
  // blocked VC out of the arbitration.
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0] can_send;
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0] eligible;

  always_comb begin
    for (int unsigned p = 0; p < NUM_PORTS; p++) begin
      for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
        // Output VC index = input VC index, not the lowest free VC in the
        // vnet. Each VC id is then an independent XY-routed subnetwork, FIFO
        // between any pair of tiles. The coherence protocol needs that order:
        // a Put-Ack that passes a forward retires the cache's transaction
        // before the forward lands.
        can_send[p][v] = 1'b0;
        for (int unsigned o = 0; o < NUM_PORTS; o++) begin
          can_send[p][v] |= route_i[p][v][o] && has_credit_i[o][v]
                            && !(head_i[p][v] && out_vc_busy_i[o][v]);
        end
        eligible[p][v] = req_i[p][v] && can_send[p][v];
      end
    end
  end

  // ---- stage 1: one eligible VC per input port ----
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0] s1_gnt;
  logic [NUM_PORTS-1:0]                   s1_take;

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
      .gnt_valid_o (),
      .gnt_idx_o   ()
    );
  end

  // ---- stage 2: one input port per output port ----
  logic [NUM_PORTS-1:0][NUM_PORTS-1:0] s2_req;
  logic [NUM_PORTS-1:0][NUM_PORTS-1:0] s2_gnt;

  always_comb begin
    for (int unsigned o = 0; o < NUM_PORTS; o++) begin
      for (int unsigned p = 0; p < NUM_PORTS; p++) begin
        s2_req[o][p] = 1'b0;
        for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
          s2_req[o][p] |= s1_gnt[p][v] && route_i[p][v][o];
        end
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
      .gnt_valid_o (xbar_valid_o[o]),
      .gnt_idx_o   ()
    );
  end

  assign sel_o      = s1_gnt;
  assign xbar_sel_o = s2_gnt;

  // ---- collect grants ----
  always_comb begin
    for (int unsigned p = 0; p < NUM_PORTS; p++) begin
      s1_take[p] = 1'b0;
      for (int unsigned o = 0; o < NUM_PORTS; o++) begin
        s1_take[p] |= s2_gnt[o][p];
      end
      grant_o[p] = s1_gnt[p] & {VCS_PER_PORT{s1_take[p]}};
    end
  end

  // ---- departures per output VC ----
  // A flit from input VC v leaves on output VC v of the port its input won.
  // Taken from the two stage grants, not from grant_o, which is a level later.
  always_comb begin
    for (int unsigned o = 0; o < NUM_PORTS; o++) begin
      for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
        send_o[o][v]  = 1'b0;
        claim_o[o][v] = 1'b0;
        for (int unsigned p = 0; p < NUM_PORTS; p++) begin
          send_o[o][v]  |= s2_gnt[o][p] && s1_gnt[p][v];
          claim_o[o][v] |= s2_gnt[o][p] && s1_gnt[p][v] && head_i[p][v];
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

    // the AND-OR selects above are only muxes while the route is one-hot
    for (genvar v = 0; v < int'(VCS_PER_PORT); v++) begin : gen_route_asserts
      a_route_onehot : assert property (@(posedge clk) disable iff (!rst_n)
        req_i[p][v] |-> $onehot(route_i[p][v]))
        else $error("switch_allocator: input port %0d VC %0d has a flit and route %b, not one-hot", p, v, route_i[p][v]);
    end
  end

  for (genvar o = 0; o < int'(NUM_PORTS); o++) begin : gen_sa_out_asserts
    // the crossbar does no arbitration and relies on this
    a_one_input_per_output : assert property (@(posedge clk) disable iff (!rst_n)
      $onehot0(s2_gnt[o]))
      else $error("switch_allocator: output port %0d granted to more than one input", o);
  end
`endif

endmodule : switch_allocator
