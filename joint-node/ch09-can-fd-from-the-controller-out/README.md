# Chapter 9: bit timing, computed and refused

One bit, divided into time quanta, for each of the two phases. The node computes
its timing from the kernel clock it reads back at boot and refuses to start if
either phase cannot be solved exactly.

This is the arithmetic half of chapter 9. It needs no board, no transceiver and
no bus, which is why it was written first. The loopback, the message memory
layout and the first frame need the Nucleo and are not here yet.

The hardware at the other end of that bus is written up in chapter 10, and three
numbers from it belong to this chapter's arithmetic. The controller end's clock
is a packaged 40 MHz oscillator specified at plus or minus 20 ppm, which is a
printed tolerance rather than an assumed one. The transceiver loop delays that
step 5's delay compensation needs are collected there, with the one that is
still unknown marked as unknown. And the two ends will not agree on a sample
point, because 40 MHz and 80 MHz divide differently, which is a finding and not
a fault. See
[../ch10-the-motion-master/doc/board-findings.md](../ch10-the-motion-master/doc/board-findings.md),
in particular the section on the numbers this bus will be judged on.

## What runs

```bash
python tools/gen_bt_vectors.py            # regenerate the bit timing vectors
python tools/gen_bt_vectors.py --check    # for the build
python tools/gen_bt_vectors.py --table    # the table in doc/bit-timing.md
python test/test_bittiming.py             # the reference and its invariants

python tools/gen_msgram.py                # regenerate the layout vectors
python tools/gen_msgram.py --check        # for the build
python tools/gen_msgram.py --audit-chapter  # against chapter 9's budget row
python tools/gen_msgram.py --table        # the table in doc/message-memory.md
python test/test_msgram.py                # the layout and its invariants

python tools/gen_msgaddr.py               # regenerate the addressing vectors
python tools/gen_msgaddr.py --check       # for the build
python tools/gen_msgaddr.py --table       # the table in doc/message-memory.md
python test/test_msgaddr.py               # addressing, and its eight rules

python tools/gen_frame_vectors.py         # regenerate the frame vectors
python tools/gen_frame_vectors.py --check # for the build
python tools/gen_frame_vectors.py --table # the table in doc/frame-rules.md
python test/test_frame.py                 # the length code and its round trip

python tools/gen_initplan.py              # regenerate the configuration order
python tools/gen_initplan.py --check      # for the build
python tools/gen_initplan.py --table      # the table in doc/node-order.md
python test/test_initplan.py              # the order, and its seven rules

python tools/gen_planrun.py               # regenerate the executor's scenarios
python tools/gen_planrun.py --check       # for the build
python tools/gen_planrun.py --table       # the table in doc/node-order.md
python test/test_planrun.py               # eight register models, seven verdicts

python tools/gen_element.py               # regenerate the element vectors
python tools/gen_element.py --check       # for the build
python tools/gen_element.py --table       # the table in doc/element.md
python test/test_element.py               # the layout and its seven invariants

python tools/gen_fifo.py                  # regenerate the queue vectors
python tools/gen_fifo.py --check          # for the build
python tools/gen_fifo.py --table          # the tables in doc/node-queues.md
python test/test_fifo.py                  # the protocol, and an exhaustive sweep

python tools/gen_txrx.py                  # regenerate the transfer vectors
python tools/gen_txrx.py --check          # for the build
python tools/gen_txrx.py --table          # the table in doc/node-registers.md
python test/test_txrx.py                  # the order of a transfer, and a host loopback

python tools/gen_loopback.py              # regenerate the experiment's vectors
python tools/gen_loopback.py --check      # for the build
python tools/gen_loopback.py --table      # the table in doc/node-registers.md
python test/test_loopback.py              # the experiment, and nine ways it refuses

make                                      # needs a C compiler
make cross                                # needs arm-none-eabi-gcc
```

On the WSL side of win11 skyhorizon, `bing@JPTOUPM678`, the whole thing
including the C runs in seconds:

```bash
cd ~/src/robot-joint-node/joint-node/ch09-can-fd-from-the-controller-out; make
```

Everything except `make` runs on the win11 aquamarine authoring laptop. There is
no C compiler there, and the house rule is that one is never run there even
though Qt ships one, so the C half is never built where it is written.

It is built in continuous integration, which compiled it for the first time on
Tuesday 6 October 2026 with `-std=c11 -Wall -Wextra -Werror` and ran it against
the same vectors the Python half uses. Both halves are proven now. Neither has
been near the board, which is a different claim and is made nowhere.

## Why exact, and why it refuses

A bit rate that is one part in a thousand out works between two nodes that are
wrong in the same direction, and fails against anything else. So the prescaler
has to divide the kernel clock with no remainder, the quantum rate has to divide
the bit rate the same way, and anything else is refused rather than rounded into
place.

