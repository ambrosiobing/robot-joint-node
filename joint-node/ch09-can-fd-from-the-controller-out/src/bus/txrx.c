/* txrx.c: the composition. See txrx.h for the order and why it is the order.
 *
 * Every decision in this file is made by calling fifo.c, msgaddr.c or
 * element.c. What is written here is the SEQUENCE, and the three rules the
 * sequence obeys are in the header: the acknowledge comes last, the transmit
 * words are read back, the receive words cannot be.
 *
 * initplan.h is included for four register offsets and nothing else. The plan
 * was the first thing in this chapter that needed the register map, so the map
 * lives there; a transfer needing four of its entries does not make the map
 * the plan's any less, and copying four numbers into this file to avoid the
 * include would be the worse of the two.
 */
#include "txrx.h"

#include "element.h"
#include "fifo.h"
#include "initplan.h"

/* The element in this chapter's layout: two header words and sixteen of
 * payload. Derived from the layout's own constant rather than typed, because
 * eighteen appears in msgram.h as an arithmetic fact and a second copy of it
 * here would be a number to keep in step by hand. */
#define TXRX_ELEM_WORDS (MSGRAM_FRAME_BYTES / MSGRAM_WORD)

/* Record the refusal and return false, in one place so that `words` is zeroed
 * on every path out. A refusal that leaves a word count behind reads as a
 * partial transfer, and there is no such thing here: either every word moved
 * or the caller must treat none of them as having moved. */
static bool refuse(txrx_t *out, txrx_why_t why)
{
    out->why = why;
    out->ok = false;
    out->words = 0u;
    return false;
}

static void clear(txrx_t *out)
{
    out->index = 0u;
    out->address = 0u;
    out->words = 0u;
    out->status = 0u;
    out->wrote = 0u;
    out->read_back = 0u;
    out->word = 0u;
    out->why = TXRX_OK;
    out->ok = false;
}

const char *txrx_reason(txrx_why_t why)
{
    switch (why) {
    case TXRX_OK:          return "ok";
    case TXRX_BAD_ARGS:    return "bad-args";
    case TXRX_LAYOUT:      return "layout";
    case TXRX_STATUS:      return "status-disagrees";
    case TXRX_QUEUE_FULL:  return "queue-full";
    case TXRX_QUEUE_EMPTY: return "queue-empty";
    case TXRX_ADDRESS:     return "address";
    case TXRX_FRAME:       return "frame";
    case TXRX_TOO_BIG:     return "too-big";
    case TXRX_READ_BACK:   return "read-back";
    case TXRX_PARSE:       return "parse";
    case TXRX_ENCODE:      return "encode";
    case TXRX_WHY_COUNT:
    default:               return "unknown";
    }
}

/* Whether the io is usable at all. The clear callback is NOT required: a
 * transfer never clears a range, and demanding one would refuse a caller that
 * has brought up the controller already and only wants to move frames. */
static bool io_usable(const fdcan_io_t *io)
{
    return io != 0 && io->read != 0 && io->write != 0;
}

bool txrx_send(const msgram_layout_t *lay, const msgram_map_t *map,
               const fdcan_io_t *io, uint32_t ram_base,
               const frame_t *f, bool extended, uint32_t marker,
               txrx_t *out)
{
    uint32_t words[TXRX_ELEM_WORDS];
    uint32_t built;
    uint32_t configured;
    uint32_t status;
    uint32_t index = 0u;
    uint32_t addr = 0u;
    uint32_t mask = 0u;
    fifo_tx_t st;

    if (out == 0) {
        return false;
    }
    clear(out);

    if (lay == 0 || map == 0 || f == 0 || !io_usable(io)) {
        return refuse(out, TXRX_BAD_ARGS);
    }

    /* THE FRAME IS CHECKED BEFORE THE BUS IS TOUCHED. A frame this format does
     * not allow is a refusal that needs no register read to reach, and taking
     * one anyway would put a read in the log of a transfer that never had a
     * chance of happening. The access log is evidence, so it should not carry
     * accesses that prove nothing. */
    if (!frame_ok(f)) {
        return refuse(out, TXRX_FRAME);
    }
    built = elem_build_tx(f, extended, marker, false, words, TXRX_ELEM_WORDS);
    if (built == 0u) {
        /* frame_ok passed, so what elem_build_tx refused is the marker, the
         * format against the identifier, or the buffer. All three are the
         * caller asking for something this element cannot carry. */
        return refuse(out, TXRX_TOO_BIG);
    }

    configured = msgaddr_count(lay, MSGRAM_SEC_TX_BUFFERS);
    if (configured == 0u) {
        return refuse(out, TXRX_LAYOUT);
    }

    status = io->read(io->ctx, FDCAN_TXFQS);
    out->status = status;
    if (!fifo_tx_parse(status, configured, &st)) {
        return refuse(out, TXRX_STATUS);
    }
    if (!fifo_tx_put(&st, &index)) {
        return refuse(out, TXRX_QUEUE_FULL);
    }
    out->index = index;

    if (!msgaddr_address(lay, map, MSGRAM_SEC_TX_BUFFERS, index, ram_base,
                         &addr)) {
        return refuse(out, TXRX_ADDRESS);
    }
    out->address = addr;

    /* THE REQUEST MASK IS COMPOSED BEFORE THE WORDS ARE WRITTEN, and that
     * ordering is deliberate. An index with no mask is a refusal, and meeting
     * it after the element has been filled leaves a frame in the message
     * memory that will never be transmitted and that nothing will clean up.
     * Composing first means the only failure that can leave the element dirty
     * is a read-back mismatch, which is a fault about the memory itself. */
    if (!fifo_tx_request_mask(index, configured, &mask)) {
        return refuse(out, TXRX_ENCODE);
    }

    for (uint32_t i = 0u; i < built; i++) {
        const uint32_t at = addr + (i * MSGRAM_WORD);
        uint32_t got;

        io->write(io->ctx, at, words[i]);
        got = io->read(io->ctx, at);
        if (got != words[i]) {
            out->wrote = words[i];
            out->read_back = got;
            out->word = i;   /* `address` stays the element's; see txrx.h */
            return refuse(out, TXRX_READ_BACK);
        }
    }

    /* And only now the launch. */
    io->write(io->ctx, FDCAN_TXBAR, mask);

    out->words = built;
    out->why = TXRX_OK;
    out->ok = true;
    return true;
}

