/* txrx.h: one frame into the message memory, or one frame out of it.
 *
 * Chapter 9 stage three, and the last file before a frame can move. The nine
 * modules before this one each decide a part of a transfer and none of them
 * performs one:
 *
 *     fifo.c      where the element is, from a status word
 *     msgaddr.c   what address that index is, in this layout
 *     element.c   what words a frame becomes, and what words become a frame
 *     fdcan_io.h  how to read and write one
 *
 * This file is the composition, and it is deliberately the only one that both
 * computes and accesses. Everything it decides, it decides by calling one of
 * the four above, so a mistake here is a mistake in the ORDER of a transfer
 * rather than in its arithmetic, and the order is the part that cannot be
 * checked by reading the register map.
 *
 * THIS FILE NAMES NO VENDOR HEADER AND MUST NOT, by chapter 4's rule. It
 * reaches the silicon through the three function pointers, so it compiles and
 * runs on a host against a register model, which is where its own refusals are
 * exercised. The four register offsets it needs are in initplan.h, which the
 * implementation includes and this header does not: the plan was the first
 * thing that needed the register map, so that is where it lives. The accessor
 * type was moved out of planrun.h on Friday 20 November 2026 because it
 * appears in a SIGNATURE here, and a public dependency is worth a file of its
 * own where an implementation detail is not.
 *
 * ================ THE ORDER, WHICH IS THE WHOLE POINT ================
 *
 * THE ACKNOWLEDGE COMES LAST, AFTER THE ELEMENT HAS BEEN READ OUT. Writing
 * RXF0A releases the element back to the controller, which is then free to
 * overwrite it with the next frame that arrives. A receive that acknowledges
 * first and reads afterwards works perfectly on a quiet bus and returns
 * corrupted frames on a busy one, which is the worst failure shape available:
 * it appears under load, in the field, and never on a bench with one node.
 *
 * THE WHOLE ELEMENT IS READ, AND THE PARSER SIZES THE FRAME. The elements in
 * this layout are eighteen words, two of header and sixteen of payload, so a
 * frame of eight bytes leaves fourteen words holding whatever the previous
 * occupant of that element left behind. Those words are read and handed to
 * elem_parse_rx anyway, which works the length out of the element's own length
 * code and never looks at them.
 *
 * The alternative was a two stage read, header first and payload sized from
 * it, and it was rejected after being written into this comment as though it
 * were obviously better. It saves fourteen register reads out of eighteen,
 * which at 500 kbit/s is nanoseconds against a frame time of about 130
 * microseconds. What it costs is a second place that knows where the length
 * code sits in the header word, and that knowledge belongs to element.c alone.
 * A stale copy of a bit position is a worse failure than fourteen reads.
 *
 * There is no hazard in reading the full eighteen: that is the element's own
 * size, so the read never leaves it, and the words past the frame reach a
 * parser that is already sizing from the length code.
 *
 * THE TWO WRITES ARE ENCODED IN OPPOSITE WAYS, which fifo.h states and which
 * is restated here because this is where the two writes actually happen:
 *
 *     RXF0A  <- an INDEX    releases through that element
 *     TXBAR  <- a BIT MASK  requests transmission of that buffer
 *
 * Both registers accept the other's encoding without complaint. The composers
 * in fifo.h carry the encoding in their names for that reason, and this file
 * calls them rather than shifting anything itself.
 *
 * ================ WHAT CAN BE VERIFIED AND WHAT CANNOT ================
 *
 * THE TRANSMIT WORDS ARE READ BACK. This file wrote them, so it knows what
 * they should be, and a mismatch is the sharpest evidence available that the
 * message memory is not where the layout says it is: a wrong base reads back
 * zeroes, and an element size left at its reset value of eight bytes puts the
 * next frame on top of this one and reads back the wrong tail.
 *
 * THE RECEIVE WORDS CANNOT BE. The controller wrote them and no second source
 * says what they should contain, so there is nothing to compare against. What
 * guards the receive path instead is elem_parse_rx refusing a length code that
 * is not a length, and the word count being checked against what the element
 * needs rather than against what the caller happened to pass. A receive that
 * returns a frame is a frame the length code agreed with; it is not a frame
 * proved to be the one that was sent. Only a loopback, where this file sends
 * and then receives, can say that, and the comparison belongs to the caller.
 */
#ifndef JOINT_TXRX_H
#define JOINT_TXRX_H

#include <stdbool.h>
#include <stdint.h>

#include "fdcan_io.h"
#include "frame.h"
#include "msgaddr.h"
#include "msgram.h"

