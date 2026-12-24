// Shared package: sizing parameters, address decode, L1 and directory state
// enums, message and vnet enums, flit and head-payload structs.
//
// The L1 tag is non-contiguous. The home-bank bits addr[6:5] sit below the L1
// index, so the tag has to carry them; otherwise two lines that differ only in
// home bank alias in the same set.

package coh_pkg;

  // ---- system geometry ----
  localparam int unsigned NUM_TILES   = 4;
  localparam int unsigned MESH_X      = 2;
  localparam int unsigned MESH_Y      = 2;
  localparam int unsigned TILE_ID_W   = $clog2(NUM_TILES);   // 2
  localparam int unsigned MESH_X_W    = $clog2(MESH_X);      // 1
  localparam int unsigned MESH_Y_W    = $clog2(MESH_Y);      // 1

  // ---- address geometry ----
  localparam int unsigned ADDR_W      = 32;
  localparam int unsigned LINE_BYTES  = 32;
  localparam int unsigned LINE_W      = LINE_BYTES * 8;              // 256
  localparam int unsigned WORD_W      = 32;
  localparam int unsigned BE_W        = WORD_W / 8;                  // 4
  localparam int unsigned WORDS_PER_LINE = LINE_W / WORD_W;          // 8

  localparam int unsigned OFFSET_W    = $clog2(LINE_BYTES);          // 5
  localparam int unsigned BANK_W      = $clog2(NUM_TILES);           // 2
  localparam int unsigned LINE_ADDR_W = ADDR_W - OFFSET_W;           // 27
  localparam int unsigned WORD_SEL_W  = $clog2(WORDS_PER_LINE);      // 3

  // Address field positions, from LSB:
  //   [4:0]   block offset
  //   [6:5]   home bank id
  //   [12:7]  L1 / L2 set index
  //   [31:13] upper tag
  localparam int unsigned BANK_LSB    = OFFSET_W;                    // 5
  localparam int unsigned IDX_LSB     = OFFSET_W + BANK_W;           // 7

  // ---- L1 data cache ----
  // 64 sets x 2 ways x 32 B = 4 KB, PIPT, write-back/write-allocate
  localparam int unsigned L1_SETS     = 64;
  localparam int unsigned L1_WAYS     = 2;
  localparam int unsigned L1_IDX_W    = $clog2(L1_SETS);             // 6
  localparam int unsigned L1_WAY_W    = $clog2(L1_WAYS);             // 1

  localparam int unsigned L1_UTAG_W   = ADDR_W - (IDX_LSB + L1_IDX_W); // 19
  // full L1 tag = upper tag ++ home-bank bits
  localparam int unsigned L1_TAG_W    = L1_UTAG_W + BANK_W;            // 21

  // ---- L2 / directory bank ----
  // 64 sets x 8 ways x 32 B = 16 KB per bank, inclusive. A bank only sees
  // addresses whose home-bank field selects it, so the bank bits are not in
  // the L2 tag.
  localparam int unsigned L2_SETS     = 64;
  localparam int unsigned L2_WAYS     = 8;
  localparam int unsigned L2_IDX_W    = $clog2(L2_SETS);             // 6
  localparam int unsigned L2_WAY_W    = $clog2(L2_WAYS);             // 3
  localparam int unsigned L2_TAG_W    = ADDR_W - (IDX_LSB + L2_IDX_W); // 19

  // ---- MSHR / TBE ----
  localparam int unsigned MSHR_ENTRIES = 4;
  localparam int unsigned MSHR_IDX_W   = $clog2(MSHR_ENTRIES);       // 2
  // writeback buffer: lines of evicted M/E victims waiting for their Put-Ack
  localparam int unsigned WB_ENTRIES   = 2;
  localparam int unsigned WB_IDX_W     = (WB_ENTRIES > 1) ? $clog2(WB_ENTRIES) : 1;
  localparam int unsigned TBE_ENTRIES  = 4;
  localparam int unsigned TBE_IDX_W    = $clog2(TBE_ENTRIES);        // 2
  localparam int unsigned CORE_TAG_W   = 4;

  // ack_cnt is signed: Inv-Acks can arrive before the Data that carries the
  // AckCount. Range is -(NUM_TILES-1) .. +(NUM_TILES-1). The same width is
  // used unsigned for binv_expect, which counts up to NUM_TILES. Derived from
  // NUM_TILES so it scales with the tile count.
  localparam int unsigned ACK_CNT_W    = $clog2(NUM_TILES) + 1;
  // AckCount in a head flit is unsigned, 0 .. NUM_TILES-1
  localparam int unsigned ACK_FIELD_W  = $clog2(NUM_TILES);

  // ---- network ----
  localparam int unsigned NUM_VNETS       = 3;
  localparam int unsigned VNET_W          = $clog2(NUM_VNETS + 1);   // 2
  localparam int unsigned VCS_PER_VNET    = 2;
  localparam int unsigned VC_ID_W         = $clog2(VCS_PER_VNET);    // 1
  localparam int unsigned VCS_PER_PORT    = NUM_VNETS * VCS_PER_VNET;// 6
  localparam int unsigned VC_SEL_W        = $clog2(VCS_PER_PORT);    // 3
  localparam int unsigned VC_DEPTH        = 4;
  localparam int unsigned CREDIT_W        = $clog2(VC_DEPTH + 1);    // 3

  localparam int unsigned NUM_PORTS       = 5;                       // N E S W L
  localparam int unsigned PORT_W          = $clog2(NUM_PORTS);       // 3

  localparam int unsigned FLIT_PAYLOAD_W  = 128;
  localparam int unsigned FLITS_PER_LINE  = LINE_W / FLIT_PAYLOAD_W; // 2

  // ---- memory model ----
  localparam int unsigned MEM_LATENCY = 20;

  // ---- liveness bounds (assertion limits, in cycles) ----
  // No bound on VN2 ejection backpressure: an L1's vn2_ready_o is tied high
  // and the directory's VN2 queue asserts it never fills.
  localparam int unsigned MSHR_TIMEOUT = 1000;
  localparam int unsigned TBE_TIMEOUT  = 500;

  // ---- router port encoding ----
  typedef enum logic [PORT_W-1:0] {
    PORT_NORTH = 3'd0,
    PORT_EAST  = 3'd1,
    PORT_SOUTH = 3'd2,
    PORT_WEST  = 3'd3,
    PORT_LOCAL = 3'd4
  } port_e;

  // ---- virtual networks ----
  // Assigned by dependency depth: a request may cause a forward, a forward
  // may cause a response, a response causes nothing.
  typedef enum logic [VNET_W-1:0] {
    VN0_REQ  = 2'd0,   // may stall arbitrarily
    VN1_FWD  = 2'd1,   // may stall on a transient L1 state
    VN2_RSP  = 2'd2    // must never stall (sink)
  } vnet_e;

  // ---- per-input-VC state in a router input unit ----
  //   IDLE   = empty
  //   ROUTED = head buffered and routed, waiting for the switch
  //   ACTIVE = head sent, body/tail flowing
  typedef enum logic [1:0] {
    VC_IDLE    = 2'd0,
    VC_ROUTED  = 2'd1,
    VC_ACTIVE  = 2'd2
  } vc_state_e;

  // ---- L1 coherence states: 4 stable + 9 transient ----
  // suffix A = awaiting acks, D = awaiting data
  typedef enum logic [3:0] {
    L1_I      = 4'd0,
    L1_S      = 4'd1,
    L1_E      = 4'd2,
    L1_M      = 4'd3,
    L1_IS_D   = 4'd4,   // issued GetS, awaiting data
    L1_IM_AD  = 4'd5,   // issued GetM, awaiting data and acks
    L1_IM_A   = 4'd6,   // data in, acks outstanding
    L1_SM_AD  = 4'd7,   // upgrade issued, awaiting data/AckCount and acks
    L1_SM_A   = 4'd8,   // AckCount known, acks outstanding
    L1_MI_A   = 4'd9,   // PutM issued, awaiting Put-Ack
    L1_EI_A   = 4'd10,  // PutE issued, awaiting Put-Ack
    L1_SI_A   = 4'd11,  // PutS issued, awaiting Put-Ack
    L1_II_A   = 4'd12   // evicting, invalidated mid-flight, awaiting Put-Ack
  } l1_state_e;

  // ---- directory states ----
  // S_D = had M or E, forwarded a GetS, waiting for the owner's data
  typedef enum logic [2:0] {
    DIR_I   = 3'd0,
    DIR_S   = 3'd1,
    DIR_E   = 3'd2,
    DIR_M   = 3'd3,
    DIR_S_D = 3'd4
  } dir_state_e;

  // ---- directory TBE states ----
  typedef enum logic [1:0] {
    TBE_INVALID   = 2'd0,
    TBE_MEM_PEND  = 2'd1,   // L2 miss, awaiting memory data
    TBE_INV_PEND  = 2'd2,   // back-invalidation in flight
    TBE_WB_PEND   = 2'd3    // dirty victim being written to memory
  } tbe_state_e;

  // ---- message types ----
  // 5 bits, one block of codes per vnet. The head flit has spare payload bits.
  typedef enum logic [4:0] {
    // ---- VN0: requests (L1 -> directory, directory -> memory) ----
    MSG_GETS       = 5'd0,
    MSG_GETM       = 5'd1,
    MSG_PUTS       = 5'd2,
    MSG_PUTM       = 5'd3,   // carries data
    MSG_PUTE       = 5'd4,
    MSG_MEM_READ   = 5'd5,
    MSG_MEM_WRITE  = 5'd6,   // carries data

    // ---- VN1: forwards / interventions (directory -> L1) ----
    MSG_FWD_GETS   = 5'd8,
    MSG_FWD_GETM   = 5'd9,
    MSG_INV        = 5'd10,
    MSG_PUT_ACK    = 5'd11,
    MSG_RECALL     = 5'd12,  // back-invalidation; reuses the Fwd-GetM arc at L1
    MSG_RECALL_INV = 5'd13,  // back-invalidation of a sharer; reuses the Inv arc

    // ---- VN2: responses (never stalls) ----
    MSG_DATA_DIR   = 5'd16,  // data from directory, carries AckCount
    MSG_DATA_E     = 5'd17,  // exclusive data from directory
    MSG_DATA_OWNER = 5'd18,  // data forwarded owner -> requester
    MSG_INV_ACK    = 5'd19,
    MSG_WB_DATA    = 5'd20,  // owner/L1 data back to the directory
    MSG_MEM_DATA   = 5'd21,  // memory -> directory fill
    MSG_RECALL_ACK = 5'd22   // Inv-Ack for a recall; answers the directory
  } msg_type_e;

  // ---- coherence message between an L1 and a directory bank ----
  // The NIC packetizes this into flits; the direct-connect harness passes it
  // whole.
  typedef struct packed {
    msg_type_e                 msg_type;
    logic [LINE_ADDR_W-1:0]    addr;
    logic [TILE_ID_W-1:0]      src;
    logic [TILE_ID_W-1:0]      dst;
    logic [TILE_ID_W-1:0]      requester;   // for forwards: who to answer
    logic [ACK_FIELD_W-1:0]    ack_count;   // for Data from the directory
    logic [LINE_W-1:0]         data;
  } coh_msg_t;

  localparam int unsigned COH_MSG_W = $bits(coh_msg_t);
  // everything but the line; data is the low LINE_W bits of the struct
  localparam int unsigned COH_HDR_W = COH_MSG_W - LINE_W;

  // ---- L1 controller events (state table columns) ----
  typedef enum logic [3:0] {
    EV_LOAD          = 4'd0,
    EV_STORE         = 4'd1,
    EV_EVICT         = 4'd2,
    EV_FWD_GETS      = 4'd3,
    EV_FWD_GETM      = 4'd4,
    EV_INV           = 4'd5,
    EV_PUT_ACK       = 4'd6,
    EV_DATA_E_DIR    = 4'd7,   // DataE from the directory
    EV_DATA_DIR_A0   = 4'd8,   // Data from the directory, AckCount == 0
    EV_DATA_DIR_AGT0 = 4'd9,   // Data from the directory, AckCount > 0
    EV_DATA_OWNER    = 4'd10,  // Data forwarded by the previous owner
    EV_INV_ACK       = 4'd11
  } l1_event_e;

  // ---- L1 table actions ----
  // A blank cell sets `illegal`, which raises $error; there is no permissive
  // default.
  typedef struct packed {
    logic illegal;      // the event cannot occur in this state
    logic stall;        // leave the message at the head of its queue, retry
    logic hit;          // satisfy the core request from the cache
    logic send_gets;
    logic send_getm;
    logic send_puts;
    logic send_putm;    // carries data
    logic send_pute;
    logic send_inv_ack; // Inv-Ack to the requester named in the message
    logic send_data_req;// Data to the requester named in the message
    logic send_data_dir;// WB-Data to the directory as well
    logic ack_dec;      // ack_cnt--
    logic ack_add;      // ack_cnt += AckCount from the Data message
    logic fill_data;    // capture the data carried by this message
    logic complete;     // retire the MSHR and answer the core
  } l1_action_t;

  // ---- directory controller events (state table columns) ----
  // PutS is split by whether the requester is the last sharer, Put{M,E} by
  // whether the requester is the recorded owner (race R5).
  typedef enum logic [3:0] {
    DEV_GETS            = 4'd0,
    DEV_GETM            = 4'd1,
    DEV_PUTS_NOT_LAST   = 4'd2,
    DEV_PUTS_LAST       = 4'd3,
    DEV_PUTM_OWNER      = 4'd4,
    DEV_PUTM_NON_OWNER  = 4'd5,
    DEV_PUTE_OWNER      = 4'd6,
    DEV_PUTE_NON_OWNER  = 4'd7,
    DEV_DATA            = 4'd8
  } dir_event_e;

  typedef struct packed {
    logic illegal;
    logic stall;
    logic send_data;          // Data to the requester, carrying AckCount
    logic send_data_e;        // DataE to the requester
    logic send_inv_others;    // Inv to every sharer except the requester
    logic send_fwd_gets;      // Fwd-GetS to the owner
    logic send_fwd_getm;      // Fwd-GetM to the owner
    logic send_put_ack;
    logic add_sharer;         // sharers |= requester
    logic remove_sharer;      // sharers &= ~requester
    logic clear_sharers;
    logic sharers_owner_req;  // sharers = {owner, requester}
    logic set_owner_req;
    logic clear_owner;
    logic copy_data_l2;       // write the message's data into the L2 line
  } dir_action_t;

  // ---- directory line metadata, stored beside the L2 tag ----
  typedef struct packed {
    logic                      valid;
    logic [L2_TAG_W-1:0]       tag;
    dir_state_e                dir_state;
    logic [NUM_TILES-1:0]      sharers;
    logic [TILE_ID_W-1:0]      owner;
    logic                      data_valid;  // L2 copy is current
  } dir_meta_t;

  // ---- core request opcodes (driven by req_gen) ----
  typedef enum logic [1:0] {
    OP_LD         = 2'd0,
    OP_ST         = 2'd1,
    OP_EVICT_HINT = 2'd2
  } core_op_e;

  // ---- MSHR entry ----
  // ack_cnt goes negative when Inv-Acks arrive before Data; see ACK_CNT_W
  typedef struct packed {
    logic                          valid;
    logic [LINE_ADDR_W-1:0]        addr;
    l1_state_e                     state;
    logic signed [ACK_CNT_W-1:0]   ack_cnt;
    core_op_e                      op;
    logic [WORD_W-1:0]             wdata;        // store data; the response word once data is in
    logic [BE_W-1:0]               be;
    logic [WORD_SEL_W-1:0]         word_sel;    // word of the line the core asked for
    logic [CORE_TAG_W-1:0]         core_tag;
    logic [L1_WAY_W-1:0]           victim_way;
    logic                          is_evict;     // Put transaction
    logic                          has_wb;       // eviction owns a writeback buffer entry
    logic [WB_IDX_W-1:0]           wb_idx;
    logic                          done;         // finished, ready to retire
  } mshr_e;

  // ---- directory transaction buffer entry ----
  // One per line the directory is waiting on: S_D awaiting the owner's data,
  // an L2 miss awaiting memory, or a back-invalidation collecting acks.
  //
  // Age counters are 16 bits, not derived from the timeout: the bound is a
  // module parameter and may be raised past the default. The counters are not
  // in this struct; they live in the `ifndef SYNTHESIS` block of the file that
  // checks them.
  localparam int unsigned AGE_W = 16;

  typedef struct packed {
    logic                        valid;
    tbe_state_e                  state;
    logic [LINE_ADDR_W-1:0]      addr;
    logic [L2_WAY_W-1:0]         way;
    logic [TILE_ID_W-1:0]        requester;
    logic signed [ACK_CNT_W-1:0] ack_cnt;
  } tbe_e;

  // ---- flit ----
  // Wormhole with VCs. A control packet is one head+tail flit; a data packet
  // is head + FLITS_PER_LINE body/tail flits.
  typedef struct packed {
    logic                       head;
    logic                       tail;
    vnet_e                      vnet;
    logic [VC_ID_W-1:0]         vc_id;
    logic [MESH_X_W-1:0]        dst_x;
    logic [MESH_Y_W-1:0]        dst_y;
    logic [TILE_ID_W-1:0]       src_id;
    logic [FLIT_PAYLOAD_W-1:0]  payload;
  } flit_t;

  localparam int unsigned FLIT_W = $bits(flit_t);

  // ---- head-flit control payload, overlaid on flit_t.payload ----
  typedef struct packed {
    msg_type_e                  msg_type;   // 5
    logic [LINE_ADDR_W-1:0]     addr;       // 27
    logic [TILE_ID_W-1:0]       requester;  // 2  (for forwards: who to answer)
    logic [ACK_FIELD_W-1:0]     ack_count;  // 3  (for Data from directory)
  } head_payload_t;

  localparam int unsigned HEAD_PAYLOAD_W = $bits(head_payload_t);
  localparam int unsigned HEAD_PAD_W     = FLIT_PAYLOAD_W - HEAD_PAYLOAD_W;

  // ---- address decode helpers ----
  // All address slicing goes through these.
  function automatic logic [BANK_W-1:0] addr_home_bank(input logic [ADDR_W-1:0] a);
    return a[BANK_LSB +: BANK_W];
  endfunction

  function automatic logic [L1_IDX_W-1:0] addr_l1_index(input logic [ADDR_W-1:0] a);
    return a[IDX_LSB +: L1_IDX_W];
  endfunction

  // non-contiguous: upper tag ++ home-bank bits
  function automatic logic [L1_TAG_W-1:0] addr_l1_tag(input logic [ADDR_W-1:0] a);
    return {a[ADDR_W-1 -: L1_UTAG_W], a[BANK_LSB +: BANK_W]};
  endfunction

  function automatic logic [L2_IDX_W-1:0] addr_l2_index(input logic [ADDR_W-1:0] a);
    return a[IDX_LSB +: L2_IDX_W];
  endfunction

  function automatic logic [L2_TAG_W-1:0] addr_l2_tag(input logic [ADDR_W-1:0] a);
    return a[ADDR_W-1 -: L2_TAG_W];
  endfunction

  function automatic logic [LINE_ADDR_W-1:0] addr_line(input logic [ADDR_W-1:0] a);
    return a[ADDR_W-1 -: LINE_ADDR_W];
  endfunction

  // Same fields from a line address (offset already stripped).
  function automatic logic [BANK_W-1:0] line_home_bank(input logic [LINE_ADDR_W-1:0] l);
    return l[0 +: BANK_W];
  endfunction

  function automatic logic [L1_IDX_W-1:0] line_l1_index(input logic [LINE_ADDR_W-1:0] l);
    return l[BANK_W +: L1_IDX_W];
  endfunction

  function automatic logic [L1_TAG_W-1:0] line_l1_tag(input logic [LINE_ADDR_W-1:0] l);
    return {l[LINE_ADDR_W-1 -: L1_UTAG_W], l[0 +: BANK_W]};
  endfunction

  function automatic logic [L2_IDX_W-1:0] line_l2_index(input logic [LINE_ADDR_W-1:0] l);
    return l[BANK_W +: L2_IDX_W];
  endfunction

  function automatic logic [L2_TAG_W-1:0] line_l2_tag(input logic [LINE_ADDR_W-1:0] l);
    return l[LINE_ADDR_W-1 -: L2_TAG_W];
  endfunction

  // mesh coordinates of a tile id: (x,y) = (id[0], id[1])
  function automatic logic [MESH_X_W-1:0] tile_x(input logic [TILE_ID_W-1:0] id);
    return id[0 +: MESH_X_W];
  endfunction

  function automatic logic [MESH_Y_W-1:0] tile_y(input logic [TILE_ID_W-1:0] id);
    return id[MESH_X_W +: MESH_Y_W];
  endfunction

  // VC index within a port is {vnet, vc_id}. VCS_PER_VNET is a power of two.
  function automatic logic [VC_SEL_W-1:0] vc_index(
      input vnet_e vn, input logic [VC_ID_W-1:0] vc);
    // goes through a local because `{a, b}[N-1:0]` does not parse in the
    // Verilog-2005 front ends of the open-source flow
    logic [VNET_W+VC_ID_W-1:0] idx;
    idx = {VNET_W'(vn), vc};
    return VC_SEL_W'(idx);
  endfunction

  function automatic vnet_e vc_to_vnet(input logic [VC_SEL_W-1:0] idx);
    return vnet_e'(idx[VC_SEL_W-1 : VC_ID_W]);
  endfunction

  // VC id a tile's packets use within a vnet. A packet keeps this id for its
  // whole path, so each id is an independent XY-routed subnetwork:
  // deadlock-free on its own and FIFO between any pair of tiles that share
  // it. The coherence protocol relies on that FIFO order.
  function automatic logic [VC_ID_W-1:0] src_vc_id(input logic [TILE_ID_W-1:0] t);
    return t[VC_ID_W-1:0];
  endfunction

  function automatic logic [VC_ID_W-1:0] vc_to_id(input logic [VC_SEL_W-1:0] idx);
    return idx[VC_ID_W-1:0];
  endfunction

  // Rebuild a line address from an L1 tag and set index. Inverse of
  // addr_l1_tag; keep the two in step.
  function automatic logic [LINE_ADDR_W-1:0] l1_line_addr(
      input logic [L1_TAG_W-1:0] tg, input logic [L1_IDX_W-1:0] idx);
    return {tg[L1_TAG_W-1 -: L1_UTAG_W], idx, tg[BANK_W-1:0]};
  endfunction

  // word select within a line, from the byte offset
  function automatic logic [WORD_SEL_W-1:0] addr_word_sel(input logic [ADDR_W-1:0] a);
    return a[$clog2(WORD_W/8) +: WORD_SEL_W];
  endfunction

  // Vnet of a message class. Assigned by dependency depth (request, forward,
  // response), not by sender.
  function automatic vnet_e msg_vnet(input msg_type_e t);
    unique case (t)
      MSG_GETS, MSG_GETM, MSG_PUTS, MSG_PUTM, MSG_PUTE,
      MSG_MEM_READ, MSG_MEM_WRITE:                       return VN0_REQ;
      MSG_FWD_GETS, MSG_FWD_GETM, MSG_INV, MSG_PUT_ACK,
      MSG_RECALL, MSG_RECALL_INV:                        return VN1_FWD;
      default:                                           return VN2_RSP;
    endcase
  endfunction

  // Whether a message carries a full cache line.
  function automatic logic msg_carries_data(input msg_type_e t);
    unique case (t)
      MSG_PUTM, MSG_MEM_WRITE, MSG_DATA_DIR, MSG_DATA_E,
      MSG_DATA_OWNER, MSG_WB_DATA, MSG_MEM_DATA:         return 1'b1;
      default:                                           return 1'b0;
    endcase
  endfunction

  // Which agent in a tile consumes a VN2 response. VN0 always goes to the
  // directory and VN1 to the cache, but VN2 carries both data for a cache and
  // recall responses for a home bank, possibly to the same tile. The NIC only
  // sees the flit, so the choice depends on message type alone. This is why a
  // recall has its own ack type.
  function automatic logic vn2_consumer_is_dir(input msg_type_e t);
    unique case (t)
      MSG_WB_DATA, MSG_RECALL_ACK, MSG_MEM_DATA:         return 1'b1;
      default:                                           return 1'b0;
    endcase
  endfunction

  // ---- power states of a tile's L1 domain ----
  // Down in the order listed from QUIESCE to OFF, up from SW_ON to RUN.
  // A request to wake takes the controller back to RUN from QUIESCE, FLUSH
  // and DRAIN. From CLK_OFF on it goes all the way down first.
  typedef enum logic [3:0] {
    PWR_RUN     = 4'd0,
    PWR_QUIESCE = 4'd1,   // no new core requests; wait for the ones in flight
    PWR_FLUSH   = 4'd2,   // give every line back to its home bank
    PWR_DRAIN   = 4'd3,   // wait for the last Put-Ack and for the queues
    PWR_CLK_OFF = 4'd4,   // point of no return
    PWR_ISO_ON  = 4'd5,
    PWR_RST_ON  = 4'd6,
    PWR_SW_OFF  = 4'd7,   // switch open, wait for the acknowledge to fall
    PWR_OFF     = 4'd8,
    PWR_SW_ON   = 4'd9,   // switch closed, wait for the acknowledge
    PWR_CLK_ON  = 4'd10,  // clock running with reset held
    PWR_RST_OFF = 4'd11,
    PWR_ISO_OFF = 4'd12
  } pwr_state_e;

  // Width of the idle count of the sleep policy: timeouts up to 2^20 - 1
  // cycles.
  localparam int unsigned SLEEP_TO_W = 20;

  function automatic logic is_stable_l1(input l1_state_e s);
    return (s == L1_I) || (s == L1_S) || (s == L1_E) || (s == L1_M);
  endfunction

endpackage : coh_pkg
