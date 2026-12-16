// One router input port: VCS_PER_PORT virtual channels, each a VC_DEPTH-flit
// buffer, plus the per-VC state used by switch allocation.
//
// sa_req_o, sa_head_o, vc_route_o and sa_flit_o are combinational: the
// allocator is in the same stage and the router registers the result at the
// crossbar output. The credit return is registered.
//
// A flit leaves on the VC it arrived on, so its vnet and vc_id are never
// rewritten here.
//
// An input VC goes back to IDLE when its tail is read out, and credit_tail_o
// tells the upstream to free the output VC at that point. If the upstream
// freed it when the tail was sent, a new head could arrive while this VC still
// holds the previous packet and overwrite its latched route.

module input_unit
  import coh_pkg::*;
#(
  parameter int unsigned MY_X = 0,
  parameter int unsigned MY_Y = 0
) (
  input  logic                                    clk,
  input  logic                                    rst_n,

  // incoming link from the upstream router or local port
  input  logic                                    flit_valid_i,
  input  flit_t                                   flit_i,

  // credit return to upstream; at most one VC is read per cycle
  output logic                                    credit_valid_o,
  output logic [VC_SEL_W-1:0]                     credit_vc_o,
  output logic                                    credit_tail_o,

  // switch allocation; at most one VC per input port wins per cycle
  output logic [VCS_PER_PORT-1:0]                 sa_req_o,
  output logic [VCS_PER_PORT-1:0]                 sa_head_o,
  // routed output port of each VC, one-hot
  output logic [VCS_PER_PORT-1:0][NUM_PORTS-1:0]  vc_route_o,
  // sa_sel_i picks the flit offered to the crossbar, sa_grant_i sends it
  input  logic [VCS_PER_PORT-1:0]                 sa_sel_i,
  input  logic [VCS_PER_PORT-1:0]                 sa_grant_i,
  output flit_t                                   sa_flit_o
);

  // ---- per-VC buffers ----
  logic [VCS_PER_PORT-1:0]              buf_wr_valid;
  logic [VCS_PER_PORT-1:0]              buf_wr_ready;
  logic [VCS_PER_PORT-1:0]              buf_rd_valid;
  logic [VCS_PER_PORT-1:0]              buf_rd_ready;
  flit_t                                buf_rd_flit [VCS_PER_PORT];

  logic [VC_SEL_W-1:0]                  in_vc_idx;
  assign in_vc_idx = vc_index(flit_i.vnet, flit_i.vc_id);

  for (genvar v = 0; v < int'(VCS_PER_PORT); v++) begin : gen_vc_buf
    logic [FLIT_W-1:0] rd_data;

    assign buf_wr_valid[v] = flit_valid_i && (in_vc_idx == VC_SEL_W'(v));
    assign buf_rd_flit[v]  = flit_t'(rd_data);

    fifo #(
      .WIDTH (FLIT_W),
      .DEPTH (VC_DEPTH)
    ) u_vc_buf (
      .clk        (clk),
      .rst_n      (rst_n),
      .wr_valid_i (buf_wr_valid[v]),
      .wr_ready_o (buf_wr_ready[v]),
      .wr_data_i  (FLIT_W'(flit_i)),
      .rd_valid_o (buf_rd_valid[v]),
      .rd_ready_i (buf_rd_ready[v]),
      .rd_data_o  (rd_data),
      .count_o    (),
      .empty_o    (),
      .full_o     ()
    );
  end

  // ---- route compute, head flit only, at buffer write ----
  port_e rc_port;

  route_compute #(
    .MY_X (MY_X),
    .MY_Y (MY_Y)
  ) u_route_compute (
    .dst_x_i    (flit_i.dst_x),
    .dst_y_i    (flit_i.dst_y),
    .out_port_o (rc_port)
  );

  // latched one-hot, so the allocator selects by route without a decoder
  logic [NUM_PORTS-1:0] rc_route;

  always_comb begin
    for (int unsigned o = 0; o < NUM_PORTS; o++) begin
      rc_route[o] = (PORT_W'(rc_port) == PORT_W'(o));
    end
  end

  // ---- per-VC state ----
  vc_state_e                  vc_state_q   [VCS_PER_PORT];
  logic [NUM_PORTS-1:0]       vc_route_q   [VCS_PER_PORT];

  logic [VCS_PER_PORT-1:0]    head_write;
  logic [VCS_PER_PORT-1:0]    pop;

  always_comb begin
    for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
      head_write[v] = buf_wr_valid[v] && flit_i.head;
      pop[v]        = sa_grant_i[v];
      // Any buffered flit requests the switch: the head sets the route in the
      // cycle it is written, so a non-empty buffer is always routed. Output
      // VC occupancy and credit are applied by the allocator.
      sa_req_o[v]   = buf_rd_valid[v];
      // head not sent yet; taken from the state so the allocator does not
      // wait for the buffer read mux
      sa_head_o[v]  = (vc_state_q[v] == VC_ROUTED);
      vc_route_o[v]    = vc_route_q[v];
      buf_rd_ready[v]  = pop[v];
    end
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
        vc_state_q[v] <= VC_IDLE;
        vc_route_q[v] <= '0;
      end
    end else begin
      for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
        // head written: latch the route
        if (head_write[v]) begin
          vc_state_q[v] <= VC_ROUTED;
          vc_route_q[v] <= rc_route;
        end

        // switch grant: a flit departs. A single-flit packet goes from
        // ROUTED straight back to IDLE.
        if (pop[v]) begin
          if (buf_rd_flit[v].tail) begin
            vc_state_q[v] <= VC_IDLE;
          end else begin
            vc_state_q[v] <= VC_ACTIVE;
          end
        end
      end
    end
  end

  // ---- selected flit (combinational, feeds the crossbar) ----
  // Selected by the stage-1 winner, which is known before the final grant.
  // The crossbar only passes it on if this port also wins stage 2.
  // sa_sel_i is one-hot or zero, so this is an AND-OR, not a priority chain.
  logic [FLIT_W-1:0] sa_flit_bits;

  always_comb begin
    sa_flit_bits = '0;
    for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
      sa_flit_bits |= FLIT_W'(buf_rd_flit[v]) & {FLIT_W{sa_sel_i[v]}};
    end
  end

  assign sa_flit_o = flit_t'(sa_flit_bits);

  // ---- credit return (registered) ----
  // Crosses the link to the upstream router, so it is registered to keep the
  // upstream credit counter off this router's allocation path. Adds one cycle
  // to the credit round trip.
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      credit_valid_o <= 1'b0;
      credit_vc_o    <= '0;
      credit_tail_o  <= 1'b0;
    end else begin
      credit_valid_o <= 1'b0;
      credit_vc_o    <= '0;
      credit_tail_o  <= 1'b0;
      for (int unsigned v = 0; v < VCS_PER_PORT; v++) begin
        if (sa_grant_i[v]) begin
          credit_valid_o <= 1'b1;
          credit_vc_o    <= VC_SEL_W'(v);
          credit_tail_o  <= buf_rd_flit[v].tail;
        end
      end
    end
  end

`ifndef SYNTHESIS
  // the flit that is popped has to be the one on sa_flit_o
  a_grant_is_selected : assert property (@(posedge clk) disable iff (!rst_n)
    (sa_grant_i & ~sa_sel_i) == '0)
    else $error("input_unit: grant %b is not the selected VC %b", sa_grant_i, sa_sel_i);

  // a head may only arrive at an idle VC
  for (genvar v = 0; v < int'(VCS_PER_PORT); v++) begin : gen_vc_asserts
    a_head_only_when_idle : assert property (@(posedge clk) disable iff (!rst_n)
      head_write[v] |-> (vc_state_q[v] == VC_IDLE))
      else $error("input_unit: head flit arrived at VC %0d in state %0d, upstream reused the output VC before it drained", v, vc_state_q[v]);

    a_no_overflow : assert property (@(posedge clk) disable iff (!rst_n)
      buf_wr_valid[v] |-> buf_wr_ready[v])
      else $error("input_unit: VC %0d buffer overflow, flit sent without credit", v);

    a_no_vnet_change : assert property (@(posedge clk) disable iff (!rst_n)
      sa_grant_i[v] |-> (sa_flit_o.vnet == vc_to_vnet(VC_SEL_W'(v))))
      else $error("input_unit: VC %0d would move a packet from vnet %0d to vnet %0d", v, vc_to_vnet(VC_SEL_W'(v)), sa_flit_o.vnet);

    // a packet keeps its VC index, not just its vnet; this is what gives
    // per-VC FIFO order
    a_no_vc_change : assert property (@(posedge clk) disable iff (!rst_n)
      sa_grant_i[v] |-> (vc_index(sa_flit_o.vnet, sa_flit_o.vc_id) == VC_SEL_W'(v)))
      else $error("input_unit: VC %0d sent a flit labelled VC %0d, point-to-point order is lost", v, vc_index(sa_flit_o.vnet, sa_flit_o.vc_id));

    a_sa_only_when_routed : assert property (@(posedge clk) disable iff (!rst_n)
      sa_grant_i[v] |-> ((vc_state_q[v] == VC_ROUTED) || (vc_state_q[v] == VC_ACTIVE)))
      else $error("input_unit: VC %0d sent a flit with no route latched", v);

    a_body_only_after_head : assert property (@(posedge clk) disable iff (!rst_n)
      (sa_grant_i[v] && !buf_rd_flit[v].head) |-> (vc_state_q[v] == VC_ACTIVE))
      else $error("input_unit: VC %0d sent a body flit before its head", v);

    // sa_head_o is what claims the output VC, so it has to agree with the flit
    a_head_only_when_routed : assert property (@(posedge clk) disable iff (!rst_n)
      (sa_grant_i[v] && buf_rd_flit[v].head) |-> (vc_state_q[v] == VC_ROUTED))
      else $error("input_unit: VC %0d sent a head flit in state %0d", v, vc_state_q[v]);
  end
`endif

endmodule : input_unit
