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

module router
  import coh_pkg::*;
#(
  parameter int unsigned MY_X = 0,
  parameter int unsigned MY_Y = 0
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

  // ---- input units ----
  logic  [NUM_PORTS-1:0][VCS_PER_PORT-1:0]              sa_req;
  logic  [NUM_PORTS-1:0][VCS_PER_PORT-1:0]              sa_head;
  logic  [NUM_PORTS-1:0][VCS_PER_PORT-1:0][PORT_W-1:0]  vc_out_port;
  logic  [NUM_PORTS-1:0][VCS_PER_PORT-1:0]              sa_grant;
  flit_t [NUM_PORTS-1:0]                                sa_flit;

  for (genvar p = 0; p < int'(NUM_PORTS); p++) begin : gen_input_unit
    input_unit #(
      .MY_X (MY_X),
      .MY_Y (MY_Y)
    ) u_input_unit (
      .clk            (clk),
      .rst_n          (rst_n),
      .flit_valid_i   (flit_valid_i[p]),
      .flit_i         (flit_i[p]),
      .credit_valid_o (credit_valid_o[p]),
      .credit_vc_o    (credit_vc_o[p]),
      .credit_tail_o  (credit_tail_o[p]),
      .sa_req_o       (sa_req[p]),
      .sa_head_o      (sa_head[p]),
      .vc_out_port_o  (vc_out_port[p]),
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
        .clk          (clk),
        .rst_n        (rst_n),
        .send_i       (credit_send[o][v]),
        .credit_ret_i (credit_ret[o][v]),
        .credits_o    (),
        .has_credit_o (has_credit[o][v])
      );
    end
  end

  always_ff @(posedge clk or negedge rst_n) begin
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
  logic [NUM_PORTS-1:0]             xbar_valid;
  logic [NUM_PORTS-1:0][PORT_W-1:0] xbar_sel;

  switch_allocator u_sw_alloc (
    .clk           (clk),
    .rst_n         (rst_n),
    .req_i         (sa_req),
    .head_i        (sa_head),
    .out_port_i    (vc_out_port),
    .out_vc_busy_i (out_vc_busy_q),
    .has_credit_i  (has_credit),
    .grant_o       (sa_grant),
    .xbar_valid_o  (xbar_valid),
    .xbar_sel_o    (xbar_sel)
  );

  // ---- departures per output VC ----
  // A flit from input VC v leaves on output VC v: it spends that VC's credit,
  // and a head marks it busy.
  always_comb begin
    credit_send  = '0;
    out_vc_claim = '0;
    for (int unsigned o = 0; o < NUM_PORTS; o++) begin
      if (xbar_valid[o]) begin
        credit_send[o]  = sa_grant[xbar_sel[o]];
        out_vc_claim[o] = sa_grant[xbar_sel[o]] & sa_head[xbar_sel[o]];
      end
    end
  end

  // ---- crossbar and registered outputs (ST) ----
  logic  [NUM_PORTS-1:0] xbar_out_valid;
  flit_t [NUM_PORTS-1:0] xbar_out_flit;

  crossbar u_crossbar (
    .sel_valid_i (xbar_valid),
    .sel_port_i  (xbar_sel),
    .in_flit_i   (sa_flit),
    .out_valid_o (xbar_out_valid),
    .out_flit_o  (xbar_out_flit)
  );

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      flit_valid_o <= '0;
      flit_o       <= '0;
    end else begin
      flit_valid_o <= xbar_out_valid;
      flit_o       <= xbar_out_flit;
    end
  end

`ifndef SYNTHESIS
  // input port whose packet holds each output VC; only the checks below read it
  logic [NUM_PORTS-1:0][VCS_PER_PORT-1:0][PORT_W-1:0] out_vc_owner_q;

  always_ff @(posedge clk or negedge rst_n) begin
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
        else $error("router: output port %0d VC %0d is held by input %0d but input %0d sent a body flit on it", o, v, out_vc_owner_q[o][v], xbar_sel[o]);
    end
  end
`endif

endmodule : router
