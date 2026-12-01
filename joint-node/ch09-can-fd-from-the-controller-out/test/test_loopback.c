/* test_loopback.c: the shipping experiment, against the generator's vectors.
 *
 *     make ctest
 *
 * The model here is the first in this chapter that BEHAVES LIKE A CONTROLLER.
 * It synthesises both queue status words from its own state, takes the element
 * the add request names, waits a stated number of polls, and delivers it into
 * the receive FIFO. Four scenarios make it hand back something other than what
 * it was given, and those four exist so that the comparison in loopback.c is
 * exercised rather than assumed: a model that always returns the frame intact
 * would let every case pass whatever the comparison did.
 *
 * The mutations use the bit names element.h exposes rather than literals, so
 * this file holds no second copy of where a bit sits.
 */
#include <stdio.h>
#include <string.h>

#include "element.h"
#include "fifo.h"
#include "initplan.h"
#include "loopback.h"
#include "msgaddr.h"
#include "msgram.h"
#include "vectors_loopback.h"

#define REG_WORDS 256u
#define RAM_WORDS 768u
#define ELEM_WORDS (MSGRAM_FRAME_BYTES / MSGRAM_WORD)

typedef enum {
    MUT_NONE = 0,
    MUT_REMOTE,        /* set the remote bit, which the parser declines */
    MUT_BEND_PAYLOAD,  /* flip one bit of the first payload word */
    MUT_SWAP_FORMAT,   /* the same identifier in the other format */
    MUT_SHORTEN,       /* the same frame with four bytes instead of eight */
} mutation_t;

typedef struct {
    uint32_t          reg[REG_WORDS];
    uint32_t          ram[RAM_WORDS];
    const msgram_layout_t *lay;
    const msgram_map_t    *map;

    uint32_t tx_free, tx_get, tx_put;
    uint32_t rx_fill, rx_get, rx_put;

    bool     pending;
    uint32_t held[ELEM_WORDS];
    uint32_t deliver_after;
    mutation_t mutation;

    uint32_t accesses;
} model_t;

static int failures;

static void fail(const char *name, const char *what)
{
    printf("  FAIL %s: %s\n", name, what);
    failures++;
}

static bool is_ram(uint32_t at)
{
    return at >= LB_V_RAM_BASE;
}

static uint32_t ram_index(uint32_t at)
{
    return (at - LB_V_RAM_BASE) / 4u;
}

static void apply_mutation(model_t *m)
{
    frame_t f;
    bool extended = false;
    uint32_t built;

    switch (m->mutation) {
    case MUT_NONE:
        return;
    case MUT_REMOTE:
        m->held[0] |= ELEM_W0_RTR;
        return;
    case MUT_BEND_PAYLOAD:
        m->held[2] ^= 0x01u;
        return;
    case MUT_SWAP_FORMAT:
    case MUT_SHORTEN:
        break;
    }

    memset(&f, 0, sizeof f);
    if (!elem_parse_rx(m->held, ELEM_WORDS, &f, &extended, 0, 0)) {
        return;                 /* cannot alter what will not parse */
    }
    if (m->mutation == MUT_SWAP_FORMAT) {
        extended = !extended;
    } else {
        f.len = 4u;             /* the same frame, four bytes shorter */
    }
    built = elem_build_tx(&f, extended, 0u, false, m->held, ELEM_WORDS);
    if (built == 0u) {
        return;
    }
}

static void deliver(model_t *m)
{
    uint32_t addr = 0u;
    const uint32_t count = msgaddr_count(m->lay, MSGRAM_SEC_RX_FIFO0);

    if (count == 0u) {
        return;
    }
    if (!msgaddr_address(m->lay, m->map, MSGRAM_SEC_RX_FIFO0, m->rx_put,
                         LB_V_RAM_BASE, &addr)) {
        return;
    }
    for (uint32_t i = 0u; i < ELEM_WORDS; i++) {
        const uint32_t at = addr + i * 4u;
        if (is_ram(at) && ram_index(at) < RAM_WORDS) {
            m->ram[ram_index(at)] = m->held[i];
        }
    }
    m->rx_put = (m->rx_put + 1u) % count;
    m->rx_fill++;
    m->pending = false;
}

