/* loopback.h: bring the controller up, send one frame to itself, and prove the
 * frame that came back is the frame that went out.
 *
 * Chapter 9 stage four. The chapter's own prose has named this file as missing
 * since it was written, and the reason it could be written now is that the
 * three pieces it composes all exist: `initplan.c` says what to configure and
 * in what order, `planrun.c` walks that, and `txrx.c` moves one frame each way.
 *
 * THERE IS NO IMAGE HERE AND NO CONSOLE. This file performs the whole
 * experiment through the three function pointers of `fdcan_io.h`, so it runs on
 * a host against a register model, and an image is a thin shell that supplies
 * real accessors and prints. That split is deliberate: the part of a bench
 * experiment that can be wrong in an interesting way is its ORDER and its
 * VERDICT, and both are here where they can be checked without a board.
 *
 * THIS FILE NAMES NO VENDOR HEADER AND MUST NOT, by chapter 4's rule.
 *
 * ================ WHY AN INTERNAL LOOPBACK AT ALL ================
 *
 * `[vendor]` In internal loopback the transmitter is connected to the receiver
 * inside the peripheral, and CCCR.MON stops the transmitter driving the pin. So
 * no transceiver, no termination, no cable and no second node are involved, and
 * that is the point: it separates "the controller works and my configuration of
 * it is right" from "the wire works". Those two are the questions a bus
 * bring-up usually fails to tell apart, because a silent bus looks the same
 * either way.
 *
 * What it therefore CANNOT establish: anything about the transceiver, the
 * termination, the cable, arbitration, or a second node. A frame that completes
 * here has not been on a wire. The chapter says so, and this file's name for
 * its own success is `ok`, not `the bus works`.
 *
 * AND IT CANNOT SEE A WRONG KERNEL CLOCK, which is the limit worth stating
 * loudest because it is the one that looks like success. The bit timing this
 * module configures is a DIVISION of the FDCAN kernel clock, and in internal
 * loopback the transmitter and the receiver are clocked from that same
 * division. So a kernel clock of half the assumed frequency gives a bus running
 * at half the nominal bit rate, and every frame still comes back perfectly. The
 * experiment passes and the node cannot talk to anything.
 *
 * This is the same shape as a serial loopback across one port's own transmit
 * and receive, which returns every byte at any baud for exactly the same
 * reason, and it is why chapter 4's console was tested by LEGIBILITY on a
 * terminal rather than by a loopback.
 *
 * `[measured]` It is not hypothetical here. Chapter 4's addrmap image read
 * `CDCCIP1R` entirely zero on Thursday 12 November 2026, so `FDCANSEL` selects
 * NO kernel clock at reset. An image using this module must therefore select
 * one and read the selection back, and `cfg->kernel_hz` is what the caller
 * BELIEVES that selection yields. Nothing this module does can check that
 * belief. What can: a second node at the nominal rate, or an instrument on the
 * pin.
 *
 * So a report from this module is honest only if it prints the assumed kernel
 * clock beside the solved timing, the way chapter 4's console prints the clock
 * it assumed. A verdict of `ok` beside an unstated clock is the shape of a
 * claim nobody can check.
 *
 * ================ THE FRAME HAS TO BE ABLE TO FAIL ================
 *
 * A LOOPBACK THAT SENDS AN EMPTY FRAME WITH IDENTIFIER ZERO PROVES NOTHING,
 * and this file refuses one. An element in this layout is eighteen words, and
 * eighteen zero words parse as a perfectly legal classic frame of zero bytes
 * with identifier 0: no remote bit, a length code of 0, no flexible-data bit.
 *
 * So an experiment that sends that frame succeeds whether the controller looped
 * anything back or the message memory was simply never written. The mistake is
 * not hypothetical: a vector case in `tools/gen_txrx.py` placed its element at
 * the wrong index on Sunday 29 November 2026, read eighteen zeroes, and
 * reported success with every access in the right order. It was found by
 * comparing the frame against the frame that was put in, which is the check
 * this file is built around.
 *
 * `lb_run` therefore refuses a frame that cannot tell those two apart, before
 * it touches a register. A caller who wants an empty frame tested can send one
 * with a non-zero identifier.
 *
 * ================ AND THE WAIT HAS TO BE BOUNDED ================
 *
 * The frame does not arrive instantly: the controller has to shift it out and
 * back in, which at 500 kbit/s is of the order of a hundred microseconds for a
 * short frame. So the receive is polled.
 *
 * `poll_limit` of 0 is REFUSED rather than treated as unlimited, for the reason
 * planrun.h gives about its own spin limit: a bound of none is the bug the
 * bound exists to prevent, and on a board with one serial port an unbounded
 * poll produces a blank console, which is indistinguishable from a part that
 * never started. A loopback that never completes must say so in a line.
 */
