/* test_txrx.c: the shipping transfer path, against the generator's vectors.
 *
 *     make ctest
 *
 * The Python reference in tools/gen_txrx.py and this file answer the same
 * twenty questions, and the comparison is the ACCESS LOG rather than the
 * return value. Every rule txrx.c obeys is a rule about the order of accesses
 * and none of them changes what it returns: a receive that acknowledges before
 * reading hands back the same frame, and a send that launches before writing
 * the words still reports success.
 *
 * So each case replays its own inputs into a model of the registers and the
 * message memory, and every read and write is recorded with its address and
 * its value. A mismatch names the access.
 *
 * THE MODEL IS THE ONE THE GENERATOR SPECIFIES, not one that behaves
 * similarly: registers read what was written, the two status registers are
 * read-only, and at most one named address refuses a write by storing the
 * complement of it, which is what a wrong element size or a wrong base looks
 * like from here.
 */
#include <stdio.h>
#include <string.h>

#include "frame.h"
#include "initplan.h"
#include "msgram.h"
#include "txrx.h"
#include "vectors_txrx.h"

/* Registers live below 0x400 on this peripheral; the message memory is a
 * window at the base the vectors name. 768 words is more than the chapter's
 * layout needs, which is 608. */
#define REG_WORDS 256u
#define RAM_WORDS 768u

typedef struct {
    uint32_t        reg[REG_WORDS];
    uint32_t        ram[RAM_WORDS];
    uint32_t        ram_base;
    uint32_t        corrupt_at;
    txrx_v_access_t log[TXRX_V_LOG_MAX];
    uint32_t        n;
    bool            overflow;
} model_t;

static int failures;

static void fail(const char *name, const char *what)
{
    printf("  FAIL %s: %s\n", name, what);
    failures++;
}

static void note(model_t *m, uint8_t kind, uint32_t at, uint32_t value)
{
    if (m->n >= TXRX_V_LOG_MAX) {
        m->overflow = true;
        return;
    }
    m->log[m->n].kind = kind;
    m->log[m->n].at = at;
    m->log[m->n].value = value;
    m->n++;
}

static bool in_ram(const model_t *m, uint32_t at, uint32_t *index)
{
    if (at < m->ram_base) {
        return false;
    }
    const uint32_t off = (at - m->ram_base) / 4u;
    if (off >= RAM_WORDS) {
        return false;
    }
    *index = off;
    return true;
}

static uint32_t model_read(void *ctx, uint32_t at)
{
    model_t *m = (model_t *) ctx;
    uint32_t idx;
    uint32_t v = 0u;

    if (at / 4u < REG_WORDS && at < 0x400u) {
        v = m->reg[at / 4u];
    } else if (in_ram(m, at, &idx)) {
        v = m->ram[idx];
    }
    note(m, 0u, at, v);
    return v;
}

static void model_write(void *ctx, uint32_t at, uint32_t value)
{
    model_t *m = (model_t *) ctx;
    uint32_t idx;

    note(m, 1u, at, value);

    /* The two status registers are read-only on the part. A model that
     * accepted a write to one would hide a sequence writing to the wrong
     * offset, which is the mistake the register map is one typo away from. */
    if (at == FDCAN_TXFQS || at == FDCAN_RXF0S) {
        return;
    }
    if (at / 4u < REG_WORDS && at < 0x400u) {
        m->reg[at / 4u] = value;
        return;
    }
    if (in_ram(m, at, &idx)) {
        /* THE ONE WORD THAT REFUSES, named by the vector rather than derived
         * from an alignment here. */
        m->ram[idx] = (m->corrupt_at != 0u && at == m->corrupt_at)
                      ? (value ^ 0xFFFFFFFFu) : value;
    }
}

static void model_init(model_t *m, const txrx_v_asked_t *a, bool receiving)
{
    memset(m, 0, sizeof *m);
    m->ram_base = TXRX_V_RAM_BASE;
    m->corrupt_at = a->corrupt_at;
    m->reg[(receiving ? FDCAN_RXF0S : FDCAN_TXFQS) / 4u] = a->status;
}

static void layout_from(const txrx_v_layout_t *v, msgram_layout_t *out)
{
    out->std_filters = v->std_filters;
    out->ext_filters = v->ext_filters;
    out->rx_fifo0 = v->rx_fifo0;
    out->rx_fifo1 = v->rx_fifo1;
    out->rx_buffers = v->rx_buffers;
    out->tx_event = v->tx_event;
    out->tx_buffers = v->tx_buffers;
}