**And what it refuses is the bit rate, not the sample point.** That distinction
was left vague here until Wednesday 7 October 2026 and it matters: `bt_compute`
demands that the prescaler divide the kernel clock exactly and that the quantum
rate divide the bit rate exactly, then it reports whichever sample point the
quanta allow. An inexact sample point is reported, never refused. The reason is
that two ends of a CAN bus must agree on the bit rate and are not required to
sample at the same point, and the node's own first image lands on 81.3 per cent
rather than 80 for exactly that reason. See [`doc/node-clock.md`](doc/node-clock.md).

Five of the eighteen vectors are refusals:

| Refused because | Case |
|---|---|
| the bit rate does not divide the quantum rate | 666667 bit/s from 80 MHz |
| no prescaler divides the clock into the rate | 2 Mbit/s from 33 MHz |
| too few quanta a bit for a usable sample point | 2 Mbit/s from 6 MHz, 3 quanta |
| fewer quanta than the registers can hold | 40 Mbit/s from 80 MHz, 2 quanta |
| the same floor, at the clock the board can actually reach | 2 Mbit/s from 8 MHz, 4 quanta |

The first four fail for four different reasons, which was the original point of
the list. The fifth repeats the third's mechanism on purpose, because it is not
a probe of the rule but a design point: it is the data phase this chapter's
budget asks for, at the only kernel clock the first image can reach.

The first draft of that list had three cases labelled REFUSE and only one of
them refused. Two were legal timings with a disapproving name on them. They were
corrected rather than quietly dropped, because the point of the list is that the
refusal path has been exercised.

## The node's clock, which is not one of the hypothetical ones

Settled Wednesday 7 October 2026, and it shortened the first image considerably.

`FDCANSEL` offers three sources and no more: HSE, `PLL1_Q` and `PLL2_Q`. **There
is no HSI option**, so the 64 MHz the part boots on cannot clock this peripheral
at all, and the 8 MHz HSE from the on-board debugger is the only source that
needs no PLL. `00`, which selects it, is already the reset value.

Eight MHz solves 500 kbit/s at a prescaler of one, sixteen quanta a bit, sample
point 81.3 per cent. It does **not** solve a 2 Mbit/s data phase: four quanta a
bit is below this volume's floor of eight. So CAN FD's fast phase needs a PLL
whatever transceiver is fitted, which is a second and independent reason chapter
13 waits, the first being a transceiver that does not specify loop delay
symmetry.

The full argument, the sources for the register field, the measured HSE
deviation of about 0.14 per cent and the open question that deviation raises are
in [`doc/node-clock.md`](doc/node-clock.md).

## The registers, and the one trap that fails silently

Also Wednesday 7 October 2026. A timing that has been solved still has to be
written, and `bt_compute` stopped one step short of that until now.

`bt_pack_nbtp` and `bt_pack_dbtp` produce the register word, and
`bt_unpack_nbtp` and `bt_unpack_dbtp` read the four numbers back out of it, so a
configuration can be verified against what was intended rather than against the
fact of having written it. Every solved vector now carries its word, and both
implementations pack it, unpack it and compare.

**The two phases pack into different widths, and mixing them up is silent.** A
nominal timing at 80 MHz has a segment 1 of 127; the data field is five bits
wide and would truncate it to 31, configuring a bit rate nobody chose with
nothing reported anywhere. So both packers return a boolean and write nothing
when a value will not fit, and the caller must check it. The test packs a
nominal timing as a data word and requires the refusal, and that check was
watched turning red with the guard removed.

**The field widths confirm all eight of this chapter's limit constants**, from a
source that is not the one they came from. `BT_NOMINAL` and `BT_DATA` were
filled in from the register field definitions when this chapter was written. The
widths in the mainline driver for this peripheral agree on every one: 512, 256,
128 and 128 for the nominal phase, 32, 32, 16 and 16 for the data phase. That
closes a soft spot nobody had flagged.

## Stage two: the order, as data rather than as board code

Thursday 8 October 2026. The values were settled the day before. The order is the
other half, and it is the half that cannot be debugged on the board, because three
of the four things guessed about it were wrong and all three fail silently.

So the order is not written as a function that configures a controller. It is
produced as **data** by `fdcan_plan` in `src/bus/initplan.c`: twenty three
operations, each with a register, a mask, a value and a name, built by a function
that touches no hardware and names no vendor header. `src/bsp/` will walk the
list. Chapter 4's rule gets this for free, which is the rule's whole point.

```
python tools/gen_initplan.py --table      # the plan, step by step
python test/test_initplan.py              # the order and its seven rules
```

The plan is checked twice, and the second check is the one worth having:

| Check | Catches |
|---|---|
| it matches the committed vectors | drift, and a hand edit of either side |
| it obeys seven ordering rules | a sequence that is **wrong**, which no vector file can see, because vectors regenerated from a wrong generator agree with it perfectly |