#ifndef JOINT_LOOPBACK_H
#define JOINT_LOOPBACK_H

#include <stdbool.h>
#include <stdint.h>

#include "fdcan_io.h"
#include "frame.h"
#include "initplan.h"
#include "msgram.h"
#include "planrun.h"
#include "txrx.h"

/* Why the experiment did not conclude, as a short stable token so a console
 * line can be grepped and a test can assert on it. */
typedef enum {
    LB_OK = 0,
    LB_BAD_ARGS,      /* a null pointer, an unusable io, or poll_limit of 0 */
    /* The frame cannot distinguish a loopback from an unwritten element: the
     * identifier is 0 and the payload is empty, which is what eighteen zero
     * words parse as. Refused before any register is touched. */
    LB_INDISTINGUISHABLE,
    LB_PLAN,          /* the configuration could not be built from the config */
    LB_BRINGUP,       /* the executor stopped; `run` names the step */
    LB_SEND,          /* the send refused; `sent` says why */
    LB_NOTHING,       /* the poll limit ran out with the queue still empty */
    LB_RECEIVE,       /* something arrived and the receive refused it */
    LB_MISMATCH,      /* a frame came back and it is not the one sent */
    LB_WHY_COUNT
} lb_why_t;

/* Which field disagreed, when `why` is LB_MISMATCH. Reported separately from
 * the frames themselves because the field is the diagnosis: a payload that
 * changed is a memory or element-size fault, while a FORMAT that changed is a
 * different frame with the same number, which element.h explains and which
 * reads as success to anybody comparing only identifiers and bytes. */
typedef enum {
    LB_FIELD_NONE = 0,
    LB_FIELD_ID,
    LB_FIELD_FORMAT,   /* standard against extended */
    LB_FIELD_LENGTH,
    LB_FIELD_PAYLOAD,
    LB_FIELD_FD,       /* classic against flexible-data */
    LB_FIELD_BRS,
    LB_FIELD_COUNT
} lb_field_t;

typedef struct {
    /* THE ASSUMED KERNEL CLOCK, copied out of the config so that it sits in
     * the same struct as the verdict. A caller printing a result therefore has
     * the one number the verdict depends on and cannot check, in its hand,
     * without going back for it. The same reason chapter 4's console report
     * carries the clock it assumed. */
    uint32_t    kernel_hz;

    /* The bring-up, in full, because a loopback that fails at step 11 of 24 is
     * a configuration report rather than a bus report, and the step's own name
     * is what a reader can act on. */
    fdcan_run_t run;
    uint32_t    steps;        /* how long the plan was */
    bt_t        timing;       /* what the bit timing solved to */

    txrx_t      sent;         /* the send's own result */
    txrx_t      got;          /* the receive's own result */
    uint32_t    polls;        /* how many times the receive was attempted */

    frame_t     back;         /* what came back, when anything did */
    bool        back_extended;
    lb_field_t  field;        /* which field disagreed, on LB_MISMATCH */

    lb_why_t    why;
    bool        ok;
} lb_t;

/* The tokens. Never NULL and never empty. */
const char *lb_reason(lb_why_t why);
const char *lb_field_name(lb_field_t field);

/* Whether this frame could tell a loopback from an unwritten element. False
 * for the all-zero frame and true for everything else, exposed so that a
 * caller choosing a frame can ask before building an image around it. */
bool lb_frame_distinguishes(const frame_t *f, bool extended);

/* Run the experiment.
 *
 * `cfg` must select one of the loopback modes; this file does NOT override the
 * mode, because a caller who asked for FDCAN_MODE_NORMAL and silently got a
 * loopback would be told the bus works when nothing left the peripheral. A
 * normal-mode config is accepted and will simply report LB_NOTHING on a bench
 * with no second node, which is the honest outcome rather than a corrected one.
 *
 * True only when a frame came back and every field of it matches the frame that
 * went out, including the identifier format.
 */
bool lb_run(const fdcan_config_t *cfg, const msgram_layout_t *lay,
            const msgram_map_t *map, const fdcan_io_t *io, uint32_t ram_base,
            const frame_t *f, bool extended, uint32_t marker,
            uint32_t poll_limit, lb_t *out);

#endif /* JOINT_LOOPBACK_H */
