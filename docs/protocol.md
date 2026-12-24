# Protocol

Directory MESI over four tiles. Each tile has a private L1 and one bank of the
shared L2. The L2 is inclusive and is also the directory: state, sharer vector
and owner are stored next to each L2 tag. Address bits [6:5] pick the home bank
of a line, and every request for the line goes to that bank. A bank that needs
a way for a new line first recalls the victim from every L1 that holds it.

`ENABLE_E=0` gives MSI. It changes one directory arc: I + GetS answers Data and
goes to S, not DataE and E.

## Messages

| VN | Class | Messages | Path |
| --- | --- | --- | --- |
| VN0 | requests | GetS, GetM, PutS, PutE, PutM | L1 to home bank |
| VN1 | forwards | Fwd-GetS, Fwd-GetM, Inv, Put-Ack, Recall, Recall-Inv | home bank to L1 |
| VN2 | responses | Data (with AckCount), DataE | home bank to L1 |
| VN2 | responses | Data-owner, Inv-Ack | L1 to L1 |
| VN2 | responses | WB-Data, Recall-Ack | L1 to home bank |

- PutM, Data, DataE, Data-owner and WB-Data carry the line: a head flit plus
  two body flits. Every other message is one flit.
- Recall and Recall-Inv are the bank taking a line back. The L1 handles them on
  its Fwd-GetM and Inv arcs but replies to the home bank: WB-Data for a Recall,
  Recall-Ack for a Recall-Inv.
- Recall-Ack is a separate type from Inv-Ack because the NIC hands a VN2
  message to the cache or to the bank by message type alone.
- Each bank has its own memory port. `coh_pkg` also defines MemRead, MemWrite
  and MemData codes; nothing sends them.

## Deadlock

A request can cause a forward, a forward can cause a response, a response
causes nothing. One network per level, and the last level is always accepted:

- L1: `vn2_ready_o` is tied high. The MSHR is allocated before the request
  leaves, so every response has an entry to land in.
- Bank: VN2 feeds an 8-entry queue served ahead of VN0. An assertion checks
  that it never fills.
- The L1 table stalls a VN1 message only in IS_D, IM_AD, IM_A, SM_AD and SM_A,
  which all wait on VN2. A bank leaves a VN0 request at the head of its queue
  on S_D, with no free TBE, or with a recall already running in the set. All
  three clear on VN2 messages.
- The networks share only the links. The NIC has a packetizer, credit counters
  and an eject path per network, and a router VC belongs to one network.

Routing is XY, so the channel dependency graph of each VC has no cycle.
Heads waiting for the same output VC take turns, so a request that is not
blocked is also not starved.

## L1 states

| State | Meaning |
| --- | --- |
| I | not held |
| S | read-only copy |
| E | only copy, clean; a store goes to M with no message |
| M | only copy, dirty |
| IS_D | GetS sent, waiting for data |
| IM_AD | GetM sent, waiting for data and acks |
| IM_A | data arrived, acks outstanding |
| SM_AD | upgrade from S: GetM sent, waiting for data and acks; loads still hit |
| SM_A | upgrade from S: AckCount known, acks outstanding; loads still hit |
| MI_A | PutM sent, waiting for Put-Ack; still answers forwards |
| EI_A | PutE sent, waiting for Put-Ack; still answers forwards |
| SI_A | PutS sent, waiting for Put-Ack; still answers Inv |
| II_A | evicting, line already given away; waiting for Put-Ack |

The table is `rtl/l1/l1_coh_fsm.sv`: 13 states by 12 events, 79 cells filled.
A blank cell sets `illegal` and an assertion in the controller fires.

- IM_A and SM_A have no arc to M. The controller moves the line to M when the
  ack count reaches zero.
- The tag array holds the state of every resident or incoming line, transient
  states included.
- An evicting line keeps its state in its MSHR and its way is free for reuse.
  The line of an M or E victim waits in the two-entry writeback buffer until
  the Put-Ack, and forwards for it are answered from there.
- An MSHR holds the request and the ack count, no line. Arriving data goes
  through a one-entry fill buffer into the array.

## Directory states

| State | Meaning |
| --- | --- |
| I | no L1 holds the line; L2 copy is current |
| S | the L1s in the sharer vector hold it read-only; L2 copy is current |
| E | one owner, granted by DataE; it may have written without a message |
| M | one owner, granted on a GetM; L2 copy is stale |
| S_D | was E or M, Fwd-GetS sent, waiting for the owner's WB-Data |

The table is `rtl/l2/dir_coh_fsm.sv`: 5 states by 9 events, 37 cells filled.
PutS is split by last sharer or not, PutM and PutE by whether the sender is the
recorded owner. A line in S_D and a recall in progress each hold one of the
bank's four TBEs. An L2 miss is not a state: the bank reads the line from
memory, installs it in I and retries the request.

## Load miss, line in M at another core

C1 loads. C0 holds the line in M. D is the home bank.

1. C1, I + Load: sends GetS to D and goes to IS_D.
2. D, M + GetS: sends Fwd-GetS to C0, sets the sharers to {C0, C1}, clears the
   owner, goes to S_D and takes a TBE.