static uint32_t model_read(void *ctx, uint32_t at)
{
    model_t *m = (model_t *) ctx;
    uint32_t v = 0u;

    m->accesses++;
    if (at == FDCAN_TXFQS) {
        /* COMPOSED FROM fifo.h's OWN FIELD NAMES. A first version of this
         * model shifted by literals, which put a second copy of the status
         * word's layout in a test file whose subject is a module that reads
         * it, and a copy of a bit position is the one kind of duplication this
         * chapter spends its length avoiding. */
        v = (m->tx_free & FIFO_TXFQS_TFFL_MASK)
            | ((m->tx_get & FIFO_TXFQS_TFGI_MASK) << FIFO_TXFQS_TFGI_SHIFT)
            | ((m->tx_put & FIFO_TXFQS_TFQPI_MASK) << FIFO_TXFQS_TFQPI_SHIFT);
        if (m->tx_free == 0u) {
            v |= FIFO_TXFQS_TFQF;
        }
        return v;
    }
    if (at == FDCAN_RXF0S) {
        if (m->pending) {
            if (m->deliver_after > 0u) {
                m->deliver_after--;
            } else {
                deliver(m);
            }
        }
        v = (m->rx_fill & FIFO_RXFS_FFL_MASK)
            | ((m->rx_get & FIFO_RXFS_FGI_MASK) << FIFO_RXFS_FGI_SHIFT)
            | ((m->rx_put & FIFO_RXFS_FPI_MASK) << FIFO_RXFS_FPI_SHIFT);
        return v;
    }
    if (is_ram(at)) {
        return (ram_index(at) < RAM_WORDS) ? m->ram[ram_index(at)] : 0u;
    }
    return (at / 4u < REG_WORDS) ? m->reg[at / 4u] : 0u;
}

static void model_write(void *ctx, uint32_t at, uint32_t value)
{
    model_t *m = (model_t *) ctx;

    m->accesses++;
    if (at == FDCAN_TXFQS || at == FDCAN_RXF0S) {
        return;                         /* read-only on the part */
    }
    if (at == FDCAN_TXBAR) {
        uint32_t index = 0u;
        bool one = false;
        uint32_t addr = 0u;

        for (uint32_t i = 0u; i < 32u; i++) {
            if (value == (1u << i)) {
                index = i;
                one = true;
                break;
            }
        }
        if (!one) {
            return;
        }
        if (!msgaddr_address(m->lay, m->map, MSGRAM_SEC_TX_BUFFERS, index,
                             LB_V_RAM_BASE, &addr)) {
            return;
        }
        for (uint32_t i = 0u; i < ELEM_WORDS; i++) {
            const uint32_t a = addr + i * 4u;
            m->held[i] = (is_ram(a) && ram_index(a) < RAM_WORDS)
                         ? m->ram[ram_index(a)] : 0u;
        }
        apply_mutation(m);
        m->pending = true;
        if (m->tx_free > 0u) {
            m->tx_free--;
        }
        /* The put index advances too, which no case here observes because
         * each sends once. It is kept because the Python model does it, and
         * two models of one part that differ in a way nothing currently reads
         * is a trap waiting for the case that reads it. */
        {
            const uint32_t n = msgaddr_count(m->lay, MSGRAM_SEC_TX_BUFFERS);
            m->tx_put = (n != 0u) ? ((m->tx_put + 1u) % n) : 0u;
        }
        return;
    }
    if (at == FDCAN_RXF0A) {
        const uint32_t count = msgaddr_count(m->lay, MSGRAM_SEC_RX_FIFO0);
        if (m->rx_fill > 0u) {
            m->rx_fill--;
        }
        m->rx_get = (count != 0u) ? ((value + 1u) % count) : 0u;
        return;
    }
    if (is_ram(at)) {
        if (ram_index(at) < RAM_WORDS) {
            m->ram[ram_index(at)] = value;
        }
        return;
    }
    if (at / 4u < REG_WORDS) {
        if (at == FDCAN_CCCR) {
            value &= ~FDCAN_CCCR_VOLATILE;
        }
        m->reg[at / 4u] = value;
    }
}