That second claim was proved rather than asserted. Four mutations were applied to
the reference, **the vector file was regenerated each time so that it agreed with
the mutation**, and the test went red on the invariant alone: the message RAM
clear removed, `TEST` written before `CCCR`, `MON` dropped from internal loopback,
and `INIT` released before `CCE` was closed. The third was reported by the
distinct-plans rule, which noticed internal and external loopback had become the
same thing, rather than by the `MON` rule, which would also have fired.

`FDCAN_PLAN_MAX` bounds the array the plan is written into, and the C test asks
for one step fewer than the plan needs and requires a refusal, so a plan that
outgrows the bound fails on a host rather than overrunning a buffer on the board.

### And walking it, which is where the other two silent failures live

`fdcan_run` in `src/bus/planrun.c` executes the plan under two rules.

**Every write is read back.** `CCE` declines while `INIT` is clear, `TEST`
declines while `CCCR.TEST` is clear, and a wrong peripheral base accepts every
write and reads back the reset value. A sequence that writes and moves on reports
success in all three cases.

**Every wait is bounded and counted.** An unbounded spin on a board with one
serial port produces a blank console, which is indistinguishable from a part that
never started. A spin limit of zero is refused rather than read as "no limit".

Neither rule can be exercised on hardware, because a register that declines a
write does not announce it, which is the entire problem. So the hardware is a
256 word model with one deviation per scenario, **written twice**, once in the
generator and once in the C test, and both are compared against the recorded
sequence of bus accesses rather than against each other.

Eight scenarios, eight distinct outcomes, seven distinct verdicts. The one that
justifies the read-back rule is `test declines`: it needs loopback, because in
normal mode `TEST` is written with zero and reads zero, so a declined write there
is indistinguishable from an obeyed one. In loopback only the read-back notices.

**Two of the eight were added on Monday 9 November 2026 by asking which declared
verdict nothing produced.** `clear declines` became possible when
`fdcan_clear_fn` started returning a `bool`; `init reverts` reaches
`wait-clear-timeout`, which was declared, written into the vector header,
switched on in the C, and produced by no scenario at all, because the only
scenario that touches INIT is refused one step earlier by a read-back. The
generator now refuses to write its vectors when a declared verdict has no case,
and `test/test_planrun.py` derives that list from the generator instead of
keeping a second copy, which is how the gap survived.

Three more mutations, each removing one rule and each with the vectors regenerated
to agree, and all three turned the test red. The instructive one is removing
modify verification: the run does not then succeed, it reaches the final wait and
fails there instead, four steps late and pointing at the wrong register. A test
that only asked whether the run failed would have passed it.

The sequence, the three steps that are not obvious from it, the eight scenarios
and the list of what `src/bsp/` still has to contain are in
[`doc/node-order.md`](doc/node-order.md).

The addresses, the full register map, the `CCCR` gate, the message RAM
addressing question and **the sixteen step initialisation order** are in
[`doc/node-registers.md`](doc/node-registers.md). **The peripheral is not ST's
design**, it is the Bosch M_CAN, and the mainline Linux driver for it is code
that runs rather than a vendor summary, which is why it is the source here.

Four things that had been open there closed the same evening, and three of the
answers were not what the guesses said. The message RAM has to be **cleared**
before anything else, word by word, or an uninitialised buffer reads back as a
parity error that looks like a bus fault. Internal loopback is **three** bits and
not one, `CCCR.TEST`, `CCCR.MON` and `TEST.LBCK`, and `MON` is the one that keeps
the frame off the wire. `CCCR` must be written **before** `TEST`, because
`CCCR.TEST` is what makes `TEST` writable at all, so the obvious order fails
silently. And `GFC` = `0` **accepts** every non-matching frame rather than
rejecting it, which is the opposite way round from what the name suggests.

## The two phases do not share limits

This is the part that is easy to get wrong, and the chapter's printed snippet
gets it wrong: it uses one set of constants for both phases. One set cannot be
right for both. The fields that hold these numbers are much narrower in the data
phase, and the limits that suit the nominal phase silently accept data timings
the hardware cannot hold at all.

| Phase | Prescaler | seg1 | seg2 | jump width |
|---|---|---|---|---|
| Nominal | 1 to 512 | 1 to 256 | 1 to 128 | 1 to 128 |
| Data | 1 to 32 | 1 to 32 | 1 to 16 | 1 to 16 |

Those are the widths of the register fields, taken from the field definitions
rather than from a summary of them. A field of n bits holds 0 to 2^n - 1, and
the hardware adds one, so a nine bit prescaler field is a prescaler of 1 to 512.
That is why `bt_compute` takes the limits as an argument.

The eight quanta floor is **not** one of those limits. The registers allow three
quanta, and three is legal and useless. Eight is this volume's choice, written
as a field so that anyone who has read the standard, which has not been read
here, can lower it with a reason.

## The clock is not an arbitrary choice

