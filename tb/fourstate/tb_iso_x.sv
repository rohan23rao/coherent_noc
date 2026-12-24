// Four-state check of the L1 isolation.
//
// Verilator has two states, so the tests under tb/tests put random values on
// the outputs of an L1 without supply. Here the same outputs are X (the
// design is compiled with PWR_OFF_X) and a simulator with four states shows
// where the X goes. It must stop at the clamps.
//
// The run: tile 0 writes a line, then its L1 is switched off. While it is
// off the other tiles read and write lines whose home is tile 0, among them
// the line tile 0 wrote. Then tile 0 wakes and reads the line back.
//
// Tile 0 is told to sleep. Tile 2 is given an idle timeout and goes down by
// its own sleep policy, which reads the L1's status through the clamps.
//
// Every cycle, for every tile:
//   - no output of the clamp module is X, and all are 0 while isolated
//   - no valid, ready or state output of the tile is X
//   - no payload is X while its valid is high
// and the run counts the cycles in which the raw outputs really were X, so
// that a pass cannot come from an X that was never there.
//
// Compiled with UPF_ISOLATION as well, the clamps are plain wires and this
// test has to fail. scripts/check_x.py runs both.

`timescale 1ns / 1ps

module tb_iso_x;

  localparam int unsigned N = 4;
  localparam logic [3:0] PWR_RUN = 4'd0;
  localparam logic [3:0] PWR_OFF = 4'd8;

  logic clk = 1'b0;
  always #5 clk = ~clk;

  logic              arst_n = 1'b0;
  logic              rst_n;
  logic [N-1:0]      req_valid = '0;
  logic [N-1:0]      req_ready;
  logic [N-1:0][1:0] op = '0;
  logic [N-1:0][31:0] addr = '0;
  logic [N-1:0][31:0] wdata = '0;
  logic [N-1:0][3:0] be = '0;
  logic [N-1:0][3:0] tag = '0;
  logic [N-1:0]      resp_valid;
  logic [N-1:0][3:0] resp_tag;
  logic [N-1:0][31:0] resp_rdata;
  logic [N-1:0]      sleep_req = '0;
  logic [N-1:0][19:0] sleep_timeout = '0;
  logic [N-1:0][3:0] pwr_state;

  system_top #(.MEM_LINES (1024)) dut (
    .clk (clk), .arst_n (arst_n), .rst_n_o (rst_n), .cycle_count_o (),
    .core_req_valid_i (req_valid), .core_req_ready_o (req_ready),
    .core_op_i (op), .core_addr_i (addr), .core_wdata_i (wdata),
    .core_be_i (be), .core_tag_i (tag),
    .core_resp_valid_o (resp_valid), .core_resp_tag_o (resp_tag),
    .core_resp_rdata_o (resp_rdata),
    .sleep_req_i (sleep_req), .sleep_timeout_i (sleep_timeout),
    .pwr_state_o (pwr_state), .sw_delay_i (8'd3),
    .hold_vn0_i ('0), .hold_vn1_i ('0), .hold_vn2_i ('0), .hold_vn2_dir_i ('0),
    .dbg_set_i ('0), .dbg_state_o (), .dbg_tag_o (), .dbg_mshr_valid_o (),
    .dbg_dir_set_i ('0), .dbg_dir_way_i ('0), .dbg_dir_meta_o ()
  );

  int unsigned errors = 0;
  int unsigned cycles = 0;
  int unsigned x_cycles [N];      // cycles with X on the raw outputs
  int unsigned iso_cycles [N];    // cycles with the clamps closed

  task automatic fail(input string what);
    errors++;
    if (errors <= 20) begin
      $display("X-CHECK FAIL cycle %0d: %s", cycles, what);
    end
  endtask

  always @(negedge clk) begin
    if (rst_n) begin
      cycles++;
    end
  end

  for (genvar t = 0; t < N; t++) begin : gen_chk
    // what the always-on side of tile t sees of its L1
    wire iso = dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.iso_i;
    wire [5:0] ctl = {dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.core_req_ready_o,
                      dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.core_resp_valid_o,
                      dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.vn0_valid_o,
                      dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.vn1_ready_o,
                      dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.vn2_ready_o,
                      dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.vn2_valid_o};
    wire [2:0] sts = {dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.quiet_o,
                      dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.flush_done_o,
                      dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.idle_o};
    wire x_data = ^{dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.core_resp_tag_o,
                    dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.core_resp_rdata_o,
                    dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.vn0_msg_o,
                    dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.vn2_msg_o,
                    dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.dbg_state_o,
                    dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.dbg_tag_o,
                    dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.dbg_mshr_valid_o};
    wire z_data = |{dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.core_resp_tag_o,
                    dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.core_resp_rdata_o,
                    dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.vn0_msg_o,
                    dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.vn2_msg_o,
                    dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.dbg_state_o,
                    dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.dbg_tag_o,
                    dut.gen_tile[t].u_tile.gen_pwr.u_l1_iso.dbg_mshr_valid_o};
    // what the tile drives into the mesh and to its core
    wire [1:0] net = {dut.gen_tile[t].u_tile.flit_valid_o,
                      dut.gen_tile[t].u_tile.credit_valid_o};

    always @(negedge clk) begin
      if (rst_n) begin
        if (^dut.gen_tile[t].u_tile.raw_all === 1'bx) begin
          x_cycles[t]++;
        end
        if (iso === 1'b1) begin
          iso_cycles[t]++;
        end
        if (^{iso, ctl, sts} === 1'bx) begin
          fail($sformatf("tile %0d: X on a control output of the clamps (iso %b ctl %b status %b)",
                         t, iso, ctl, sts));
        end
        if (iso === 1'b1 && ({ctl, sts} !== '0 || z_data !== 1'b0)) begin
          fail($sformatf("tile %0d: isolated, but a clamp output is not 0", t));
        end
        if (iso === 1'b0 && x_data === 1'bx &&
            (ctl[4] === 1'b1 || ctl[3] === 1'b1 || ctl[0] === 1'b1)) begin
          fail($sformatf("tile %0d: X in a payload with its valid high", t));
        end
        if (^net === 1'bx) begin
          fail($sformatf("tile %0d: X on a valid into the mesh (%b)", t, net));
        end
        if (net[1] === 1'b1 && ^dut.gen_tile[t].u_tile.flit_o === 1'bx) begin
          fail($sformatf("tile %0d: X in a flit sent into the mesh", t));
        end
        if (^{req_ready[t], resp_valid[t], pwr_state[t]} === 1'bx) begin
          fail($sformatf("tile %0d: X on a top-level output", t));
        end
        if (resp_valid[t] === 1'b1 && ^{resp_tag[t], resp_rdata[t]} === 1'bx) begin
          fail($sformatf("tile %0d: X in a core response", t));
        end
      end
    end
  end

  function automatic logic [31:0] addr_of(input int unsigned bank, input int unsigned set,
                                          input int unsigned tg);
    return {19'(tg), 6'(set), 2'(bank), 5'b0};
  endfunction

  // One request, to the end. Gives the read data back.
  task automatic do_op(input int unsigned t, input logic [1:0] o,
                       input logic [31:0] a, input logic [31:0] d,
                       output logic [31:0] q);
    int unsigned waited;
    @(negedge clk);
    req_valid[t] = 1'b1;
    op[t]        = o;
    addr[t]      = a;
    wdata[t]     = d;
    be[t]        = 4'hF;
    tag[t]       = 4'(t + 1);
    waited       = 0;
    @(posedge clk);
    while (req_ready[t] !== 1'b1) begin
      waited++;
      if (waited > 5000) begin
        fail($sformatf("tile %0d: request never taken", t));
        break;
      end
      @(posedge clk);
    end
    @(negedge clk);
    req_valid[t] = 1'b0;
    waited       = 0;
    while (resp_valid[t] !== 1'b1) begin
      waited++;
      if (waited > 5000) begin
        fail($sformatf("tile %0d: no response", t));
        break;
      end
      @(negedge clk);
    end
    q = resp_rdata[t];
  endtask

  task automatic expect_load(input int unsigned t, input logic [31:0] a,
                             input logic [31:0] want);
    logic [31:0] got;
    do_op(t, 2'd0, a, '0, got);
    if (got !== want) begin
      fail($sformatf("tile %0d: load of %h gave %h, not %h", t, a, got, want));
    end
  endtask

  task automatic until_state(input int unsigned t, input logic [3:0] s);
    int unsigned waited;
    waited = 0;
    while (pwr_state[t] !== s) begin
      waited++;
      if (waited > 20000) begin
        fail($sformatf("tile %0d: never reached power state %0d", t, s));
        break;
      end
      @(negedge clk);
    end
  endtask

  logic [31:0] unused_q;

  initial begin
    for (int unsigned t = 0; t < N; t++) begin
      x_cycles[t]   = 0;
      iso_cycles[t] = 0;
    end
    repeat (8) @(negedge clk);
    arst_n = 1'b1;
    wait (rst_n === 1'b1);
    repeat (4) @(negedge clk);

    // tile 0 owns a line in each of two banks; tile 2 shares one with it
    do_op(0, 2'd1, addr_of(0, 5, 1), 32'hC0FFEE01, unused_q);
    do_op(0, 2'd1, addr_of(3, 9, 2), 32'hC0FFEE02, unused_q);
    do_op(0, 2'd1, addr_of(1, 7, 3), 32'hC0FFEE03, unused_q);
    expect_load(2, addr_of(1, 7, 3), 32'hC0FFEE03);

    sleep_req[0] = 1'b1;
    until_state(0, PWR_OFF);

    // the mesh, tile 0's bank and tile 0's old lines, with its L1 dark
    expect_load(1, addr_of(0, 5, 1), 32'hC0FFEE01);
    expect_load(3, addr_of(3, 9, 2), 32'hC0FFEE02);
    do_op(2, 2'd1, addr_of(1, 7, 3), 32'hBADC0DE3, unused_q);
    do_op(1, 2'd1, addr_of(0, 11, 4), 32'h0DDBA114, unused_q);
    expect_load(3, addr_of(0, 11, 4), 32'h0DDBA114);
    expect_load(1, addr_of(1, 7, 3), 32'hBADC0DE3);
    repeat (50) @(negedge clk);

    // a second tile goes down while the first is still off, by its policy
    sleep_timeout[2] = 20'd30;
    until_state(2, PWR_OFF);
    expect_load(3, addr_of(1, 7, 3), 32'hBADC0DE3);

    // tile 0 wakes on its own core's request
    expect_load(0, addr_of(1, 7, 3), 32'hBADC0DE3);
    sleep_req[0]     = 1'b0;
    sleep_timeout[2] = '0;
    until_state(0, PWR_RUN);
    until_state(2, PWR_RUN);
    expect_load(0, addr_of(0, 5, 1), 32'hC0FFEE01);
    expect_load(2, addr_of(0, 11, 4), 32'h0DDBA114);
    do_op(0, 2'd1, addr_of(3, 9, 2), 32'h5EED0002, unused_q);
    expect_load(2, addr_of(3, 9, 2), 32'h5EED0002);
    repeat (20) @(negedge clk);

    $display("X-CHECK cycles %0d", cycles);
    for (int unsigned t = 0; t < N; t++) begin
      $display("X-CHECK tile %0d: isolated %0d cycles, raw outputs X in %0d cycles",
               t, iso_cycles[t], x_cycles[t]);
    end
    if (x_cycles[0] == 0 || x_cycles[2] == 0) begin
      fail("the raw outputs of an L1 that was off were never X");
    end
    if (x_cycles[1] != 0 || x_cycles[3] != 0) begin
      fail("raw outputs X on a tile that never slept");
    end
    if (errors == 0) begin
      $display("X-CHECK PASS");
    end else begin
      $display("X-CHECK FAILED with %0d errors", errors);
    end
    $finish;
  end

  initial begin
    #5000000;
    $display("X-CHECK FAILED: the run did not end");
    $finish;
  end

endmodule : tb_iso_x
