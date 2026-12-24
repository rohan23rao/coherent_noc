// Separable input-first switch allocator, two round-robin stages.
//   stage 1: one VC per input port
//   stage 2: one input port per output port
// Both stages are combinational; only the pointers and the per-VC turn are
// registered.
//
// There is no VC allocation stage. A packet keeps its VC index on every hop,
// so input VC v can only use VC v of its routed output port and never leaves
// its vnet. A head claims that output VC by winning the switch: at most one
// flit is granted per output port per cycle, so two heads cannot claim the
// same output VC.
//
// Heads waiting for the same output VC take turns. The switch stages alone do
// not give that: the stage-2 pointer of a port is moved by every flit that
// leaves on it, so with other traffic on the port the same input can win the
// VC every time it frees. The turn is worked out a cycle ahead and registered
// as a mask of the inputs that have to wait, so it costs one AND here.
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
  output logic [NUM_PORTS-1:0][NUM_PORTS-1:0]                   xbar_sel_o,

  // a turn register still has to clear; the router keeps the clock on
  output logic                                                  busy_o
);

  // ---- whose turn it is on each output VC ----
  // Worked out one cycle ahead and registered, so the allocation path below
  // still starts at flops. blocked_q[o][v][p] says a head at input p has to
  // let another input go first on output VC (o, v).
  //
  // A head that arrives when nobody was waiting is not blocked and can go in
  // its first cycle. If two arrive together the switch picks one and the
  // other is in the rotation from then on.
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0][NUM_PORTS-1:0] head_wait;
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0][NUM_PORTS-1:0] turn_mask_q;  // inputs after the last claimer
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0][NUM_PORTS-1:0] turn_after;
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0][NUM_PORTS-1:0] turn_pick;
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0][NUM_PORTS-1:0] blocked_d;
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0][NUM_PORTS-1:0] blocked_q;
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0]                claim;

  always_comb begin
    for (int unsigned o = 0; o < NUM_PORTS; o++) begin
      for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
        for (int unsigned p = 0; p < NUM_PORTS; p++) begin
          head_wait[o][v][p] = req_i[p][v] && head_i[p][v] && route_i[p][v][o];
        end

        // first waiting input after the last claimer, else the lowest
        turn_after[o][v] = head_wait[o][v] & turn_mask_q[o][v];
        turn_pick[o][v]  = '0;
        for (int unsigned p = NUM_PORTS; p > 0; p--) begin
          if ((|turn_after[o][v]) ? turn_after[o][v][p-1] : head_wait[o][v][p-1]) begin
            turn_pick[o][v]      = '0;
            turn_pick[o][v][p-1] = 1'b1;
          end
        end

        blocked_d[o][v] = (|head_wait[o][v]) ? ~turn_pick[o][v] : '0;
      end
    end
  end

  // inputs above the one that won output port o this cycle
  logic [NUM_PORTS-1:0][NUM_PORTS-1:0] after_winner;

  always_comb begin
    for (int unsigned o = 0; o < NUM_PORTS; o++) begin
      after_winner[o] = '0;
      for (int unsigned p = 1; p < NUM_PORTS; p++) begin
        after_winner[o][p] = after_winner[o][p-1] || xbar_sel_o[o][p-1];
      end
    end
  end

  // A claim blocks every input for the next cycle. The VC is busy then
  // anyway, and blocked_d of this cycle was worked out with the old pointer.
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      turn_mask_q <= '0;
      blocked_q   <= '0;
    end else begin
      for (int unsigned o = 0; o < NUM_PORTS; o++) begin
        for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
          if (claim[o][v]) begin
            blocked_q[o][v]   <= '1;
            turn_mask_q[o][v] <= after_winner[o];
          end else begin
            blocked_q[o][v] <= blocked_d[o][v];
          end
        end
      end
    end
  end

  assign busy_o = |blocked_q;

  // ---- eligibility, for every input VC, before stage 1 ----
  // The stage-1 pointer only advances on a taken grant. A VC that cannot send
  // (no credit, or a head whose output VC is held or is another input's turn)
  // would win stage 1, lose every cycle and hold the pointer, starving the
  // other VCs on that input port, including other vnets. Masking the request
  // keeps a blocked VC out of the arbitration.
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
                            && !(head_i[p][v] && (out_vc_busy_i[o][v] || blocked_q[o][v][p]));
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
        send_o[o][v] = 1'b0;
        claim[o][v]  = 1'b0;
        for (int unsigned p = 0; p < NUM_PORTS; p++) begin
          send_o[o][v] |= s2_gnt[o][p] && s1_gnt[p][v];
          claim[o][v]  |= s2_gnt[o][p] && s1_gnt[p][v] && head_i[p][v];
        end
      end
    end
  end

  assign claim_o = claim;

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

  // passed_q[o][v][p]: how many times another input has claimed output VC
  // (o, v) while a head at input p was waiting for it
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0][NUM_PORTS-1:0][3:0] passed_q;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      passed_q <= '0;
    end else begin
      for (int unsigned o = 0; o < NUM_PORTS; o++) begin
        for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
          for (int unsigned p = 0; p < NUM_PORTS; p++) begin
            if (!head_wait[o][v][p] || (claim[o][v] && xbar_sel_o[o][p])) begin
              passed_q[o][v][p] <= '0;
            end else if (claim[o][v] && (passed_q[o][v][p] != '1)) begin
              passed_q[o][v][p] <= passed_q[o][v][p] + 4'd1;
            end
          end
        end
      end
    end
  end

  for (genvar o = 0; o < int'(NUM_PORTS); o++) begin : gen_sa_out_asserts
    for (genvar v = 0; v < int'(VCS_PER_PORT); v++) begin : gen_turn_asserts
      // a waiting head is passed at most once by each other input port
      for (genvar p = 0; p < int'(NUM_PORTS); p++) begin : gen_fair_asserts
        a_vc_turn_fair : assert property (@(posedge clk) disable iff (!rst_n)
          passed_q[o][v][p] < 4'(NUM_PORTS))
          else $error("switch_allocator: head at input %0d passed %0d times for output port %0d VC %0d", p, passed_q[o][v][p], o, v);
      end
    end

    // the crossbar does no arbitration and relies on this
    a_one_input_per_output : assert property (@(posedge clk) disable iff (!rst_n)
      $onehot0(s2_gnt[o]))
      else $error("switch_allocator: output port %0d granted to more than one input", o);
  end
`endif

endmodule : switch_allocator