Chapter 9's budget table asks for 500 kbit/s at an eighty per cent sample point
and 2 Mbit/s at seventy five. An 80 MHz kernel clock hits both exactly, with a
prescaler of one in each phase:

| Phase | tq a bit | seg1 | seg2 | Sample point |
|---|---|---|---|---|
| Nominal, 500 kbit/s | 160 | 127 | 32 | exactly 80 per cent |
| Data, 2 Mbit/s | 40 | 29 | 10 | exactly 75 per cent |

100 MHz does not: the data phase lands on 76 per cent, because 25 quanta cannot
be divided three quarters of the way along. 60 MHz lands on 76.7. The full table
is in [`doc/bit-timing.md`](doc/bit-timing.md), generated rather than typed.

## One reference, two implementations, one vector file

```
tools/gen_bt_vectors.py    the reference, and the generator
  -> test/vectors.json     every case and its expected answer
  -> test/vectors.h        the same, so the C test needs no JSON parser

src/bus/bittiming.{h,c}    the node's own copy, in C
test/test_bittiming.py     the reference against the vectors and the invariants
test/test_bittiming.c      the C against the same vectors
```

The C and the Python are never compared against each other. Both are compared
against the vector file, so when they disagree the output says which case and
which field rather than leaving somebody to guess which side moved.

`--check` regenerates in memory and compares, so a hand edit of either generated
file fails the build rather than surviving it.

One trap worth recording, because it would have produced exactly one wrong row
and fourteen right ones. Python rounds half to even and C rounds half away from
zero, and one design point lands exactly on a half: seventy five per cent of 30
quanta is 22.5, where Python would have chosen 22 and C 23. The decision is
integer on both sides now, and the only float is the sample point fraction the
caller passes in, converted once before anything is decided.

## Acceptance criteria, and which are covered

| Criterion | Covered by |
|---|---|
| Both phases computed from the kernel clock | `bt_compute`, both limit sets |
| Either phase refused when it cannot be solved exactly | 5 of 18 vectors, all checked to refuse |
| The design points hit their stated sample points exactly | `test_bittiming.py`, asserted, not eyeballed |
| A bit is the sync quantum plus the two segments | asserted in both tests |
| The result fits the registers that must hold it | `test_bittiming.py`, against the field widths |
| A hand edit of the vectors does not survive | `--check` |
| A solved timing packs into the register that must hold it | `bt_pack_nbtp` and `bt_pack_dbtp`, every solved vector |
| A packed word reads back as what went into it | `bt_unpack_nbtp` and `bt_unpack_dbtp`, six fields per vector |
| A timing too wide for its field is refused, not truncated | asserted in both tests, and watched failing with the guard removed |
| The configuration order is checked without hardware | `fdcan_plan`, 8 configurations, 2 of them refused |
| The order is checked for being right, not only unchanged | seven rules in `test_initplan.py`, each watched failing against agreeing vectors |
| A plan that outgrows its array refuses rather than overruns | `test_initplan.c`, asked for one step too few |
| Every write is read back, and a declined one is caught | `fdcan_run`, and the `test declines` scenario where only the read-back notices |
| Every wait is bounded, and a timeout names its step | `fdcan_run`, and the `cce reverts` scenario, which stops at the limit |
| Both executor rules are load bearing | three mutations, each removing one, each watched failing against agreeing vectors |
| The same arithmetic in C | `bittiming.c` and `test_bittiming.c`, compiled and run in CI |
| The message memory laid out rather than assumed | `msgram.c`, asserted at compile time and checked in both tests |
| The layout fits, and its sections tile with no hole or overlap | `test_msgram.py` and `test_msgram.c` |
| Every configured element has an address, and no two share memory | all 52 elements walked in the memory's own order, each beginning where the previous ended |
| An element of a section the layout left empty is refused | `rx_buffers` index 0, whose offset is the first transmit event, in both tests |
| An offset is never handed out as an address | the base subtracted back out on every resolved access, and a base of zero refused |
| The acknowledge index and the add request mask can never be confused | one rule says the two encodings produce the same number for no index, so a swap is always wrong rather than right by luck |
| Every status word a sixteen element queue can produce decodes exactly | 8704 words swept, accepted only where the full flag agrees with the fill level |
| Reading a full queue visits every element once | from all sixteen get indices, which is the wrap as a property rather than as one example |
| An index the protocol offers is one the message memory can address | the only rule spanning two modules, and the only thing that catches a wrap at the field width |
| A layout the part would refuse is refused here | 3 of the 4 layout cases, each for a different reason |
| The three frames step 4 sends are legal, and the rest are refused | `test_frame.py` and `test_frame.c` |
| A length the format cannot carry has no code | all 65 lengths, both formats |
| A length that has a code comes back as itself | the 16 round trips |
| A frame becomes the exact words the message memory holds | `test_element.py` and `test_element.c`, 23 frames, 15 built and 8 refused |
| The two identifier formats are distinguishable | the matched pair, `0x123` standard against `0x123` extended, whose first words differ |
| The payload is little endian within each word | the probe `11 22 33 44`, which must pack to `0x44332211` |
| The element and the layout agree on what a frame costs | 18 words either side, asserted across `element.h` and `msgram.h` |
| Sizing an element refuses exactly what building one refuses | both zero length cases, the legal one and the refused one, checked against `frame_ok` rather than against the vectors |
| The configuration walked through the real accessors | `test_fdcan_mmio.c`, the real plan and the real executor, with only the two bases pointed at arrays |
| A wrong base address is detected rather than configuring nothing | the control arm is a block of zeroes, and the plan must stop at `ENDN`, step 2 of 23 |
| The message memory clear can fail | a pattern written and read back before the clear, because writing zeroes and reading zeroes proves nothing |
| An access never leaves its own window | guard words beside both windows, as members of one struct so the adjacency is guaranteed |
| Every shipping translation unit compiles for the part | `make cross`, cortex-m7 hard float, the same warning set as the host build |
| The loopback itself and the first frame | **not here yet**, they need the board |
| An image of any kind | **not here yet**, and the four files missing are chapter 4's |