static bool model_clear(void *ctx, uint32_t from, uint32_t to)
{
    model_t *m = (model_t *) ctx;

    m->accesses++;
    if (to <= from || (from % 4u) != 0u || (to % 4u) != 0u) {
        return false;
    }
    for (uint32_t off = from; off < to; off += 4u) {
        if (off / 4u < RAM_WORDS) {
            m->ram[off / 4u] = 0u;
        }
    }
    return true;
}

/* A name the generator used and this file does not implement must be loud
 * rather than silently treated as no mutation. Defined ABOVE its use, which a
 * first version did not do: the preprocessor is textual and a macro used
 * before its #define is a compile error rather than a forward reference. */
#define MUT_UNKNOWN ((mutation_t) 99)

static mutation_t mutation_from(const char *name)
{
    if (name == 0) {
        return MUT_NONE;
    }
    if (strcmp(name, "remote") == 0) {
        return MUT_REMOTE;
    }
    if (strcmp(name, "bend_payload") == 0) {
        return MUT_BEND_PAYLOAD;
    }
    if (strcmp(name, "swap_format") == 0) {
        return MUT_SWAP_FORMAT;
    }
    if (strcmp(name, "shorten") == 0) {
        return MUT_SHORTEN;
    }
    return MUT_UNKNOWN;
}

