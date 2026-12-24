// Formal properties of the sleep policy, on its ports only.
//
// The timeout, the core's valid, quiet and run are free. The counter is W
// bits here and 20 in the design; nothing in the module depends on the
// width.
//
// Proven by induction with SymbiYosys (formal/sleep_policy.sby).

module sleep_policy_props #(
  parameter int unsigned W = 4
) (
  input logic         clk,
  input logic         rst_n,
  input logic [W-1:0] timeout_i,
  input logic         force_i,
  input logic         core_req_valid_i,
  input logic         l1_quiet_i,
  input logic         l1_run_i
);

  logic sleep_req;

  sleep_policy #(.W (W), .CLK_GATE_EN (1'b0)) u_dut (
    .clk (clk), .rst_n (rst_n),
    .timeout_i (timeout_i), .force_i (force_i),
    .core_req_valid_i (core_req_valid_i),
    .l1_quiet_i (l1_quiet_i), .l1_run_i (l1_run_i),
    .sleep_req_o (sleep_req)
  );

  // ---- reset: held in the first step, released for good ----
  logic past_valid = 1'b0;
  logic past_valid2 = 1'b0;
  always @(posedge clk) begin
    past_valid  <= 1'b1;
    past_valid2 <= past_valid;
  end
  always @(*) begin
    assume (rst_n == past_valid);
  end

  // cycles since the core last asked for something
  logic [W-1:0] since_q = '0;
  // cycles in a row in which the core was idle, the L1 was in RUN and
  // quiet, and the timeout did not change
  logic [W-1:0] calm_q = '0;
  logic [W-1:0] timeout_q;
  logic         calm;

  localparam logic [W-1:0] ZERO = '0;
  localparam logic [W-1:0] ONES = '1;

  assign calm = !core_req_valid_i && l1_run_i && l1_quiet_i
                && (timeout_i == timeout_q);

  always @(posedge clk) begin
    timeout_q <= timeout_i;
    if (!rst_n || core_req_valid_i) begin
      since_q <= '0;
    end else if (since_q != ONES) begin
      since_q <= since_q + 1'b1;
    end
    if (!rst_n || !calm) begin
      calm_q <= '0;
    end else if (calm_q != ONES) begin
      calm_q <= calm_q + 1'b1;
    end
  end

  always @(posedge clk) begin
    if (past_valid && rst_n && $past(rst_n)) begin
      // the forced request goes straight through
      if (force_i) begin
        p_force: assert (sleep_req);
      end

      if (!force_i) begin
        // 0 means never
        if ($past(timeout_i) == ZERO) begin
          p_never: assert (!sleep_req);
        end

        // the core's request takes the request to sleep away
        if ($past(core_req_valid_i)) begin
          p_request_clears: assert (!sleep_req);
        end

        // never earlier than the timeout
        if (sleep_req) begin
          p_not_early: assert ($past(since_q) >= $past(timeout_i));
        end

        // and no later: after timeout_i calm cycles it asks
        if ($past(timeout_i) != ZERO && $past(calm_q) >= $past(timeout_i)
            && $past(timeout_i) == $past(timeout_q)
            && !$past(core_req_valid_i)) begin
          p_asks: assert (sleep_req);
        end
      end

      // The request stays up while the L1 is on its way down, off, or on its
      // way back, whatever quiet says: the clamped quiet of an L1 that is
      // off is 0.
      if (past_valid2 && $past(rst_n, 2)
          && !force_i && !$past(force_i) && $past(sleep_req)
          && !$past(core_req_valid_i) && !$past(l1_run_i)
          && !$past(core_req_valid_i, 2) && !$past(l1_run_i, 2)
          && $past(timeout_i) == $past(timeout_i, 2)) begin
        p_holds_outside_run: assert (sleep_req);
      end

      c_asks:    cover (sleep_req && !force_i && !$past(sleep_req));
      c_cleared: cover (!sleep_req && $past(sleep_req) && !$past(force_i)
                        && $past(core_req_valid_i));
      c_held:    cover (sleep_req && !force_i && !l1_run_i && !l1_quiet_i
                        && !$past(l1_run_i) && !$past(l1_quiet_i)
                        && $past(sleep_req) && !$past(force_i));
      c_longest: cover (sleep_req && !force_i && !$past(sleep_req)
                        && $past(timeout_i) == ONES);
    end
  end

endmodule