## The length code, which is the other silent one

Chapter 9 step 4 sends three frames to itself: classic, flexible-data without
the rate switch, and flexible-data with it. All three have to be built before
any can be sent, and the part of that provable on a host is the length code.

The controller carries a **four bit code, not a length**. Code 9 is twelve
bytes, and the top codes step 24, 32, 48, 64. Worse, the same code means
different things in the two formats: a classic frame has no length above eight
and reads every code above 8 as 8. A codec that gets this wrong does not fail
loudly, it moves the right bytes with the wrong count or the wrong bytes with
the right one, and the symptom appears in whatever reads the payload.

So `frame_code_for_length` returns a refusal rather than the nearest code.
Rounding up sends bytes the caller never wrote; rounding down drops the tail.
Both are silent, and nine bytes is not a flexible-data length at all.

The full table is in [`doc/frame-rules.md`](doc/frame-rules.md), generated
rather than typed.

## Reaching the registers, which is the first file below the board layer

**The accessor type is its own header, `src/bus/fdcan_io.h`, as of Friday
20 November 2026.** It carried the three function pointers and their struct out
of `planrun.h` unchanged, character for character, because a second module is
about to ask somebody else to read a register: the transfer path, which moves
one frame into or out of the message memory. A transfer does not run a plan, so
a transfer including the plan executor's header to learn what an accessor looks
like would be a dependency written the wrong way round and then excused in a
comment.

Nothing else moved, which is what makes the nine committed vector files a proof
of the move rather than a hope. Every suite still compares against the same
vectors and still passes.

`src/bsp/fdcan_mmio.c` points the three function pointers of
`src/bus/fdcan_io.h` at real memory. It is the first file in this volume that is allowed to name an address,
and it needs no vendor header: a read, a write and a clear are volatile accesses
at a base plus an offset, so including CMSIS would put a vendor dependency under
the one file permitted to have one and not requiring it.

**Two bases, not one.** The executor passes a register offset to read and write
and a message memory byte offset to clear. The register window is `0x4000A000`
for `0x400` bytes and the message memory is `0x4000AC00` for `0x2800`. An
implementation with one base clears the wrong memory and every access succeeds.
The two are `0x800` apart with another controller instance's window in between,
so an offset past `0x400` reaches FDCAN2 and the configuration takes, on the
wrong controller.

**The clear was the one step in the plan that could not fail, until Monday
9 November 2026.** `planrun.c` called `clear_ram` and recorded it as having
worked, unconditionally, where every other step is read back, because
`fdcan_clear_fn` returned void and a range check had nowhere to report to. A
refusal an implementation can detect and cannot report is a signature to change
rather than a case to work around, so the callback returns a `bool` now and the
executor stops on it with the verdict `clear-refused`.

**`fdcan_write_fn` still returns void, and that is the decision rather than the
leftover.** A refused write is already expressible: every write is read back, so
one that did not take is caught by the comparison that follows it. The clear had
no read-back and so no channel at all.

The clear still proves itself first: a pattern into the first and last word of
the range, read back, and only then the zeroing. Writing zeroes and reading
zeroes back is not evidence, because a wrong base does exactly that. The two
words carry different patterns so that a window which aliases fails the second
check. That probe is what gives the new return value something to say no about.

The sticky fault stays, because a `bool` says no and cannot say WHICH offset and
WHY. The executor names the step; `fdcan_mmio_fault` names the cause.

**The control arm is a block of zeroes.** That is what a wrong base looks like
from outside, and the plan must stop at step 2 of 23, the endianness register,
the only one in the sequence whose value the part supplies rather than the
software. The pair was run in the Python reference before the C test was written,
because a plain array is not a sufficient register model and assuming it was
would have produced a test that fails for the wrong reason.

