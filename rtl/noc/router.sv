// Five-port input-buffered VC router. Two stages, all outputs registered:
//   BW+RC  buffer write and route compute            (input_unit)
//   SA+ST  switch allocation and crossbar traversal  (switch_allocator,
//          crossbar + output regs)
// Flow control is credit-based; no ready/valid on the flit path.
//
// A packet keeps its VC index on every hop, so the output VC of a packet is
// fixed by its route and needs no allocation stage: the head claims it when
// it wins the switch.
//
// An output VC is busy from that grant until the downstream returns the
// credit for the tail flit, not until the tail is sent. That keeps a head from
// reaching a downstream VC that still holds the previous packet, at the cost
// of one credit round trip of occupancy per packet.
//
// The clock is gated for the whole router when it holds nothing: no buffered
// flit, nothing in an output register, no turn to clear in the allocator. A
// flit or a credit arriving turns the clock on in the cycle it arrives, so it
// is registered at the same edge as with a free-running clock.

module router
  import coh_pkg::*;
#(
  parameter int unsigned MY_X = 0,
  parameter int unsigned MY_Y = 0,
  parameter bit          CLK_GATE_EN = 1'b1
) (
  input  logic                                        clk,
  input  logic                                        rst_n,

  // inbound links
  input  logic  [NUM_PORTS-1:0]                       flit_valid_i,
  input  flit_t [NUM_PORTS-1:0]                       flit_i,
  output logic  [NUM_PORTS-1:0]                       credit_valid_o,
  output logic  [NUM_PORTS-1:0][VC_SEL_W-1:0]         credit_vc_o,
  output logic  [NUM_PORTS-1:0]                       credit_tail_o,

  // outbound links
  output logic  [NUM_PORTS-1:0]                       flit_valid_o,
  output flit_t [NUM_PORTS-1:0]                       flit_o,
  input  logic  [NUM_PORTS-1:0]                       credit_valid_i,
  input  logic  [NUM_PORTS-1:0][VC_SEL_W-1:0]         credit_vc_i,
  input  logic  [NUM_PORTS-1:0]                       credit_tail_i
);

  // ---- clock ----
  // clk_g drives every flop below. With CLK_GATE_EN = 0 it is clk.
  logic clk_g;
  logic clk_en;
  logic sa_busy;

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

  // ---- input units ----
  logic  [NUM_PORTS-1:0][VCS_PER_PORT-1:0]              sa_req;
  logic  [NUM_PORTS-1:0][VCS_PER_PORT-1:0]              sa_head;
  logic  [NUM_PORTS-1:0][VCS_PER_PORT-1:0][NUM_PORTS-1:0] vc_route;
  logic  [NUM_PORTS-1:0][VCS_PER_PORT-1:0]              sa_sel;
  logic  [NUM_PORTS-1:0][VCS_PER_PORT-1:0]              sa_grant;
  flit_t [NUM_PORTS-1:0]                                sa_flit;

  for (genvar p = 0; p < int'(NUM_PORTS); p++) begin : gen_input_unit
    input_unit #(
      .MY_X (MY_X),
      .MY_Y (MY_Y)
    ) u_input_unit (
      .clk            (clk_g),
      .rst_n          (rst_n),
      .flit_valid_i   (flit_valid_i[p]),
      .flit_i         (flit_i[p]),
      .credit_valid_o (credit_valid_o[p]),
      .credit_vc_o    (credit_vc_o[p]),
      .credit_tail_o  (credit_tail_o[p]),
      .sa_req_o       (sa_req[p]),
      .sa_head_o      (sa_head[p]),
      .vc_route_o     (vc_route[p]),
      .sa_sel_i       (sa_sel[p]),
      .sa_grant_i     (sa_grant[p]),
      .sa_flit_o      (sa_flit[p])
    );
  end

  // ---- output VC occupancy and downstream credit ----
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0] out_vc_busy_q;
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0] out_vc_claim;
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0] has_credit;
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0] credit_send;
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0] credit_ret;

  for (genvar o = 0; o < int'(NUM_PORTS); o++) begin : gen_out_port
    for (genvar v = 0; v < int'(VCS_PER_PORT); v++) begin : gen_out_vc
      assign credit_ret[o][v] = credit_valid_i[o] && (credit_vc_i[o] == VC_SEL_W'(v));

      credit_counter #(
        .DEPTH (VC_DEPTH)
      ) u_credit (
        .clk          (clk_g),
        .rst_n        (rst_n),
        .send_i       (credit_send[o][v]),
        .credit_ret_i (credit_ret[o][v]),
        .credits_o    (),
        .has_credit_o (has_credit[o][v])
      );
    end
  end

  always_ff @(posedge clk_g or negedge rst_n) begin
    if (!rst_n) begin
      out_vc_busy_q <= '0;
    end else begin
      for (int unsigned o = 0; o < NUM_PORTS; o++) begin
        for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
          if (out_vc_claim[o][v]) begin
            out_vc_busy_q[o][v] <= 1'b1;
          end else if (credit_ret[o][v] && credit_tail_i[o]) begin
            out_vc_busy_q[o][v] <= 1'b0;
          end
        end
      end
    end
  end

  // ---- switch allocation (SA) ----
  // A departing flit spends the credit of its output VC, and a head marks
  // that VC busy.
  logic [NUM_PORTS-1:0]                xbar_valid;
  logic [NUM_PORTS-1:0][NUM_PORTS-1:0] xbar_sel;

  switch_allocator u_sw_alloc (
    .clk           (clk_g),
    .rst_n         (rst_n),
    .req_i         (sa_req),
    .head_i        (sa_head),
    .route_i       (vc_route),
    .out_vc_busy_i (out_vc_busy_q),
    .has_credit_i  (has_credit),
    .sel_o         (sa_sel),
    .grant_o       (sa_grant),
    .send_o        (credit_send),
    .claim_o       (out_vc_claim),
    .xbar_valid_o  (xbar_valid),
    .xbar_sel_o    (xbar_sel),
    .busy_o        (sa_busy)
  );

  // ---- crossbar and registered outputs (ST) ----
  logic  [NUM_PORTS-1:0] xbar_out_valid;
  flit_t [NUM_PORTS-1:0] xbar_out_flit;

  crossbar u_crossbar (
    .sel_valid_i (xbar_valid),
    .sel_i       (xbar_sel),
    .in_flit_i   (sa_flit),
    .out_valid_o (xbar_out_valid),
    .out_flit_o  (xbar_out_flit)
  );

  always_ff @(posedge clk_g or negedge rst_n) begin
    if (!rst_n) begin
      flit_valid_o <= '0;
      flit_o       <= '0;
    end else begin
      flit_valid_o <= xbar_out_valid;
      flit_o       <= xbar_out_flit;
    end
  end

  // Something inside still has to change: a buffered flit to send, an output
  // register to clear, a turn to hand back. Everything else here only moves
  // when a flit or a credit comes in.
  //
  // The clock also runs while reset is asserted, so every flop sees a clock
  // edge in reset and does not depend on the asynchronous reset alone.
  logic busy;
  assign busy   = (|sa_req) || (|flit_valid_o) || (|credit_valid_o) || sa_busy;
  assign clk_en = !rst_n || (|flit_valid_i) || (|credit_valid_i) || busy;

`ifndef SYNTHESIS
  // input port whose packet holds each output VC, one-hot; only the checks
  // below read it
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0][NUM_PORTS-1:0] out_vc_owner_q;

  always_ff @(posedge clk_g or negedge rst_n) begin
    if (!rst_n) begin
      out_vc_owner_q <= '0;
    end else begin
      for (int unsigned o = 0; o < NUM_PORTS; o++) begin
        for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
          if (out_vc_claim[o][v]) begin
            out_vc_owner_q[o][v] <= xbar_sel[o];
          end
        end
      end
    end
  end

  for (genvar o = 0; o < int'(NUM_PORTS); o++) begin : gen_router_asserts
    a_one_credit_send_per_port : assert property (@(posedge clk) disable iff (!rst_n)
      $onehot0(credit_send[o]))
      else $error("router: output port %0d launched flits on two VCs in one cycle", o);

    a_release_only_busy : assert property (@(posedge clk) disable iff (!rst_n)
      (credit_valid_i[o] && credit_tail_i[o])
        |-> out_vc_busy_q[o][credit_vc_i[o]])
      else $error("router: output port %0d got a tail credit for VC %0d which was not busy", o, credit_vc_i[o]);

    // the flit carries the index of the VC whose credit it spent, so it lands
    // in the downstream buffer that was counted
    a_flit_on_charged_vc : assert property (@(posedge clk) disable iff (!rst_n)
      xbar_out_valid[o]
        |-> credit_send[o][vc_index(xbar_out_flit[o].vnet, xbar_out_flit[o].vc_id)])
      else $error("router: output port %0d launched a flit labelled VC %0d without spending that VC's credit", o, vc_index(xbar_out_flit[o].vnet, xbar_out_flit[o].vc_id));

    for (genvar v = 0; v < int'(VCS_PER_PORT); v++) begin : gen_out_vc_asserts
      a_head_only_to_free_vc : assert property (@(posedge clk) disable iff (!rst_n)
        out_vc_claim[o][v] |-> !out_vc_busy_q[o][v])
        else $error("router: a head won output port %0d VC %0d while it was still busy", o, v);

      a_body_only_on_held_vc : assert property (@(posedge clk) disable iff (!rst_n)
        (credit_send[o][v] && !out_vc_claim[o][v]) |-> out_vc_busy_q[o][v])
        else $error("router: output port %0d launched a body flit on VC %0d, which no packet holds", o, v);

      a_body_from_owner : assert property (@(posedge clk) disable iff (!rst_n)
        (credit_send[o][v] && !out_vc_claim[o][v]) |-> (xbar_sel[o] == out_vc_owner_q[o][v]))
        else $error("router: output port %0d VC %0d is held by input %b but input %b sent a body flit on it", o, v, out_vc_owner_q[o][v], xbar_sel[o]);
    end
  end
`endif

endmodule : router