bool txrx_receive(const msgram_layout_t *lay, const msgram_map_t *map,
                  const fdcan_io_t *io, uint32_t ram_base,
                  frame_t *f, bool *extended, txrx_t *out)
{
    uint32_t words[TXRX_ELEM_WORDS];
    uint32_t configured;
    uint32_t status;
    uint32_t index = 0u;
    uint32_t addr = 0u;
    uint32_t ack = 0u;
    fifo_rx_t st;

    if (out == 0) {
        return false;
    }
    clear(out);

    if (lay == 0 || map == 0 || f == 0 || !io_usable(io)) {
        return refuse(out, TXRX_BAD_ARGS);
    }

    configured = msgaddr_count(lay, MSGRAM_SEC_RX_FIFO0);
    if (configured == 0u) {
        return refuse(out, TXRX_LAYOUT);
    }

    status = io->read(io->ctx, FDCAN_RXF0S);
    out->status = status;
    if (!fifo_rx_parse(status, configured, &st)) {
        return refuse(out, TXRX_STATUS);
    }

    /* fifo_rx_at refuses n at or past the fill level, so an empty queue is
     * refused here rather than handing back the get index of an element that
     * was already released. That is the one refusal in this file that an
     * ordinary polling caller will meet constantly and that is not a fault:
     * nothing has arrived yet. */
    if (!fifo_rx_at(&st, configured, 0u, &index)) {
        return refuse(out, TXRX_QUEUE_EMPTY);
    }
    out->index = index;

    if (!msgaddr_address(lay, map, MSGRAM_SEC_RX_FIFO0, index, ram_base,
                         &addr)) {
        return refuse(out, TXRX_ADDRESS);
    }
    out->address = addr;

    /* THE ACKNOWLEDGE INDEX IS COMPOSED BEFORE THE READ, for the same reason
     * the request mask is: a refusal met after the element has been read would
     * leave the frame delivered to the caller and the element never released,
     * so the same frame arrives again on the next call and the queue never
     * drains. Composing first turns that into a refusal that delivers
     * nothing. */
    if (!fifo_rx_ack_index(&st, configured, 1u, &ack)) {
        return refuse(out, TXRX_ENCODE);
    }

    for (uint32_t i = 0u; i < TXRX_ELEM_WORDS; i++) {
        words[i] = io->read(io->ctx, addr + (i * MSGRAM_WORD));
    }

    if (!elem_parse_rx(words, TXRX_ELEM_WORDS, f, extended, 0, 0)) {
        /* NOT ACKNOWLEDGED. The element stays where it is, which is what makes
         * it something a reader can go and look at with a debugger or a second
         * image. Releasing it would destroy the only evidence and leave the
         * fault to recur on the next frame. */
        return refuse(out, TXRX_PARSE);
    }

    /* THE ACKNOWLEDGE, LAST. Everything above has already been read out of the
     * element, so the controller is free to overwrite it from here. */
    io->write(io->ctx, FDCAN_RXF0A, ack);

    out->words = TXRX_ELEM_WORDS;
    out->why = TXRX_OK;
    out->ok = true;
    return true;
}