**`make cross` compiles for the part and stops there.** There is no startup, no
linker script and no console in this volume, so there is no image to link. Those
four files are chapter 4's and its README now lists them. The honest claim for
this chapter's C is that it compiles for the processor it is meant for.

The whole account is in [`doc/board-access.md`](doc/board-access.md).

## The queues, and the two registers encoded in opposite ways

`msgaddr.c` turns an index into a place. `src/bus/fifo.c` is where the index
comes from, and where the write that releases or launches an element is
composed. Nothing in it touches a register: every function takes a status word
read elsewhere, which is what lets the whole protocol be checked here.

**The receive acknowledge register takes an index. The transmit add request
register takes a bit per buffer.** `RXF0A <- 3` releases through element 3;
`TXBAR <- 1 << 3` requests buffer 3. Writing `1 << 3` to the acknowledge
register releases through element 8 and loses five elements nobody read. Writing
`3` to the add request register requests buffers 0 and 1, one of which was never
filled. Both writes are accepted and neither errors, so one rule states that the
two encodings produce the same number for no index at all: a swap is always
wrong, never right by luck on the index somebody happened to test.

Three more that are just as quiet. An empty queue still reports a get index, and
reading there returns a frame already delivered. The indices wrap at the
configured size and not at the six bit width of the field, so a wrap at 64 in a
queue of 16 addresses memory the layout never created. And the message-lost flag
is the only trace a dropped frame leaves, and it is sticky.

One claim is still inferred: that a single acknowledge releases the whole run of
elements read rather than one element. The driver does it that way, which is
evidence about the driver and not a statement about the peripheral. Two frames
read, the second index acknowledged, and the fill level watched: if it falls by
one rather than two, this node leaks an element per batch. That run is listed
with the chapter's other open questions.

The protocol, the tables and what the mutations proved are in
[`doc/node-queues.md`](doc/node-queues.md).

## Where an element lives, and the empty section that collides

The layout gives each section an offset. Getting from there to one element is a
multiply and an add, and `src/bus/msgaddr.c` exists because that arithmetic
returns a plausible wrong answer three ways.

The one that is in this node rather than in a hypothetical one: the layout
configures **no dedicated receive buffers**, so that section's offset is 1792
and so is the transmit event section's. Ask for receive buffer 0 and the
multiply and add return 1792. Write there and the first transmit event is
overwritten; read there and an event comes back shaped like a frame. The
controller reports neither, and the symptom turns up wherever the event FIFO is
next read.

The other two: the sections do not share an element size, so index times the
wrong size lands partway through a neighbouring element; and an offset is not an
address, which the register fields already caught this chapter out on once.
Transmit buffer 0 is at offset `0x0740` and at address `0x4000B340`, and both
are reasonable looking numbers.

Mutation testing said something worth writing down. Removing the empty-section
refusal on its own did **not** turn the checks red: the span check caught it
instead, because the layout's count and the map's byte span are the same
arithmetic unless one of the two has drifted. Both guards had to go before the
rules objected, and then they named the colliding section rather than only the
offset. The full account is in
[`doc/message-memory.md`](doc/message-memory.md).

## The element, where the identifier format is not a function of the identifier

A length code is only half of building a frame. The other half is the shape the
message memory holds it in: **two header words then the payload**, four bytes to
a word, least significant byte first.

Identifier `0x123` sent as a standard frame and identifier `0x123` sent as an
extended frame are different frames, and a receiver filtering for one does not
see the other. The first draft of `tools/gen_element.py` chose the format from
the magnitude of the number. That made every small extended identifier
unreachable, and it did so without a symptom: the frames went out, they simply
were not the frames asked for. So the format is a parameter, a value that will
not fit the format asked for is refused rather than promoted, and the vectors
carry the matched pair whose first words have to differ.

Nine bytes has no code, so this end refuses it where the Raspberry Pi's
SocketCAN pads it to twelve with three zero bytes, which chapter 10 measured on
the real bus. Two ends of one bus with two policies. The difference is
deliberate at this end, because padding sends bytes the caller never wrote and a
receiver cannot tell those from data.

The layout is in [`doc/element.md`](doc/element.md), with all twenty-one frames
and both header words of each.

## The message memory, and the budget row it corrected

A controller whose message memory has not been laid out accepts every other
configuration, reports no error, and never transmits. It is the single most
common way this peripheral appears broken, so the layout is computed and
asserted rather than written down.

The sections do not share an element size, and that is where the chapter's
budget row went wrong. A standard filter is one word, an extended filter and a
transmit event are two, and a receive or transmit element carrying the full
sixty-four byte payload is eighteen: two of header and sixteen of data. The
chapter's own layout from step 3 therefore occupies **2432 bytes**, not the
"under 2 kB" its budget table claimed until Tuesday 6 October 2026. The sixteen
receive elements of the first queue are 1152 bytes on their own.

