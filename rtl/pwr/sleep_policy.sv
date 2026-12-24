// When to ask for the L1 to be powered off. Always on, one per tile.
//
// A fixed timeout: the request goes up when the core has been idle for
// timeout_i cycles in a row. Idle means the core offers nothing and the L1
// has nothing of the core's in flight. A timeout of 0 never asks.
//
// The core's next request clears the count, and the request to sleep with
// it one cycle later. The power controller does not wait for that: it wakes
// on the core's valid itself.
//
// The count is held while the L1 is anywhere but RUN. On the way down and
// while it is off the L1 says nothing about itself (its outputs are clamped),
// and a count that fell back to zero there would take the request away and
// wake the L1 for no reason. Only a core request clears it.
//
// force_i is a request from outside: a test, or software that knows more
// than a timeout does. It is passed through.

module sleep_policy #(
  parameter int unsigned W           = 20,
  parameter bit          CLK_GATE_EN = 1'b1
) (
  input  logic         clk,
  input  logic         rst_n,

  input  logic [W-1:0] timeout_i,         // idle cycles before asking; 0 = never
  input  logic         force_i,

  input  logic         core_req_valid_i,
  input  logic         l1_quiet_i,        // nothing of the core's is in flight
  input  logic         l1_run_i,          // the power controller is in RUN

  output logic         sleep_req_o
);

  logic [W-1:0] idle_q;
  logic         expired_q;
  logic         reached;
  logic         active, clear, count;

  assign reached = (timeout_i != '0) && (idle_q >= timeout_i);

  // not idle: the core offers a request, or the L1 has one in flight
  assign active = core_req_valid_i || (l1_run_i && !l1_quiet_i);
  assign clear  = active && (idle_q != '0);
  assign count  = !active && l1_run_i && !reached && (timeout_i != '0);

  // The counter has its own clock gate. A busy core clears the count in
  // every cycle, and a clear of a count that is already 0 changes nothing,
  // but it is a write: as a plain enable it kept the gate that synthesis
  // puts in front of these flops open for the whole of a busy run. Asking
  // for the clear only when the count is not 0 did not help, because the
  // value written is the same either way and synthesis drops the condition.
  // So the condition is on the clock, where it cannot be dropped.
  logic clk_g;

  if (CLK_GATE_EN) begin : gen_clk_gate
    clk_gate u_clk_gate (
      .clk_i     (clk),
      .en_i      (clear || count),
      .test_en_i (1'b0),
      .clk_o     (clk_g)
    );
  end else begin : gen_no_clk_gate
    assign clk_g = clk;
  end

  always_ff @(posedge clk_g or negedge rst_n) begin
    if (!rst_n) begin
      idle_q <= '0;
    end else if (clear) begin
      idle_q <= '0;
    end else if (count) begin
      idle_q <= idle_q + W'(1);
    end
  end

  // The request is a flop: the compare is 20 bits wide and the controller
  // should not have it in front of its state register.
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      expired_q <= 1'b0;
    end else begin
      expired_q <= reached && !core_req_valid_i;
    end
  end

  assign sleep_req_o = force_i || expired_q;

`ifndef SYNTHESIS
  // the request is a flop, so a timeout that was just set to 0 has one more
  // cycle of it at most
  a_never_means_never : assert property (@(posedge clk) disable iff (!rst_n)
    (timeout_i == '0) |=> !sleep_req_o || force_i)
    else $error("sleep_policy: asked to sleep with the timeout off");

  // a request that the core made is gone from the count one cycle later
  a_request_clears : assert property (@(posedge clk) disable iff (!rst_n)
    (core_req_valid_i && !force_i) |=> !sleep_req_o || force_i)
    else $error("sleep_policy: still asking to sleep after a core request");
`endif

endmodule