/* Why a transfer failed, as a short stable token rather than a sentence, so a
 * console line can be grepped and a test can assert on it.
 *
 * ELEVEN OF THE TWELVE ARE REACHED BY A VECTOR, and the generator refuses to
 * emit vectors unless each one either is reached or carries a written reason it
 * cannot be. The twelfth is TXRX_ENCODE, and the reason is worth reading
 * because it is a property of the order rather than of the composers: by the
 * time this file asks fifo.c for a request mask or an acknowledge index, the
 * inputs that would make either refuse have already been excluded. A transmit
 * index came from a status word that fifo_tx_parse checked against the
 * register's own width, and an acknowledge of one element follows an
 * fifo_rx_at that already proved the fill level is at least one.
 *
 * So the check stays and is unreachable on purpose. It is the guard that
 * catches the next person who moves the composition earlier or drops the
 * parse, which is exactly the change that would make it reachable. A refusal
 * no current path reaches is a claim worth keeping only when the reason is
 * written down; this is the written reason. */
typedef enum {
    TXRX_OK = 0,
    TXRX_BAD_ARGS,        /* a null pointer, or an io missing a callback */
    TXRX_LAYOUT,          /* the layout does not compute, so no address does */
    /* The status word and the layout disagree about the size of the queue,
     * which is a different fault from a queue that is merely full and is the
     * one worth separating: it means the controller was configured from a
     * layout other than this one, and the next element this file would touch
     * is in another section's memory. */
    TXRX_STATUS,
    TXRX_QUEUE_FULL,      /* no free transmit element; nothing was written */
    TXRX_QUEUE_EMPTY,     /* nothing waiting to receive; nothing was read */
    TXRX_ADDRESS,         /* the index is not an address in this layout */
    TXRX_FRAME,           /* the frame itself is not one this format allows */
    TXRX_TOO_BIG,         /* a legal frame that will not fit the element */
    TXRX_READ_BACK,       /* a transmit word did not read back */
    TXRX_PARSE,           /* the receive element's length code is not a length */
    TXRX_ENCODE,          /* the index has no request mask or acknowledge index */
    TXRX_WHY_COUNT
} txrx_why_t;

/* What happened, whether it worked or not.
 *
 * The address and the index are reported on failure as well as on success,
 * because the two questions a reader asks about a transfer that did not happen
 * are WHICH element and WHERE, and a refusal that answers neither sends them
 * back to the layout arithmetic with nothing to go on. Zero means not reached:
 * a queue-full refusal has no index because none was chosen.
 */
typedef struct {
    uint32_t    index;        /* the element, 0 when none was chosen */
    uint32_t    address;      /* its absolute address, 0 when none computed */
    uint32_t    words;        /* words moved, which is 0 on every refusal */
    uint32_t    status;       /* the queue status word this decision came from */
    uint32_t    wrote;        /* on READ_BACK, what was written */
    uint32_t    read_back;    /* on READ_BACK, what came back */
    /* On READ_BACK, WHICH word of the element disagreed, counting from 0.
     * It is its own field rather than `address` being repurposed, because a
     * field that means the element on eleven paths and one word of it on the
     * twelfth is the kind of overloading this chapter spends its length
     * avoiding. The failing word's address is `address + 4 * word`, and which
     * word it is carries information on its own: word 0 or 1 disagreeing is a
     * header that did not take, and a disagreement that starts partway through
     * the payload is an element size smaller than the layout assumes. */
    uint32_t    word;
    txrx_why_t  why;
    bool        ok;
} txrx_t;

/* The token. Never NULL and never empty, so a console line always says
 * something. */
const char *txrx_reason(txrx_why_t why);

/* Put one frame in a transmit element and request its transmission.
 *
 * `extended` chooses the identifier format and is not deduced from the
 * identifier's magnitude, for the reason element.h gives: the same number sent
 * standard and sent extended are different frames on the wire.
 *
 * `marker` is echoed in the transmit event, 0 to 255.
 *
 * True only when every word was written, read back and matched, and the add
 * request was composed and written. On false, nothing is left half done that
 * this file could undo: a refusal after the words and before the request
 * leaves the element holding a frame that will never be transmitted, which is
 * why the index is reported rather than cleared.
 */
bool txrx_send(const msgram_layout_t *lay, const msgram_map_t *map,
               const fdcan_io_t *io, uint32_t ram_base,
               const frame_t *f, bool extended, uint32_t marker,
               txrx_t *out);

/* Take the oldest waiting frame out of receive FIFO 0 and acknowledge it.
 *
 * `extended` may be NULL, and a caller that passes NULL cannot tell a standard
 * frame from an extended one carrying the same identifier.
 *
 * True only when an element was waiting, parsed, and was acknowledged. THE
 * ACKNOWLEDGE IS NOT WRITTEN ON ANY FAILURE, including a parse failure: an
 * element whose length code is not a length is evidence worth leaving in place
 * for a reader to go and look at, and releasing it destroys that evidence
 * while leaving the fault to recur on the next frame.
 */
bool txrx_receive(const msgram_layout_t *lay, const msgram_map_t *map,
                  const fdcan_io_t *io, uint32_t ram_base,
                  frame_t *f, bool *extended, txrx_t *out);

#endif /* JOINT_TXRX_H */