Nothing about the design was at fault. Every section is inside the counts the
part accepts, and 2432 of the 10240 bytes leaves 7808 free. The budget row was a
round number nobody had multiplied out, and `--audit-chapter` is gating now so
the two cannot drift apart again.

The element sizes and the element-count maxima are the silicon vendor's own, read
from the driver source rather than from a summary of it.


## One frame in, one frame out, and the order that cannot be read off a register map

`src/bus/txrx.c` is the tenth module and the last before a frame can move. It
performs a transfer and decides nothing: the index comes from `fifo.c`, the
address from `msgaddr.c`, the words from `element.c`, and the accesses go
through the three function pointers of `src/bus/fdcan_io.h`. What is written in
it is the SEQUENCE, which is the part no register map states.

**Three rules, and all three fail silently when broken.**

| Rule | What breaking it looks like |
| --- | --- |
| The acknowledge is written LAST, after the element has been read out | Perfect on a quiet bus, corrupted frames under load. `RXF0A` releases the element and the controller may overwrite it at once |
| The add request is written LAST, after every word | A send that reports success and transmits whatever the element held before |
| The request mask and the acknowledge index are COMPOSED FIRST, before anything is written | A refusal met halfway leaves a frame in the memory that will never be sent, or an element delivered and never released so the same frame arrives forever |

So the vectors are not return values. `tools/gen_txrx.py` records the ACCESS
LOG of every case, every read and write with its address and its value, and
`test/test_txrx.c` replays the same inputs into the same model and compares the
logs access by access. A mismatch names the access rather than the outcome,
because none of the three rules above changes an outcome.

**Twenty transfers, twelve sends and eight receives, fourteen of them refused,
and 134 accesses compared in order.** Eleven of the twelve refusals are reached
by a case. The twelfth, `encode`, is excused in writing inside the vectors: by
the time this module asks for a request mask, the status word has already been
checked against the register's own width, so the composer cannot refuse. The
check stays because it is the guard that catches the next person who moves the
composition earlier.

**The transmit words are read back and the receive words cannot be.** A send
wrote them, so it knows what they should be, and a mismatch is the sharpest
evidence available that the message memory is not where the layout says: a wrong
base reads back zeroes and an element size left at its eight byte reset value
reads back the wrong tail. Nothing says what a receive element should contain,
so what guards that direction is the parser and the order, not a comparison.

### Four things this module was wrong about first

Each was found by a check in this chapter rather than by reading the code again.

1. **The whole element is read, eighteen words, not the words the length code
   needs.** The header argued for a two stage read before the arithmetic was
   done: it saves fourteen reads of eighteen, which at 500 kbit/s is nanoseconds
   against a frame time of about 130 microseconds, and it costs a second place
   that knows where the length code sits in a header word. The full read is also
   never past the element, because eighteen words IS the element.

2. **There is no such thing as a length code that is not a length.** The header
   claimed the receive path was guarded by the parser refusing one. A classic
   frame clamps every code above 8 to 8 and the flexible-data format gives all
   sixteen a meaning, so the refusal the generator could actually reach is a
   REMOTE FRAME, which `elem_parse_rx` declines by its `RTR` bit. The generator
   reported the parse refusal as unreached, which is how this was found.

3. **A base that overflows one section need not overflow another.** The case
   proving a receive refuses an address that wraps used the base chosen for the
   transmit buffers, and reported `ok`: the receive FIFO starts at offset 64 and
   the transmit buffers at 1856. The reachability check could not see it,
   because the refusal was already reached by the send case. Every case now
   states the outcome it expects and the generator refuses when a case does not
   deliver it.

4. **A case can read zeroes and pass.** The receive from get index 5 placed its
   element at index 0, so it read eighteen zero words, and a zero header is a
   legal empty classic frame with identifier 0. Every outcome matched and every
   access was in order. The element is placed at the get index the status word
   reports now, and the test compares the frame that comes back against the
   frame that was put in.

### And the one property no vector can carry

`test/test_txrx.py` finishes by sending a frame into a model's message memory
and receiving it back out, eight times over four payloads in both identifier
formats. That is the loopback done on a host, and it is the only check in this
chapter that the two directions agree about an element: a send and a receive
that disagreed about where the payload starts would each pass their own vectors.

What it does not do is prove anything about silicon. It proves the two halves of
this file compose, which is a different and smaller claim than a frame going out
of a transmitter and coming back into a receiver.


## The experiment, which is the eleventh module and the first that can be wrong about a bench

`src/bus/loopback.c` brings the controller up, sends one frame to itself, and
proves the frame that came back is the frame that went out. It composes
`initplan.c`, `planrun.c` and `txrx.c` and adds three things none of them has:
an order, a bound, and a comparison.