3. C0, M + Fwd-GetS: sends Data-owner to C1 and WB-Data to D, goes to S.
4. C1, IS_D + Data-owner: fills the line, goes to S, answers the core.
5. D, S_D + WB-Data: writes the line into the L2, goes to S, frees the TBE.

Steps 4 and 5 can come in either order. The owner sends WB-Data from E as well
as from M, because the bank cannot see a silent E to M upgrade.

## Store to a line shared by others

C0, C1 and C2 hold the line in S. C0 stores.

1. C0, S + Store: sends GetM and goes to SM_AD.
2. D, S + GetM: sends Data with AckCount 2 to C0 and Inv to C1 and C2 with C0
   as requester. Clears the sharers, records C0 as owner, goes to M.
3. C1 and C2, S + Inv: each sends Inv-Ack to C0 and goes to I.
4. C0: Data adds 2 to `ack_cnt` and moves SM_AD to SM_A. Each Inv-Ack
   subtracts 1.
5. C0: with the data in and `ack_cnt` at zero, goes to M, does the store and
   answers the core.

`ack_cnt` is signed because the Data comes from D and the Inv-Acks from C1 and
C2, so the acks can arrive first. The count then goes to -1 and -2, and Data
brings it back to zero. With four tiles the range is -3 to +3. The bank sends
the full line with Data even when the requester already holds it in S.

## Ordering

Two messages from one sender to one tile on the same network must arrive in
the order sent. Example: a bank sends a cache a Fwd-GetM and later the Put-Ack
for that cache's PutM. If the Put-Ack arrived first the cache would retire the
eviction and the forward would find state I, which is a blank cell.

- The NIC injects all of a tile's packets on one VC per network, picked by the
  low bit of the tile id (`src_vc_id`).
- A packet keeps its VC index on every hop. There is no VC allocation stage:
  the head claims the output VC when it wins switch allocation. Two cycles per
  hop.
- XY gives one path per pair of tiles, a VC buffer is a FIFO, and an output VC
  stays busy until the credit for the tail returns. So packets on one VC
  between a pair of tiles cannot pass each other.
- `a_no_vc_change` and `a_head_only_when_idle` in `input_unit.sv` check this.

Nothing is ordered across networks or across senders. Most of the races below
come from that.

## Switching an L1 off

No message type was added for power gating. Before a tile's L1 loses its
supply it evicts every line with the PutS, PutE and PutM it already had,
and waits for every Put-Ack. To the home banks and to the other tiles a
cache that is going to sleep looks like a cache that is short of space.
Forwards, invalidations and recalls that cross with those evictions are
races R3, R4, R5, R9 and R11 above and are handled by the same states.

After the last Put-Ack no directory entry names the tile, so no forward,
invalidation or recall can be sent to it, and it has no request of its own
outstanding, so no response can either. The argument is in
[power.md](power.md#why-no-message-can-reach-an-l1-that-is-off).

## Races

Each has a test `test_rN_...` in `tb/tests/test_races.py` that forces the
interleaving by holding one tile's messages on one network.

| Race | What happens | Handling |
| --- | --- | --- |
| R1 early Inv-Ack | Inv-Acks reach a core in IM_AD before the Data with AckCount | IM_AD + Inv-Ack decrements the signed count and stays; Data adds AckCount |
| R2 upgrade loses the race | Two sharers store; the one ordered second gets an Inv in SM_AD | SM_AD + Inv sends Inv-Ack and goes to IM_AD to wait for the full line |
| R3 writeback vs forward | A Fwd-GetM reaches an owner whose PutM is in flight | MI_A + Fwd-GetM sends the line from the writeback buffer and goes to II_A; the bank only acks the late PutM |
| R4 stale PutS | A PutS lands after the line went to M at another core | M + PutS at the bank is a Put-Ack and nothing else; the owner stays |
| R5 PutE from non-owner | A PutE lands after ownership moved | A PutE from a tile that is not the recorded owner gets a Put-Ack; the owner stays |
| R6 two GetMs back to back | The second Fwd-GetM reaches a cache still in IM_AD | The bank changes owner when it sends the forward; IM_AD + Fwd-GetM stalls on VN1 until the data is in |
| R7 GetS into S_D | A GetS reaches the bank while it waits for the owner's data | S_D stalls GetS and GetM because the L2 copy is stale; Puts are still accepted |
| R8 no forward into a dead MSHR | A forward to a cache in II_A would find no data | Cannot occur: the bank changes owner when it sends a forward and drops a sharer before its Put-Ack. Blank cell |
| R9 back-invalidation hits M | The L2 evicts a line an L1 holds in M | Recall runs the Fwd-GetM arc; WB-Data goes to the bank, which writes memory and then frees the way |
| R10 false sharing storm | Four cores store to different words of one line | Measured, nothing to handle. The test reports ownership transfers per store |
| R11 silent upgrade then eviction | A PutM arrives for a line the bank records as E | E + PutM from the owner copies the data into the L2, acks, goes to I |
| R12 blocked VN0 does not stop VN1/VN2 | VN0 into one bank is saturated and stalled | The switch allocator skips VCs that cannot send; a failure trips the MSHR liveness assertion |