int main(void)
{
    uint32_t round_trips = 0u;

    if ((sizeof lb_v_whys / sizeof lb_v_whys[0]) != (size_t) LB_WHY_COUNT) {
        printf("  FAIL the generator declares %u reasons and the enum has %u\n",
               (unsigned) (sizeof lb_v_whys / sizeof lb_v_whys[0]),
               (unsigned) LB_WHY_COUNT);
        failures++;
    } else {
        for (uint32_t i = 0u; i < (uint32_t) LB_WHY_COUNT; i++) {
            if (strcmp(lb_reason((lb_why_t) i), lb_v_whys[i]) != 0) {
                printf("  FAIL reason %u is %s here and %s in the vectors\n",
                       (unsigned) i, lb_reason((lb_why_t) i), lb_v_whys[i]);
                failures++;
            }
        }
    }
    if ((sizeof lb_v_fields / sizeof lb_v_fields[0])
        != (size_t) LB_FIELD_COUNT) {
        printf("  FAIL the generator declares %u fields and the enum has %u\n",
               (unsigned) (sizeof lb_v_fields / sizeof lb_v_fields[0]),
               (unsigned) LB_FIELD_COUNT);
        failures++;
    } else {
        for (uint32_t i = 0u; i < (uint32_t) LB_FIELD_COUNT; i++) {
            if (strcmp(lb_field_name((lb_field_t) i), lb_v_fields[i]) != 0) {
                printf("  FAIL field %u is %s here and %s in the vectors\n",
                       (unsigned) i, lb_field_name((lb_field_t) i),
                       lb_v_fields[i]);
                failures++;
            }
        }
    }

    for (uint32_t i = 0u; i < LB_V_CASES; i++) {
        const lb_v_case_t *c = &lb_v_cases[i];
        msgram_layout_t lay;
        msgram_map_t map;
        fdcan_config_t cfg;
        fdcan_io_t io;
        frame_t f;
        model_t m;
        lb_t out;
        bool returned;
        char buf[160];
        mutation_t mut;

        /* The chapter's own layout, which the vectors do not vary. */
        memset(&lay, 0, sizeof lay);
        lay.std_filters = 8u;
        lay.ext_filters = 4u;
        lay.rx_fifo0 = 16u;
        lay.rx_fifo1 = 8u;
        lay.rx_buffers = 0u;
        lay.tx_event = 8u;
        lay.tx_buffers = 8u;
        if (!msgram_compute(&lay, &map)) {
            fail(c->name, "the chapter's layout does not compute");
            continue;
        }

        mut = mutation_from(c->mutation);
        if (mut == MUT_UNKNOWN) {
            snprintf(buf, sizeof buf,
                     "the vectors name a mutation %s that this file does not "
                     "implement", c->mutation);
            fail(c->name, buf);
            continue;
        }

        memset(&m, 0, sizeof m);
        m.lay = &lay;
        m.map = &map;
        m.reg[FDCAN_ENDN / 4u] = 0x87654321u;
        m.reg[FDCAN_CCCR / 4u] = FDCAN_CCCR_INIT;
        if (strcmp(c->name, "bringup stops at endn") == 0) {
            m.reg[FDCAN_ENDN / 4u] = 0x12345678u;
        }
        m.tx_free = c->tx_free;
        m.deliver_after = c->deliver_after;
        m.mutation = mut;

        memset(&cfg, 0, sizeof cfg);
        cfg.kernel_hz = c->kernel_hz;
        cfg.bitrate = c->bitrate;
        cfg.want_sp_permille = c->want_sp_permille;
        cfg.mode = FDCAN_MODE_LOOPBACK_INTERNAL;
        cfg.one_shot = false;

        memset(&io, 0, sizeof io);
        io.read = c->io_ok ? model_read : 0;
        io.write = model_write;
        io.clear_ram = model_clear;
        io.ctx = &m;
        io.retries = 10u;
        io.spin_limit = 1000u;

        memset(&f, 0, sizeof f);
        f.id = c->id;
        f.len = c->len;
        f.fd = c->fd;
        f.brs = c->brs;
        for (uint32_t b = 0u; b < c->len && b < FRAME_FD_MAX; b++) {
            f.data[b] = c->data[b];
        }

        memset(&out, 0, sizeof out);
        returned = lb_run(&cfg, &lay, &map, &io, LB_V_RAM_BASE, &f,
                          c->extended, c->marker, c->poll_limit, &out);

        if (returned != c->ok) {
            snprintf(buf, sizeof buf, "returned %s and the vector says %s",
                     returned ? "true" : "false", c->ok ? "true" : "false");
            fail(c->name, buf);
        }
        if (strcmp(lb_reason(out.why), c->why) != 0) {
            snprintf(buf, sizeof buf, "reason %s and the vector says %s",
                     lb_reason(out.why), c->why);
            fail(c->name, buf);
        }
        if (strcmp(lb_field_name(out.field), c->field) != 0) {
            snprintf(buf, sizeof buf, "field %s and the vector says %s",
                     lb_field_name(out.field), c->field);
            fail(c->name, buf);
        }
        if (out.polls != c->polls) {
            snprintf(buf, sizeof buf, "%u polls and the vector says %u",
                     (unsigned) out.polls, (unsigned) c->polls);
            fail(c->name, buf);
        }
        if (out.kernel_hz != c->kernel_hz_reported) {
            snprintf(buf, sizeof buf,
                     "reports a kernel clock of %u and the vector says %u; "
                     "the verdict depends on a number this module cannot "
                     "check, so it must travel with it",
                     (unsigned) out.kernel_hz,
                     (unsigned) c->kernel_hz_reported);
            fail(c->name, buf);
        }
        if (out.steps != c->steps) {
            snprintf(buf, sizeof buf, "%u plan steps and the vector says %u",
                     (unsigned) out.steps, (unsigned) c->steps);
            fail(c->name, buf);
        }
        /* AND THE GUARDS THAT MUST COST NOTHING. The three refusals decided
         * from the arguments must leave the model untouched, because a guard
         * that reads a register has already disturbed the configuration in
         * the one case where the configuration is what is in doubt. */
        if (!c->ok
            && (strcmp(c->why, "bad-args") == 0
                || strcmp(c->why, "indistinguishable-frame") == 0
                || strcmp(c->why, "plan") == 0)
            && m.accesses != 0u) {
            snprintf(buf, sizeof buf,
                     "refused with %s after %u accesses, and this refusal is "
                     "decided from the arguments", c->why,
                     (unsigned) m.accesses);
            fail(c->name, buf);
        }
        if (c->ok) {
            round_trips++;
        }
    }

    if (failures != 0) {
        printf("test_loopback: %d failure(s)\n", failures);
        return 1;
    }
    printf("ok  %u experiments against a controller model, %u round trips, "
           "%u refused, every reason and field matched by position, and every "
           "argument-only refusal cost no access\n",
           (unsigned) LB_V_CASES, (unsigned) round_trips,
           (unsigned) (LB_V_CASES - round_trips));
    return 0;
}