**There is no image here and no console.** The whole experiment runs through
the three function pointers of `fdcan_io.h`, so it runs on a host against a
register model, and an image would be a thin shell that supplies real accessors
and prints. That split is the point: the part of a bench experiment that can be
wrong in an interesting way is its verdict, and the verdict is here where it can
be checked without a board.

**Why internal loopback.** `[vendor]` The transmitter is connected to the
receiver inside the peripheral and `CCCR.MON` stops it driving the pin, so no
transceiver, no termination, no cable and no second node are involved. That
separates "the controller works and my configuration of it is right" from "the
wire works", which is the distinction a bus bring-up usually fails to make,
because a silent bus looks the same either way. What it cannot establish is
anything about the transceiver, the cable, arbitration or a second node. A frame
that completes here has not been on a wire, and the module's name for its own
success is `ok` rather than anything about a bus.

### Three things the module refuses that a reading would not

**A frame that cannot fail.** An element in this layout is eighteen words, and
eighteen zero words parse as a perfectly legal classic frame of zero bytes with
identifier 0: no remote bit, a length code of 0, no flexible-data bit. So an
experiment that sends THAT frame reports success whether the controller looped
anything back or the message memory was simply never written. `lb_run` refuses
it before touching a register, and the refusal has its own reason,
`indistinguishable-frame`.

That is not a hypothetical. A vector case in `tools/gen_txrx.py` placed its
element at the wrong index on Sunday 29 November 2026, read eighteen zeroes and
reported success with every access in the right order, and it was found by
comparing the frame against the frame that was put in.

**A poll with no bound.** The frame does not arrive instantly: the controller
shifts it out and back in, which at 500 kbit/s is of the order of a hundred
microseconds. So the receive is polled, and `poll_limit` of 0 is REFUSED rather
than treated as unlimited, for the reason `planrun.h` gives about its own spin
limit. On a board with one serial port an unbounded poll prints nothing, which
is indistinguishable from a part that never started.

**A comparison that stops at the identifier and the bytes.** `lb_run` compares
seven fields and reports WHICH one disagreed, and the one that matters most is
the FORMAT. The model's `swap_format` mutation hands back the same identifier in
the other identifier format, which `element.h` explains are two different frames
on the wire. A comparison of numbers and payload alone calls that a success.

### Sixteen experiments, nine reasons, and a model that can lie

| Count | What |
| --- | --- |
| 16 | experiments in the vectors |
| 5 | complete a round trip |
| 11 | refused, and every one of the nine reasons is reached by a case |
| 0 | reasons excused as unreachable, unlike `txrx`'s twelfth |
| 4 | kinds of alteration the controller model performs, all four caught |

**The model behaves like a controller rather than like a register file.** It
synthesises both queue status words from its own state, takes the element the add
request names, waits a stated number of polls and delivers it into the receive
FIFO, advancing the fill level and the put index. Four scenarios make it hand
back something other than what it was given, and those four exist so the
comparison is exercised rather than assumed: a model that always returns the
frame intact lets every case pass whatever the comparison does.

**Four refusals cost no register access at all**, which the tests check in both
halves: `bad-args`, `indistinguishable-frame` and `plan` are decided from the
arguments, so the access log of such a failure is empty. A guard that reads a
register has already disturbed the configuration in the one case where the
configuration is what is in doubt.

And two counts are evidence on their own. `bringup stops at endn` takes exactly
**two** accesses, which is the plan reading `CREL` and then requiring `ENDN`, so
the bring-up stops at the first register whose value the part supplies rather
than the software. `nothing arrives` takes exactly the bound, not one more.

### The limit worth stating loudest, because it looks like success

**An internal loopback cannot see a wrong kernel clock.** The bit timing is a
DIVISION of the FDCAN kernel clock, and in internal loopback the transmitter and
the receiver are clocked from that same division. A kernel clock of half the
assumed frequency gives a bus at half the nominal bit rate and every frame still
comes back perfectly. The experiment passes and the node cannot talk to
anything.

That is the same shape as a serial loopback across one port's own transmit and
receive, which returns every byte at any baud for the same reason, and it is why
chapter 4's console was tested by LEGIBILITY on a terminal rather than by a
loopback.

`[measured]` It is not hypothetical on this part. Chapter 4's `addrmap` image
read `CDCCIP1R` entirely zero on Thursday 12 November 2026, so `FDCANSEL`
selects NO kernel clock at reset. An image using this module must select one and
read the selection back, and `cfg->kernel_hz` is what the caller BELIEVES that
selection yields. Nothing here can check that belief; a second node at the
nominal rate can, or an instrument on the pin.

**So the assumed clock travels inside the verdict.** `lb_t` carries
`kernel_hz`, copied out of the config before anything can refuse, which puts the
one number the verdict depends on and cannot check into the same struct a caller
prints from. Both test halves compare it on every case, refusals included. A
verdict of `ok` beside an unstated clock is the shape of a claim nobody can
check, and this is the mechanical form of refusing to make one.