/* Compare one result and one log against the vector, and say which access
 * disagreed rather than that something did. */
static void compare(const txrx_v_case_t *c, const model_t *m,
                    const txrx_t *got, bool returned)
{
    char buf[192];

    if (returned != c->ok) {
        snprintf(buf, sizeof buf, "returned %s and the vector says %s",
                 returned ? "true" : "false", c->ok ? "true" : "false");
        fail(c->name, buf);
    }
    if (strcmp(txrx_reason(got->why), c->why) != 0) {
        snprintf(buf, sizeof buf, "reason %s and the vector says %s",
                 txrx_reason(got->why), c->why);
        fail(c->name, buf);
    }
    if (got->index != c->index) {
        snprintf(buf, sizeof buf, "index %u and the vector says %u",
                 (unsigned) got->index, (unsigned) c->index);
        fail(c->name, buf);
    }
    if (got->address != c->address) {
        snprintf(buf, sizeof buf, "address 0x%08X and the vector says 0x%08X",
                 (unsigned) got->address, (unsigned) c->address);
        fail(c->name, buf);
    }
    if (got->words != c->words) {
        snprintf(buf, sizeof buf, "%u words and the vector says %u",
                 (unsigned) got->words, (unsigned) c->words);
        fail(c->name, buf);
    }
    if (got->status != c->status) {
        snprintf(buf, sizeof buf, "status 0x%08X and the vector says 0x%08X",
                 (unsigned) got->status, (unsigned) c->status);
        fail(c->name, buf);
    }
    if (got->wrote != c->wrote || got->read_back != c->read_back
        || got->word != c->word) {
        snprintf(buf, sizeof buf,
                 "read-back detail word %u wrote 0x%08X back 0x%08X, and the "
                 "vector says word %u wrote 0x%08X back 0x%08X",
                 (unsigned) got->word, (unsigned) got->wrote,
                 (unsigned) got->read_back, (unsigned) c->word,
                 (unsigned) c->wrote, (unsigned) c->read_back);
        fail(c->name, buf);
    }

    if (m->overflow) {
        fail(c->name, "the access log overflowed, so the comparison below is "
                      "against a prefix and proves nothing");
        return;
    }
    if (m->n != c->log_len) {
        snprintf(buf, sizeof buf, "%u accesses and the vector says %u",
                 (unsigned) m->n, (unsigned) c->log_len);
        fail(c->name, buf);
        return;
    }
    for (uint32_t i = 0u; i < m->n; i++) {
        const txrx_v_access_t *a = &m->log[i];
        const txrx_v_access_t *w = &c->log[i];
        if (a->kind == w->kind && a->at == w->at && a->value == w->value) {
            continue;
        }
        snprintf(buf, sizeof buf,
                 "access %u is a %s of 0x%08X = 0x%08X, and the vector says a "
                 "%s of 0x%08X = 0x%08X",
                 (unsigned) i, a->kind ? "write" : "read",
                 (unsigned) a->at, (unsigned) a->value,
                 w->kind ? "write" : "read",
                 (unsigned) w->at, (unsigned) w->value);
        fail(c->name, buf);
        return;
    }
}

int main(void)
{
    uint32_t sends = 0u;
    uint32_t refusals = 0u;
    uint32_t accesses = 0u;

    /* THE ENUM AGAINST THE GENERATOR'S LIST, by position. Two copies of an
     * ordered list of names is exactly the drift the vectors exist to catch,
     * and this is the one place the C can be compared against the Python
     * without running anything. */
    if ((sizeof txrx_v_whys / sizeof txrx_v_whys[0]) != (size_t) TXRX_WHY_COUNT) {
        printf("  FAIL the generator declares %u reasons and the enum has %u\n",
               (unsigned) (sizeof txrx_v_whys / sizeof txrx_v_whys[0]),
               (unsigned) TXRX_WHY_COUNT);
        failures++;
    } else {
        for (uint32_t i = 0u; i < (uint32_t) TXRX_WHY_COUNT; i++) {
            if (strcmp(txrx_reason((txrx_why_t) i), txrx_v_whys[i]) != 0) {
                printf("  FAIL reason %u is %s here and %s in the vectors\n",
                       (unsigned) i, txrx_reason((txrx_why_t) i),
                       txrx_v_whys[i]);
                failures++;
            }
        }
    }

    /* And the element size the vectors assume is the one txrx.c compiled
     * against, which a header constant cannot be trusted to keep in step. */
    if (TXRX_V_ELEM_WORDS != MSGRAM_FRAME_BYTES / MSGRAM_WORD) {
        printf("  FAIL the vectors assume %u word elements and the layout "
               "says %u\n", (unsigned) TXRX_V_ELEM_WORDS,
               (unsigned) (MSGRAM_FRAME_BYTES / MSGRAM_WORD));
        failures++;
    }

    for (uint32_t i = 0u; i < TXRX_V_CASES; i++) {
        const txrx_v_case_t *c = &txrx_v_cases[i];
        const txrx_v_asked_t *a = &c->asked;
        const bool receiving = (c->kind == 1u);
        msgram_layout_t lay;
        msgram_map_t map;
        model_t m;
        fdcan_io_t io;
        txrx_t got;
        bool returned;

        layout_from(&a->layout, &lay);
        if (!msgram_compute(&lay, &map)) {
            fail(c->name, "the layout does not compute, so this case cannot "
                          "be replayed at all");
            continue;
        }
        model_init(&m, a, receiving);

        memset(&io, 0, sizeof io);
        /* An unusable io is one missing the read callback, which is what the
         * generator's io_ok of false stands for. The clear callback is left
         * null in BOTH cases on purpose: a transfer never clears a range, and
         * a txrx that demanded one would refuse every caller here. */
        io.read = a->io_ok ? model_read : 0;
        io.write = model_write;
        io.ctx = &m;
        io.retries = 10u;
        io.spin_limit = 1000u;

        if (receiving) {
            frame_t f;
            bool extended = false;

            if (a->has_element) {
                /* THE ADDRESS COMES FROM THE VECTOR, not from arithmetic
                 * repeated here. The generator places the element at the get
                 * index its own status word reports, and recomputing that in
                 * this file would be a second copy of the decision under test:
                 * a send and a receive disagreeing about where element five is
                 * would then agree here by construction. */
                for (uint32_t w = 0u; w < TXRX_V_ELEM_WORDS; w++) {
                    uint32_t idx;
                    if (in_ram(&m, a->element_at + w * 4u, &idx)) {
                        m.ram[idx] = a->element[w];
                    } else {
                        fail(c->name, "the element's address is outside the "
                                      "model's memory window");
                    }
                }
            }
            memset(&f, 0, sizeof f);
            returned = txrx_receive(&lay, &map, &io, a->ram_base, &f,
                                    &extended, &got);
        } else {
            frame_t f;

            memset(&f, 0, sizeof f);
            f.id = a->id;
            f.len = a->len;
            f.fd = a->fd;
            f.brs = a->brs;
            for (uint32_t b = 0u; b < a->len && b < FRAME_FD_MAX; b++) {
                f.data[b] = a->data[b];
            }
            returned = txrx_send(&lay, &map, &io, a->ram_base, &f,
                                 a->extended, a->marker, &got);
            sends++;
        }

        compare(c, &m, &got, returned);
        if (!c->ok) {
            refusals++;
        }
        accesses += m.n;
    }

    /* And the two calls that have nowhere to report to must not write through
     * a null result. Checked by calling them, because a signature that takes a
     * result pointer and is handed none is the one call no vector can carry. */
    {
        msgram_layout_t lay;
        msgram_map_t map;
        frame_t f;

        memset(&f, 0, sizeof f);
        layout_from(&txrx_v_cases[0].asked.layout, &lay);
        if (msgram_compute(&lay, &map)) {
            if (txrx_send(&lay, &map, 0, 0u, &f, false, 0u, 0)) {
                fail("null result", "a send with nowhere to report returned "
                                    "true");
            }
            if (txrx_receive(&lay, &map, 0, 0u, &f, 0, 0)) {
                fail("null result", "a receive with nowhere to report "
                                    "returned true");
            }
        }
    }

    if (failures != 0) {
        printf("test_txrx: %d failure(s)\n", failures);
        return 1;
    }
    printf("ok  %u transfers, %u sends and %u receives, %u of them refused, "
           "%u accesses compared one by one, %u reasons matched by position\n",
           (unsigned) TXRX_V_CASES, (unsigned) sends,
           (unsigned) (TXRX_V_CASES - sends), (unsigned) refusals,
           (unsigned) accesses, (unsigned) TXRX_WHY_COUNT);
    return 0;
}
