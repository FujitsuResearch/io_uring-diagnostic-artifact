#include <stdio.h>
#include <stdlib.h>
#include <stdbool.h>
#include <inttypes.h>
#include <stdint.h>
#include <unistd.h>
#include <fcntl.h>
#include <string.h>
#include <strings.h>
#include <errno.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/uio.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <linux/io_uring.h>
#include <time.h>
#include <sched.h>
#include <limits.h>
#include "io_benchmark_common.h"
#include "latency_addon.h"

/* io_uring unified runner: interrupt / sqpoll / iopoll / sqpoll+iopoll */
/* VARIANT: min_complete parameterization */

/* ---- minimal io_uring helper subset ---- */

static inline int io_uring_setup(unsigned entries, struct io_uring_params *p) {
    return syscall(__NR_io_uring_setup, entries, p);
}

static inline int io_uring_enter(int fd, unsigned to_submit, unsigned min_complete, unsigned flags) {
    return syscall(__NR_io_uring_enter, fd, to_submit, min_complete, flags, NULL, 0);
}

/* enter with optional timeout via getevents arg (same syscall number; kernel <5.15 ignores) */
static inline int io_uring_enter2(int fd, unsigned to_submit, unsigned min_complete, unsigned flags, 
                                    const struct __kernel_timespec *ts) {
    struct io_uring_getevents_arg gea;
    memset(&gea, 0, sizeof(gea));
    if (ts)
        gea.ts = (uint64_t)(uintptr_t)ts;
    unsigned ext_flags = flags;
    if (ts)
        ext_flags |= IORING_ENTER_EXT_ARG;
    return syscall(__NR_io_uring_enter, fd, to_submit, min_complete, ext_flags,
                   ts ? &gea : NULL, ts ? sizeof(gea) : 0);
}

/* Register/unregister buffers */
static inline int io_uring_register(int fd, unsigned opcode, void *arg, unsigned nr_args) {
    return syscall(__NR_io_uring_register, fd, opcode, arg, nr_args);
}

struct io_uring_ring {
    int ring_fd;
    struct io_uring_params params;
    void *sq_ptr;
    void *cq_ptr;
    struct io_uring_sqe *sqes;
    int sring_sz;
    int cring_sz;
    unsigned *sq_head;
    unsigned *sq_tail;
    unsigned *sq_mask;
    unsigned *sq_ring_entries;
    unsigned *sq_flags;
    unsigned *sq_dropped;
    unsigned *sq_array;
    unsigned *cq_head;
    unsigned *cq_tail;
    unsigned *cq_mask;
    unsigned *cq_ring_entries;
    unsigned *cq_overflow;
    unsigned *cq_flags;
    struct io_uring_cqe *cqes;
};

static inline int io_uring_ring_mmap_and_init(struct io_uring_ring *ring) {
    ring->sring_sz = ring->params.sq_off.array + ring->params.sq_entries * sizeof(unsigned);
    ring->cring_sz = ring->params.cq_off.cqes + ring->params.cq_entries * sizeof(struct io_uring_cqe);

    if (ring->params.features & IORING_FEAT_SINGLE_MMAP) {
        if (ring->sring_sz > ring->cring_sz)
            ring->cring_sz = ring->sring_sz;
        else
            ring->sring_sz = ring->cring_sz;
    }

    ring->sq_ptr = mmap(0, ring->sring_sz, PROT_READ | PROT_WRITE,
                        MAP_SHARED | MAP_POPULATE, ring->ring_fd, IORING_OFF_SQ_RING);
    if (ring->sq_ptr == MAP_FAILED) {
        close(ring->ring_fd);
        return -1;
    }

    if (ring->params.features & IORING_FEAT_SINGLE_MMAP) {
        ring->cq_ptr = ring->sq_ptr;
    } else {
        ring->cq_ptr = mmap(0, ring->cring_sz, PROT_READ | PROT_WRITE,
                            MAP_SHARED | MAP_POPULATE, ring->ring_fd, IORING_OFF_CQ_RING);
        if (ring->cq_ptr == MAP_FAILED) {
            munmap(ring->sq_ptr, ring->sring_sz);
            close(ring->ring_fd);
            return -1;
        }
    }

    ring->sqes = mmap(0, ring->params.sq_entries * sizeof(struct io_uring_sqe),
                      PROT_READ | PROT_WRITE,
                      MAP_SHARED | MAP_POPULATE, ring->ring_fd, IORING_OFF_SQES);
    if (ring->sqes == MAP_FAILED) {
        if (!(ring->params.features & IORING_FEAT_SINGLE_MMAP))
            munmap(ring->cq_ptr, ring->cring_sz);
        munmap(ring->sq_ptr, ring->sring_sz);
        close(ring->ring_fd);
        return -1;
    }

    ring->sq_head = (unsigned *)((char *)ring->sq_ptr + ring->params.sq_off.head);
    ring->sq_tail = (unsigned *)((char *)ring->sq_ptr + ring->params.sq_off.tail);
    ring->sq_mask = (unsigned *)((char *)ring->sq_ptr + ring->params.sq_off.ring_mask);
    ring->sq_ring_entries = (unsigned *)((char *)ring->sq_ptr + ring->params.sq_off.ring_entries);
    ring->sq_flags = (unsigned *)((char *)ring->sq_ptr + ring->params.sq_off.flags);
    ring->sq_dropped = (unsigned *)((char *)ring->sq_ptr + ring->params.sq_off.dropped);
    ring->sq_array = (unsigned *)((char *)ring->sq_ptr + ring->params.sq_off.array);

    ring->cq_head = (unsigned *)((char *)ring->cq_ptr + ring->params.cq_off.head);
    ring->cq_tail = (unsigned *)((char *)ring->cq_ptr + ring->params.cq_off.tail);
    ring->cq_mask = (unsigned *)((char *)ring->cq_ptr + ring->params.cq_off.ring_mask);
    ring->cq_ring_entries = (unsigned *)((char *)ring->cq_ptr + ring->params.cq_off.ring_entries);
    ring->cq_overflow = (unsigned *)((char *)ring->cq_ptr + ring->params.cq_off.overflow);
    ring->cq_flags = (unsigned *)((char *)ring->cq_ptr + ring->params.cq_off.flags);
    ring->cqes = (struct io_uring_cqe *)((char *)ring->cq_ptr + ring->params.cq_off.cqes);

    return 0;
}

static inline int io_uring_ring_init(struct io_uring_ring *ring, unsigned entries, unsigned flags, struct io_uring_params *opt_params) {
    memset(ring, 0, sizeof(*ring));
    if (opt_params) {
        ring->params = *opt_params;
    } else {
        ring->params.flags = flags;
    }

    ring->ring_fd = io_uring_setup(entries, &ring->params);
    if (ring->ring_fd < 0)
        return -1;

    return io_uring_ring_mmap_and_init(ring);
}

static inline void io_uring_ring_cleanup(struct io_uring_ring *ring) {
    if (ring->sqes != NULL && ring->sqes != MAP_FAILED)
        munmap(ring->sqes, ring->params.sq_entries * sizeof(struct io_uring_sqe));

    if (ring->cq_ptr != NULL && ring->cq_ptr != MAP_FAILED &&
        !(ring->params.features & IORING_FEAT_SINGLE_MMAP))
        munmap(ring->cq_ptr, ring->cring_sz);

    if (ring->sq_ptr != NULL && ring->sq_ptr != MAP_FAILED)
        munmap(ring->sq_ptr, ring->sring_sz);

    if (ring->ring_fd > 0)
        close(ring->ring_fd);
}

/* ---- end of inlined helper subset ---- */

#define MAX_NUMA0_PHYSICAL_CPU_ID 23
#define MIN_NUMA0_PHYSICAL_CPU_ID 0
#define RING_DEPTH 64
#define TIMEOUT_USER_DATA_MASK (1ULL << 63)
#define LINK_TIMEOUT_SEC 1   /* default: 1s */
#ifndef IORING_ASYNC_CANCEL_ALL
#define IORING_ASYNC_CANCEL_ALL (1U << 0)
#endif

enum uring_mode {
    MODE_INTERRUPT = 0,
    MODE_SQPOLL,
    MODE_IOPOLL,
    MODE_SQPOLL_IOPOLL,
};

enum op_mode {
    OP_READ = 0,
    OP_WRITE,
};

enum cancel_mode {
    CANCEL_OFF = 0,   /* no cancellation on no-progress */
    CANCEL_ALL,       /* cancel all outstanding requests on no-progress */
};

struct bench_config {
    const char *path;
    enum uring_mode mode;
    enum op_mode op;
    unsigned block_kb;
    unsigned batch;
    unsigned total_mb;
    int sq_poller_core;
    int user_thread_core;
    int registered_bufs;
    void *reg_buf;
    struct iovec *reg_iovs;
    int reg_count;
    unsigned long long link_timeout_us;  /* per-IO LINK_TIMEOUT */
    unsigned long long wait_slice_us;    /* wait slice per io_uring_enter call (GETEVENTS) */
    enum cancel_mode cancel_on_no_progress;    /* cancel mode when no progress detected */
    unsigned min_complete;                      /* min_complete for io_uring_enter2 */
};

static struct __kernel_timespec g_link_timeout_ts;
static struct __kernel_timespec g_wait_slice_ts;
static int g_cancel_all_supported = 1;

/* no-progress accounting with minimal overhead:
 * - budget_us : sum of (enter_calls * wait_slice_us) while no-progress continues (cheap)
 * - start_ns/elapsed_ns : wall time is sampled only when needed (rare)
 */
struct no_progress_state {
    uint64_t start_ns;
    uint64_t elapsed_ns;     /* only updated on demand */
    uint64_t budget_us;
    uint32_t count;
    uint32_t enter_calls;
    uint8_t  active;
};

static struct no_progress_state g_np;
static const uint32_t g_max_no_progress_count = 1000;           /* same meaning as before */
static const uint64_t g_max_no_progress_ns    = 30000000000ULL; /* 30s (NOTE: unit is ns) */

static inline void np_reset(void) {
    memset(&g_np, 0, sizeof(g_np));
}

/* Small backoff helper for EAGAIN/EINTR retry loops.
 * Keep it short to avoid distorting tail latency too much in normal runs.
 */
static inline void short_backoff_ns(unsigned attempt)
{
    /* 50us, 100us, 200us, ... up to 1ms */
    unsigned long ns = 50000UL << (attempt > 4 ? 4 : attempt);
    if (ns > 1000000UL) ns = 1000000UL;
    struct timespec ts = { .tv_sec = 0, .tv_nsec = (long)ns };
    nanosleep(&ts, NULL);
}

/* For no-progress accounting: use measured time spent in wait/reap cycle rather than
 * "did_enter * wait_slice_us" because IOPOLL GETEVENTS can return early without sleeping.
 * See IOPOLL semantics: min_complete>0 may return early after polling up to scheduler time slice. */
static inline void np_note_no_progress_measured(uint64_t start_ns, uint64_t end_ns);

static inline int is_pow2_u32(uint32_t x) {
    return x && ((x & (x - 1)) == 0);
}

static inline void np_note_no_progress_measured(uint64_t start_ns, uint64_t end_ns)
{
    uint64_t delta_ns = end_ns - start_ns;
    uint64_t delta_us = delta_ns / 1000ULL;
    if (!g_np.active) {
        g_np.active = 1;
        g_np.start_ns = start_ns;
        g_np.elapsed_ns = 0;
        g_np.budget_us = 0;
        g_np.count = 0;
        g_np.enter_calls = 0;
    }
    g_np.count++;
    g_np.budget_us += delta_us;
    /* update wall time occasionally */
    if (is_pow2_u32(g_np.count) || (g_np.budget_us * 1000ULL >= g_max_no_progress_ns / 2)) {
        g_np.elapsed_ns = end_ns - g_np.start_ns;
    }
}

/* called when progress is observed (any completion or cancel settles work) */
static inline void np_note_progress(void) {
    if (g_np.active)
        np_reset();
}

/* called only when no-progress is confirmed for this cycle */
static inline void np_note_no_progress(uint64_t now_ns, uint64_t wait_slice_us, uint32_t enter_calls_this_cycle) {
    if (!g_np.active) {
        g_np.active = 1;
        g_np.start_ns = now_ns;
        g_np.elapsed_ns = 0;
        g_np.budget_us = 0;
        g_np.count = 0;
        g_np.enter_calls = 0;
    }
    g_np.count++;
    g_np.enter_calls += enter_calls_this_cycle;
    g_np.budget_us += (uint64_t)enter_calls_this_cycle * wait_slice_us;

    /* Update wall time only occasionally (power-of-two sampling) OR if budget is already large */
    if (is_pow2_u32(g_np.count) || (g_np.budget_us * 1000ULL >= g_max_no_progress_ns / 2)) {
        g_np.elapsed_ns = now_ns - g_np.start_ns;
    }
}

static inline int np_should_abort(enum uring_mode mode) {
    if (!g_np.active) 
        return 0;
    
    /* IOPOLL: check elapsed time only
     * In IOPOLL mode, GETEVENTS may return early without sleeping, so count is not a reliable
     * proxy for elapsed time. Use wall-clock time only for abortion decision. */
    if (mode == MODE_IOPOLL || mode == MODE_SQPOLL_IOPOLL) {
        uint64_t t = now_ns();
        g_np.elapsed_ns = t - g_np.start_ns;
        return (g_np.elapsed_ns >= g_max_no_progress_ns);
    }
    
    /* Other modes: check count first */
    if (g_np.count >= g_max_no_progress_count) 
        return 1;

    /* cheap early check using budget (lower bound-ish) */
    if (g_np.budget_us * 1000ULL < g_max_no_progress_ns) 
        return 0;

    /* confirm with wall time only when budget reached threshold */
    uint64_t t = now_ns();
    g_np.elapsed_ns = t - g_np.start_ns;
    return (g_np.elapsed_ns >= g_max_no_progress_ns);
}

/* Initialize registered buffers for improved I/O performance */
static inline int init_registered_buffers(struct bench_config *cfg, struct io_uring_ring *ring, 
                                          size_t block_sz, size_t buf_align) {
    cfg->registered_bufs = 0;
    cfg->reg_buf = NULL;
    cfg->reg_iovs = NULL;
    cfg->reg_count = 0;

    /* Allocate registered buffer pool: batch * 2 blocks for round-robin allocation */
    cfg->reg_count = cfg->batch * 2;
    size_t reg_size = block_sz * cfg->reg_count;
    
    if (posix_memalign(&cfg->reg_buf, buf_align, reg_size) != 0) {
        perror("posix_memalign(reg_buf)");
        return -1;
    }

    /* Pre-touch pages to avoid on-demand paging */
    const size_t page = 4096;
    for (size_t p = 0; p < reg_size; p += page)
        ((volatile char *)cfg->reg_buf)[p] = 0;
    
    /* Lock pages in memory to reduce page-fault overhead */
    madvise(cfg->reg_buf, reg_size, MADV_WILLNEED);
    if (mlock(cfg->reg_buf, reg_size) != 0) {
        perror("mlock(reg_buf)");
        /* Non-fatal: continue without registered buffers */
    }
    
    /* Create iovec entries for registered buffers */
    cfg->reg_iovs = malloc(sizeof(struct iovec) * cfg->reg_count);
    if (!cfg->reg_iovs) {
        fprintf(stderr, "malloc(reg_iovs) failed\n");
        munlock(cfg->reg_buf, reg_size);
        free(cfg->reg_buf);
        cfg->reg_buf = NULL;
        return -1;
    }
    
    for (int i = 0; i < cfg->reg_count; i++) {
        cfg->reg_iovs[i].iov_base = (char *)cfg->reg_buf + (size_t)i * block_sz;
        cfg->reg_iovs[i].iov_len = block_sz;
    }
    
    /* Register buffers with io_uring */
    int ret = io_uring_register(ring->ring_fd, IORING_REGISTER_BUFFERS, cfg->reg_iovs, cfg->reg_count);
    if (ret == 0) {
        cfg->registered_bufs = 1;
        printf("[registered buffers] success: %d buffers registered (%.1f MB)\n",
               cfg->reg_count, (double)(reg_size) / (1024.0 * 1024.0));
        return 0;
    } else {
        fprintf(stderr, "[registered buffers] registration failed: %s\n", strerror(errno));
        free(cfg->reg_iovs);
        cfg->reg_iovs = NULL;
        munlock(cfg->reg_buf, reg_size);
        free(cfg->reg_buf);
        cfg->reg_buf = NULL;
        /* Non-fatal: return success to allow fallback to regular buffers */
        return 0;
    }
}

/* Cleanup registered buffers */
static inline void cleanup_registered_buffers(struct bench_config *cfg, struct io_uring_ring *ring, size_t block_sz) {
    if (cfg->registered_bufs) {
        int ret = io_uring_register(ring->ring_fd, IORING_UNREGISTER_BUFFERS, NULL, 0);
        if (ret != 0)
            fprintf(stderr, "[registered buffers] unregister failed: %s\n", strerror(errno));
        cfg->registered_bufs = 0;
    }
    
    if (cfg->reg_iovs) {
        free(cfg->reg_iovs);
        cfg->reg_iovs = NULL;
    }
    
    if (cfg->reg_buf) {
        if (cfg->reg_count > 0)
            munlock(cfg->reg_buf, (size_t)block_sz * cfg->reg_count);
        free(cfg->reg_buf);
        cfg->reg_buf = NULL;
    }
}

static int trace_fd = -1;
static unsigned long long submit_success = 0;
static unsigned long long submit_fail = 0;
static unsigned long long complete_success = 0;
static unsigned long long complete_fail = 0;

#define MAX_ERRORS 5
static unsigned long long submit_error_counts[MAX_ERRORS];
static unsigned long long complete_error_counts[MAX_ERRORS];
static const char *error_names[MAX_ERRORS] = {"EAGAIN", "EINTR", "EPIPE", "ENOSPC", "OTHER"};

static int get_error_index(int err) {
    if (err == EAGAIN) return 0;
    if (err == EINTR) return 1;
    if (err == EPIPE) return 2;
    if (err == ENOSPC) return 3;
    return 4; // OTHER
}

static void usage(const char *p) {
    fprintf(stderr,
            "usage: %s <file> <mode: interrupt|sqpoll|iopoll|sqpoll_iopoll> [op=read|write] "
            "[block_kb=128] [batch=32] [total_mb=1024] [user_thread_core=-1] [sq_poller_core=-1]\n",
            p);
    fprintf(stderr, "env MEASURE_LATENCY=1 enables latency tracing\n");
    fprintf(stderr, "env ENABLE_FTRACE_MARKER=1 writes submit/complete markers to trace_marker\n");
    fprintf(stderr, "batch is capped at 32 (per-IO LINK_TIMEOUT consumes an extra SQE when enabled)\n");
    fprintf(stderr, "\noptional key=value:\n");
    fprintf(stderr, "  link_timeout_us=<N>              per-IO LINK_TIMEOUT (default: 1000000; set 0 to disable)\n");
    fprintf(stderr, "  wait_slice_us=<N>                GETEVENTS wait slice per call (default: 1000000)\n");
    fprintf(stderr, "  cancel_on_no_progress=<off|all>  cancel mode on no-progress: off(disabled) or all(cancel all) (default: off)\n");
    fprintf(stderr, "  min_complete=<N>                 min_complete for io_uring_enter2 (default: 1)\n");
}

static enum uring_mode parse_mode(const char *s) {
    if (!s)
        return MODE_INTERRUPT;
    if (strcasecmp(s, "interrupt") == 0)
        return MODE_INTERRUPT;
    if (strcasecmp(s, "sqpoll") == 0)
        return MODE_SQPOLL;
    if (strcasecmp(s, "iopoll") == 0)
        return MODE_IOPOLL;
    if (strcasecmp(s, "sqpoll_iopoll") == 0 || strcasecmp(s, "sqpoll+iopoll") == 0)
        return MODE_SQPOLL_IOPOLL;
    return MODE_INTERRUPT;
}

static const char *mode_str(enum uring_mode m) {
    switch (m) {
    case MODE_INTERRUPT: return "INTERRUPT";
    case MODE_SQPOLL: return "SQPOLL";
    case MODE_IOPOLL: return "IOPOLL";
    case MODE_SQPOLL_IOPOLL: return "SQPOLL+IOPOLL";
    default: return "UNKNOWN";
    }
}

static enum cancel_mode parse_cancel_mode(const char *s) {
    if (!s)
        return CANCEL_OFF;
    if (strcasecmp(s, "off") == 0)
        return CANCEL_OFF;
    if (strcasecmp(s, "all") == 0)
        return CANCEL_ALL;
    return CANCEL_OFF;  /* default: off */
}

static const char *cancel_mode_str(enum cancel_mode m) {
    switch (m) {
    case CANCEL_OFF: return "OFF";
    case CANCEL_ALL: return "ALL";
    default: return "UNKNOWN";
    }
}

static void init_trace_marker(void) {
    const char *env = getenv("ENABLE_FTRACE_MARKER");
    if (!env || !*env)
        return;

    trace_fd = open("/sys/kernel/tracing/trace_marker",
                    O_WRONLY | O_CLOEXEC | O_NONBLOCK);
    if (trace_fd < 0)
        perror("open(trace_marker)");
}

static void close_trace_marker(void) {
    if (trace_fd >= 0) {
        close(trace_fd);
        trace_fd = -1;
    }
    unsigned long long submit_total = submit_success + submit_fail;
    unsigned long long complete_total = complete_success + complete_fail;
    if (submit_total > 0) {
        double submit_fail_rate = (double)submit_fail / submit_total * 100.0;
        fprintf(stderr, "[trace_marker] submit: success=%llu fail=%llu fail_rate=%.2f%%\n",
                submit_success, submit_fail, submit_fail_rate);
        if (submit_fail > 0) {
            fprintf(stderr, "  fail reasons:");
            for (int i = 0; i < MAX_ERRORS; i++) {
                if (submit_error_counts[i] > 0) {
                    fprintf(stderr, " %s=%llu", error_names[i], submit_error_counts[i]);
                }
            }
            fprintf(stderr, "\n");
        }
    }
    if (complete_total > 0) {
        double complete_fail_rate = (double)complete_fail / complete_total * 100.0;
        fprintf(stderr, "[trace_marker] complete: success=%llu fail=%llu fail_rate=%.2f%%\n",
                complete_success, complete_fail, complete_fail_rate);
        if (complete_fail > 0) {
            fprintf(stderr, "  fail reasons:");
            for (int i = 0; i < MAX_ERRORS; i++) {
                if (complete_error_counts[i] > 0) {
                    fprintf(stderr, " %s=%llu", error_names[i], complete_error_counts[i]);
                }
            }
            fprintf(stderr, "\n");
        }
    }
}

static inline void mark_submit(uint64_t user_data) {
    if (trace_fd < 0)
        return;
    char buf[64];
    int len = snprintf(buf, sizeof(buf), "USUBMIT 0x%llx\n", (unsigned long long)user_data);
    if (len <= 0)
        return;
    ssize_t ret = write(trace_fd, buf, (size_t)len);
    if (ret == len)
        submit_success++;
    else {
        submit_fail++;
        int idx;
        if (ret < 0)
            idx = get_error_index(errno);
        else
            idx = 4; // partial write treated as OTHER error
        submit_error_counts[idx]++;
    }
}

static inline void mark_complete(uint64_t user_data) {
    if (trace_fd < 0)
        return;
    char buf[64];
    int len = snprintf(buf, sizeof(buf), "UCOMPLETE 0x%llx\n", (unsigned long long)user_data);
    if (len <= 0)
        return;
    ssize_t ret = write(trace_fd, buf, (size_t)len);
    if (ret == len)
        complete_success++;
    else {
        complete_fail++;
        int idx;
        if (ret < 0)
            idx = get_error_index(errno);
        else
            idx = 4; // partial write treated as OTHER error
        complete_error_counts[idx]++;
    }
}

static void maybe_set_affinity(int user_thread_core) {
    cpu_set_t cpuset;
    CPU_ZERO(&cpuset);

    if (user_thread_core >= 0) {
        CPU_SET(user_thread_core, &cpuset);
    } else {
        for (int i = MIN_NUMA0_PHYSICAL_CPU_ID; i <= MAX_NUMA0_PHYSICAL_CPU_ID; ++i)
            CPU_SET(i, &cpuset);
    }

    if (sched_setaffinity(0, sizeof(cpu_set_t), &cpuset) == -1) {
        perror("sched_setaffinity");
        exit(1);
    }
}

static int init_ring(struct io_uring_ring *ring, enum uring_mode mode, int sq_poller_core) {

    if (mode == MODE_INTERRUPT) {
        return io_uring_ring_init(ring, RING_DEPTH, 0, NULL);
    }
    if (mode == MODE_IOPOLL) {
        return io_uring_ring_init(ring, RING_DEPTH, IORING_SETUP_IOPOLL, NULL);
    }

    struct io_uring_params params;
    memset(&params, 0, sizeof(params));
    params.flags = IORING_SETUP_SQPOLL | IORING_SETUP_SQ_AFF;
    if (mode == MODE_SQPOLL_IOPOLL)
        params.flags |= IORING_SETUP_IOPOLL;
    if (sq_poller_core >= 0)
        params.sq_thread_cpu = (uint32_t)sq_poller_core;
    params.sq_thread_idle = 2000;
    return io_uring_ring_init(ring, RING_DEPTH, params.flags, &params);
}

static unsigned reap_cq(struct io_uring_ring *ring, struct latency_tracker *lt,
                        size_t *completed_bytes, size_t total_bytes,
                        size_t *submitted_bytes, size_t *io_lens, size_t io_lens_count,
                        size_t *completed_ios, size_t *canceled_ios,
                        size_t *error_cqes, int *error_code) {
    /* NOTE: Do not call io_uring_enter*() from reap_cq().
     * Keep reap_cq() pure (userspace CQ drain only). For IOPOLL, polling is handled in wait_stage().
     */

    /* CQ overflow is indicated by IORING_SQ_CQ_OVERFLOW in SQ flags */
    if ((*ring->sq_flags & IORING_SQ_CQ_OVERFLOW) || *ring->cq_overflow) {
        fprintf(stderr, "[warn] CQ overflow detected\n");
    }

    unsigned reaped = 0;
    for (;;) {
        unsigned head = *ring->cq_head;
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        unsigned tail = *ring->cq_tail;
        if (head == tail)
            break;

        struct io_uring_cqe *cqe = &ring->cqes[head & *ring->cq_mask];
        int is_timeout_cqe = (cqe->user_data & TIMEOUT_USER_DATA_MASK) != 0;
        uint64_t io_user_data = cqe->user_data & ~TIMEOUT_USER_DATA_MASK;
        size_t io_len_val = 0;
        if (!is_timeout_cqe) {
            mark_complete(io_user_data);
            if (io_lens && io_user_data < io_lens_count)
                io_len_val = io_lens[io_user_data];
        }

        if (lt->enabled && !is_timeout_cqe)
            latency_record_complete(lt, io_user_data, now_ns());


        if (is_timeout_cqe) {
            if (cqe->res == -ECANCELED || cqe->res == -ETIME) {
                /* expected: timeout canceled or fired */
            } else if (cqe->res < 0) {
                fprintf(stderr, "[timeout cqe error] %d %s\n", cqe->res, strerror(-cqe->res));
                *error_code = -cqe->res;
                (*error_cqes)++;
            }
        } else {
            if (cqe->res < 0) {
                if (cqe->res == -ECANCELED || cqe->res == -ETIME) {
                    (*canceled_ios)++;
                    if (submitted_bytes && io_len_val) {
                        if (*submitted_bytes >= io_len_val)
                            *submitted_bytes -= io_len_val;
                        else
                            *submitted_bytes = 0;
                    }
                } else {
                    fprintf(stderr, "[cqe error] %d %s\n", cqe->res, strerror(-cqe->res));
                    *error_code = -cqe->res;
                    (*error_cqes)++;
                }
            } else if (cqe->res == 0) {
                /* 0-byte completion: treat as success but no progress */
            } else {
                *completed_bytes += cqe->res;
                if (*completed_bytes > total_bytes)
                    *completed_bytes = total_bytes;
            }
            if (io_lens && io_user_data < io_lens_count)
                io_lens[io_user_data] = 0;
            (*completed_ios)++;
        }
        head++;
        __atomic_thread_fence(__ATOMIC_RELEASE);
        *ring->cq_head = head;
        reaped++;

        if (*error_code)
            break;
    }
    return reaped;
}

static int submit_stage(struct io_uring_ring *ring, enum uring_mode mode, unsigned new_sqes) {
    if (mode == MODE_INTERRUPT || mode == MODE_IOPOLL) {
        /* IMPORTANT: For non-SQPOLL rings, we must ensure the SQEs are actually submitted.
         * If io_uring_enter() returns < new_sqes (or -EAGAIN), leaving SQEs unsubmitted can
         * lead to outstanding_ios staying >0 forever (no CQE will ever arrive).
         * On -EAGAIN, man page says: wait for completions and try again. */
        unsigned submitted = 0;
        unsigned attempt = 0;
        while (submitted < new_sqes) {
            int ret = io_uring_enter(ring->ring_fd, new_sqes - submitted, 0, 0);
            if (ret > 0) {
                submitted += (unsigned)ret;
                attempt = 0;
                continue;
            }
            if (ret == 0) {
                /* Should be rare. Back off briefly and retry. */
                short_backoff_ns(attempt++);
                continue;
            }
            /* ret < 0 */
            if (errno == EINTR || errno == EAGAIN) {
                /* Give the kernel/device some breathing room; also allow CQ to advance in userspace. */
                short_backoff_ns(attempt++);
                continue;
            }
            return -1;
        }
        return 0;
    }

    /* SQPOLL does not normally require a syscall. Wake the thread if it is idle.
       Important: Read sq_flags with proper ordering after tail is published.
       Per io_uring docs, smp_mb() equivalence is recommended before flag checks. */
    __atomic_thread_fence(__ATOMIC_RELEASE);
    if (*ring->sq_flags & IORING_SQ_NEED_WAKEUP) {
        int ret = io_uring_enter(ring->ring_fd, 0, 0, IORING_ENTER_SQ_WAKEUP);
        if (ret < 0 && errno != EAGAIN && errno != EINTR)
            return -1;
    }
    (void)new_sqes;
    return 0;
}

static int wait_stage(struct io_uring_ring *ring, enum uring_mode mode, unsigned need, unsigned min_complete, int *did_enter) {
    struct __kernel_timespec timeout = g_wait_slice_ts;

    if (did_enter) *did_enter = 0;

    /* Helper: do one GETEVENTS enter2 with retry on -EAGAIN/-EINTR.
     * For IOPOLL, GETEVENTS may return early without completing min_complete due to polling semantics,
     * so success does not imply CQE exists; caller must drain CQ to know. */
    int enter_getevents_retry(unsigned flags, const struct __kernel_timespec *ts, int *did) {
        unsigned attempt = 0;
        uint64_t start = now_ns();
        unsigned min_complete_effective = need < min_complete ? need : min_complete;
        while (1) {
            // int ret = io_uring_enter2(ring->ring_fd, 0, min_complete, flags, ts);
            int ret = io_uring_enter2(ring->ring_fd, 0, min_complete_effective, flags, ts);
            if (ret >= 0) {
                if (did) *did = 1;
                return 0;
            }
            if (errno == EINTR || errno == EAGAIN) {
                /* Bound total retry time to ~wait_slice_us (best effort) */
                uint64_t now = now_ns();
                uint64_t elapsed_ns = now - start;
                uint64_t limit_ns = (uint64_t)timeout.tv_sec * 1000000000ULL + (uint64_t)timeout.tv_nsec;
                if (limit_ns && elapsed_ns >= limit_ns) {
                    /* Treat as timeout-like: caller will decide based on CQ. */
                    return 0;
                }
                short_backoff_ns(attempt++);
                continue;
            }
            return -1;
        }
    }

    if (mode == MODE_INTERRUPT || mode == MODE_SQPOLL) {
        if (!need)
            return 0;
        if (enter_getevents_retry(IORING_ENTER_GETEVENTS, &timeout, did_enter) < 0) {
            fprintf(stderr, "[error] io_uring_enter2(GETEVENTS) failed: %s\n", strerror(errno));
            return -1;
        }
        return 0;
    }

    if (mode == MODE_IOPOLL) {
        if (!need && !(*ring->cq_head == *ring->cq_tail))
            return 0;
        /* IOPOLL: GETEVENTS polls; may return early (scheduler time slice) even with no CQEs. */
        if (enter_getevents_retry(IORING_ENTER_GETEVENTS, &timeout, did_enter) < 0)
            return -1;
        return 0;
    }

    /* SQPOLL+IOPOLL */
    if (!need)
        return 0;
    unsigned flags = IORING_ENTER_GETEVENTS;
    if (*ring->sq_flags & IORING_SQ_NEED_WAKEUP)
        flags |= IORING_ENTER_SQ_WAKEUP;
    if (enter_getevents_retry(flags, &timeout, did_enter) < 0)
        return -1;
    return 0;
}

/* Cancel all outstanding requests best-effort.
   Only INTERRUPT and SQPOLL modes support cancel; IOPOLL modes return -EAGAIN */
static int submit_cancel_all(struct io_uring_ring *ring, enum uring_mode mode) {
    /* IOPOLL rings cannot mix polled (read/write) and non-polled ops (cancel/timeout).
       Disable cancel on IOPOLL modes to avoid -EINVAL.
       Only INTERRUPT and SQPOLL modes can perform cancel operations. */
    if (mode == MODE_IOPOLL || mode == MODE_SQPOLL_IOPOLL) {
        fprintf(stderr, "[info] Cancel not available for mode %d; returning -EAGAIN\n", mode);
        return -EAGAIN;
    }
    
    if (!g_cancel_all_supported)
        return -EAGAIN;

    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    unsigned head = *ring->sq_head, tail = *ring->sq_tail;
    if ((tail - head) >= ring->params.sq_entries)
        return -EAGAIN;

    unsigned idx = tail & *ring->sq_mask;
    struct io_uring_sqe *sqe = &ring->sqes[idx];
    memset(sqe, 0, sizeof(*sqe));
    sqe->opcode = IORING_OP_ASYNC_CANCEL;
    sqe->cancel_flags = IORING_ASYNC_CANCEL_ALL;
    /* Use non-MSB user_data to avoid misclassification as timeout CQE. */
    sqe->user_data = 0x7fffffffffffffffULL; /* cancel marker without MSB */

    ring->sq_array[idx] = idx;
    tail++;
    __atomic_thread_fence(__ATOMIC_RELEASE);
    *ring->sq_tail = tail;

    unsigned flags = 0;
    if (*ring->sq_flags & IORING_SQ_NEED_WAKEUP)
        flags |= IORING_ENTER_SQ_WAKEUP;
    int ret = io_uring_enter(ring->ring_fd, 1, 0, flags);
    if (ret < 0) {
        int err = errno;
        if (err == EINVAL) {
            g_cancel_all_supported = 0;
            fprintf(stderr, "[info] IORING_ASYNC_CANCEL_ALL unsupported; disabling cancel_all fallback\n");
            fflush(stderr);
        }
        return -err;
    }
    return 0;
}

int main(int argc, char *argv[]) {
    init_trace_marker();

    if (argc < 3) {
        usage(argv[0]);
        return 1;
    }

    struct bench_config cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.path = argv[1];
    cfg.mode = parse_mode(argv[2]);
    cfg.op = (argc > 3 && strcasecmp(argv[3], "write") == 0) ? OP_WRITE : OP_READ;
    cfg.block_kb = (argc > 4) ? strtoul(argv[4], NULL, 0) : 128u;
    cfg.batch = (argc > 5) ? strtoul(argv[5], NULL, 0) : 32u;
    cfg.total_mb = (argc > 6) ? strtoul(argv[6], NULL, 0) : 1024u;
    cfg.user_thread_core = (argc > 7) ? atoi(argv[7]) : -1;
    cfg.sq_poller_core = (argc > 8) ? atoi(argv[8]) : -1;

    cfg.link_timeout_us = 1000000ULL;
    cfg.wait_slice_us = 1000000ULL;
    cfg.cancel_on_no_progress = CANCEL_OFF;  /* default: disable cancel on no-progress */
    cfg.min_complete = 1; /* default: 1 */
    int link_timeout_user_set = 0;
    /* Simple key=value parsing for additional arguments (index 9 onwards) */
    for (int i = 9; i < argc; ++i) {
        if (!strncmp(argv[i], "link_timeout_us=", 16)) {
            cfg.link_timeout_us = strtoull(argv[i] + 16, NULL, 0);
            link_timeout_user_set = 1;
        } else if (!strncmp(argv[i], "wait_slice_us=", 14)) {
            cfg.wait_slice_us = strtoull(argv[i] + 14, NULL, 0);
        } else if (!strncmp(argv[i], "cancel_on_no_progress=", 22)) {
            cfg.cancel_on_no_progress = parse_cancel_mode(argv[i] + 22);
        } else if (!strncmp(argv[i], "min_complete=", 13)) {
            cfg.min_complete = (unsigned)strtoul(argv[i] + 13, NULL, 0);
        }
    }

    /* IOPOLL rings cannot mix polled (read/write) and non-polled ops.
     * LINK_TIMEOUT is a non-polled op; on IOPOLL it commonly completes with -EINVAL.
     * Force-disable in IOPOLL modes even if requested.
     */
    if (cfg.mode == MODE_IOPOLL || cfg.mode == MODE_SQPOLL_IOPOLL) {
        if (cfg.link_timeout_us > 0) {
            if (link_timeout_user_set) {
                fprintf(stderr, "[warn] IOPOLL mode: link_timeout_us>0 requested, but LINK_TIMEOUT is not allowed on IOPOLL rings; forcing link_timeout_us=0\n");
            } else {
                fprintf(stderr, "[info] IOPOLL mode: disabling per-IO LINK_TIMEOUT (link_timeout_us=0)\n");
            }
            cfg.link_timeout_us = 0;
        }
    }

    /* IOPOLL rings cannot use cancel operations (they mix polled and non-polled ops).
     * Disallow cancel_on_no_progress on IOPOLL modes. */
    if ((cfg.mode == MODE_IOPOLL || cfg.mode == MODE_SQPOLL_IOPOLL) && cfg.cancel_on_no_progress != CANCEL_OFF) {
        fprintf(stderr, "[error] IOPOLL mode: cancel_on_no_progress=all is not allowed on IOPOLL rings (cancel ops are not supported)\n");
        close_trace_marker();
        return 1;
    }

    if (!cfg.block_kb || !cfg.batch || !cfg.total_mb) {
        fprintf(stderr, "invalid zero argument\n");
        return 1;
    }

    if ((cfg.mode == MODE_IOPOLL || cfg.mode == MODE_SQPOLL_IOPOLL) && cfg.block_kb < 4) {
        fprintf(stderr, "IOPOLL requires block_kb >= 4 (NVMe poll_queues enabled environment expected)\n");
        return 1;
    }


    size_t block_sz = (size_t)cfg.block_kb * 1024;
    size_t total_bytes = (size_t)cfg.total_mb * 1024 * 1024;

    maybe_set_affinity(cfg.user_thread_core);

    if (cfg.op == OP_WRITE)
        srand(time(NULL) + getpid() + clock());

    int open_flags = (cfg.op == OP_READ) ? (O_RDONLY | O_DIRECT) : (O_RDWR | O_DIRECT);
    int fd = open(cfg.path, open_flags, 0644);
    if (fd < 0) {
        perror("open(O_DIRECT)");
        close_trace_marker();
        return 1;
    }

    struct stat st;
    if (fstat(fd, &st) < 0) {
        perror("fstat");
        close(fd);
        close_trace_marker();
        return 1;
    }

    if (!S_ISBLK(st.st_mode)) {
        fprintf(stderr, "error: target must be a block device (got non-block)\n");
        close(fd);
        close_trace_marker();
        return 1;
    }

    int logical_bs = 0;
    if (ioctl(fd, BLKSSZGET, &logical_bs) < 0 || logical_bs <= 0) {
        perror("ioctl(BLKSSZGET)");
        close(fd);
        close_trace_marker();
        return 1;
    }
    if ((block_sz % (size_t)logical_bs) != 0) {
        fprintf(stderr, "error: block_kb must be a multiple of logical block size %d bytes\n", logical_bs);
        close(fd);
        close_trace_marker();
        return 1;
    }

    unsigned long long blk_size = 0;
    if (get_blkdev_size(fd, &blk_size) < 0) {
        perror("ioctl(BLKGETSIZE64)");
        close(fd);
        close_trace_marker();
        return 1;
    }
    if ((size_t)blk_size < total_bytes) {
        fprintf(stderr, "adjust total_bytes to device size %llu bytes\n", blk_size);
        total_bytes = (size_t)blk_size;
    }
    size_t aligned_total = (total_bytes / block_sz) * block_sz;
    if (aligned_total == 0) {
        fprintf(stderr, "error: total_bytes smaller than one block after alignment\n");
        close(fd);
        close_trace_marker();
        return 1;
    }
    if (aligned_total != total_bytes) {
        fprintf(stderr, "truncate total_bytes to block-aligned %zu bytes\n", aligned_total);
        total_bytes = aligned_total;
    }

    size_t buf_align = (logical_bs > 4096) ? (size_t)logical_bs : 4096u;
    void *buf = NULL;
    if (posix_memalign(&buf, buf_align, block_sz * cfg.batch) != 0) {
        perror("posix_memalign");
        close(fd);
        close_trace_marker();
        return 1;
    }

    if (cfg.op == OP_WRITE) {
        for (size_t i = 0; i < block_sz * cfg.batch; i++)
            ((char *)buf)[i] = (char)(rand() % 256);
    }

    struct io_uring_ring ring;
    if (init_ring(&ring, cfg.mode, cfg.sq_poller_core) < 0) {
        perror("io_uring_ring_init");
        free(buf);
        close(fd);
        close_trace_marker();
        return 1;
    }

    printf("[mode=%s op=%s] file=%s block=%uKB batch=%u total=%uMB sq_poller_core=%d user_thread_core=%d\n",
           mode_str(cfg.mode), (cfg.op == OP_READ) ? "READ" : "WRITE", cfg.path,
           cfg.block_kb, cfg.batch, cfg.total_mb, cfg.sq_poller_core, cfg.user_thread_core);
    printf("[config] link_timeout_us=%llu wait_slice_us=%llu cancel_on_no_progress=%s min_complete=%u\n",
           cfg.link_timeout_us, cfg.wait_slice_us, cancel_mode_str(cfg.cancel_on_no_progress), cfg.min_complete);

    /* Build g_link_timeout_ts / g_wait_slice_ts from cfg */
    g_link_timeout_ts.tv_sec = (time_t)(cfg.link_timeout_us / 1000000ULL);
    g_link_timeout_ts.tv_nsec = (long)((cfg.link_timeout_us % 1000000ULL) * 1000ULL);
    g_wait_slice_ts.tv_sec = (time_t)(cfg.wait_slice_us / 1000000ULL);
    g_wait_slice_ts.tv_nsec = (long)((cfg.wait_slice_us % 1000000ULL) * 1000ULL);

    /* Initialize registered buffers */
    if (init_registered_buffers(&cfg, &ring, block_sz, buf_align) < 0) {
        fprintf(stderr, "init_registered_buffers failed\n");
        io_uring_ring_cleanup(&ring);
        free(buf);
        close(fd);
        close_trace_marker();
        return 1;
    }

    size_t max_ios = (total_bytes / block_sz + 1) * 2; /* allow retries on timeouts */
    struct latency_tracker *lt = latency_tracker_init(max_ios);
    if (!lt) {
        fprintf(stderr, "latency_tracker_init failed\n");
        io_uring_ring_cleanup(&ring);
        free(buf);
        close(fd);
        close_trace_marker();
        return 1;
    }


    size_t *io_lens = calloc(max_ios, sizeof(size_t));
    if (!io_lens) {
        fprintf(stderr, "calloc(io_lens) failed\n");
        free(lt->submit_times);
        free(lt->complete_times);
        free(lt);
        io_uring_ring_cleanup(&ring);
        free(buf);
        close(fd);
        close_trace_marker();
        return 1;
    }


    size_t submitted = 0, completed = 0;
    size_t io_idx = 0;
    size_t completed_ios = 0;
    size_t canceled_ios = 0;
    size_t error_cqes = 0;
    off_t off = 0;
    unsigned long long t0 = now_ns();
    int error_code = 0;

    /* Main I/O loop */
    while (completed < total_bytes && !error_code) {
        unsigned new_ios = 0;
        unsigned new_sqes = 0;
        /* Submit stage */
        while (submitted < total_bytes) {
            __atomic_thread_fence(__ATOMIC_ACQUIRE);
            unsigned head = *ring.sq_head, tail = *ring.sq_tail;
            const unsigned need_sqes = (cfg.link_timeout_us > 0) ? 2u : 1u;
            if (need_sqes == 2) {
                if ((tail - head) >= (ring.params.sq_entries - 1)) // need two SQEs (IO + timeout)
                    break;
            } else {
                if ((tail - head) >= ring.params.sq_entries)
                    break;
            }
            if (((io_idx - completed_ios) + new_ios) >= cfg.batch) // batch limit
                break;
            if (io_idx >= max_ios) {
                fprintf(stderr, "io_idx exceeded capacity (%zu)\n", max_ios);
                error_code = EOVERFLOW;
                break;
            }

            size_t len = block_sz;
            if (submitted + len > total_bytes)
                len = total_bytes - submitted;

            unsigned idx_io = tail & *ring.sq_mask;
            unsigned idx_timeout = (tail + 1) & *ring.sq_mask;

            struct io_uring_sqe *sqe = &ring.sqes[idx_io];
            memset(sqe, 0, sizeof(*sqe));
            sqe->opcode = (cfg.op == OP_READ) ? IORING_OP_READ : IORING_OP_WRITE;
            sqe->fd = fd;
            if (cfg.op == OP_READ) {
                sqe->off = off;
                off += len;
            } else {
                size_t block_count = total_bytes / block_sz;
                if (block_count == 0)
                    block_count = 1;
                off_t random_off = (off_t)((rand() % block_count) * block_sz);
                sqe->off = random_off;
            }
            
            /* Use registered buffers if available */
            if (cfg.registered_bufs) {
                sqe->opcode = (cfg.op == OP_READ) ? IORING_OP_READ_FIXED : IORING_OP_WRITE_FIXED;
                unsigned buf_idx = (unsigned)(io_idx % cfg.reg_count);
                sqe->buf_index = (unsigned short)buf_idx;
                sqe->addr = (unsigned long)((char*)cfg.reg_buf + (size_t)buf_idx * block_sz);
                
                /* For WRITE operations, update the registered buffer content */
                if (cfg.op == OP_WRITE) {
                    char *block_ptr = (char*)cfg.reg_buf + (size_t)buf_idx * block_sz;
                    uint64_t *p = (uint64_t *)block_ptr;
                    uint64_t tag = (uint64_t)io_idx;
                    p[0] ^= tag;
                    p[1] ^= (tag << 32) | tag;
                }
            } else {
                /* Fall back to regular buffers */
                unsigned buf_slot = (unsigned)(io_idx % cfg.batch);
                char *block_ptr = (char *)buf + ((size_t)buf_slot * block_sz);
                sqe->addr = (unsigned long)block_ptr;
                
                /* XOR the first 16 bytes in O(1) to make each write buffer unique */
                if (cfg.op == OP_WRITE) {
                    uint64_t *p = (uint64_t *)block_ptr;
                    uint64_t tag = (uint64_t)io_idx;
                    p[0] ^= tag;
                    p[1] ^= (tag << 32) | tag;
                }
            }
            
            sqe->len = len;
            sqe->user_data = io_idx;
            sqe->flags = (cfg.link_timeout_us > 0) ? IOSQE_IO_LINK : 0;


            io_lens[io_idx] = len;

            if (cfg.link_timeout_us > 0) {
                struct io_uring_sqe *tsqe = &ring.sqes[idx_timeout];
                memset(tsqe, 0, sizeof(*tsqe));
                tsqe->opcode = IORING_OP_LINK_TIMEOUT;
                tsqe->addr = (unsigned long)&g_link_timeout_ts;
                /* must be non-zero (liburing sets len=1) or kernel returns -EINVAL */
                tsqe->len = 1;
                tsqe->timeout_flags = 0;
                tsqe->user_data = io_idx | TIMEOUT_USER_DATA_MASK;
            }

            if (lt->enabled)
                latency_record_submit(lt, io_idx, now_ns());

            ring.sq_array[idx_io] = idx_io;
            if (cfg.link_timeout_us > 0) {
                ring.sq_array[idx_timeout] = idx_timeout;
                tail += 2;
                new_sqes += 2;
            } else {
                tail += 1;
                new_sqes += 1;
            }
            __atomic_thread_fence(__ATOMIC_RELEASE);
            *ring.sq_tail = tail;

            mark_submit(sqe->user_data);

            submitted += len;
            io_idx++;
            new_ios++;
        }


        if (submit_stage(&ring, cfg.mode, new_sqes) < 0) {
            perror("io_uring_enter(submit)");
            error_code = errno;
            break;
        }

        /* Reap stage */
        size_t outstanding_ios = io_idx - completed_ios;

        // unsigned reaped = reap_cq(&ring, lt, tr, op_u8, &completed, total_bytes,
        //           &submitted, io_lens, max_ios,
        //           &completed_ios, &canceled_ios, &error_cqes, &error_code);
        unsigned reaped = reap_cq(&ring, lt, &completed, total_bytes,
                  &submitted, io_lens, max_ios,
                  &completed_ios, &canceled_ios, &error_cqes, &error_code);

        /* Wait and reap stage (common to all modes) */
        outstanding_ios = io_idx - completed_ios;
        if (outstanding_ios > reaped) {
            size_t completed_before_wait = completed_ios;
            unsigned wait_need = (unsigned)(outstanding_ios - reaped);
            int did_enter = 0;
            uint64_t np_cycle_start = now_ns();

            /* Stage 1: Wait for completions */
            if (wait_stage(&ring, cfg.mode, wait_need, cfg.min_complete, &did_enter) < 0) {
                perror("io_uring_enter(wait)");
                error_code = errno;
                break;
            }

            /* Stage 2: Reap completions after wait */
            // reap_cq(&ring, lt, tr, op_u8, &completed, total_bytes,
            //     &submitted, io_lens, max_ios,
            //     &completed_ios, &canceled_ios, &error_cqes, &error_code);
            reap_cq(&ring, lt, &completed, total_bytes,
                &submitted, io_lens, max_ios,
                &completed_ios, &canceled_ios, &error_cqes, &error_code);
            uint64_t np_cycle_end = now_ns();

            /* Stage 3: Check for no-progress condition */
            size_t outstanding_after_wait = io_idx - completed_ios;
            if (outstanding_after_wait && completed_ios == completed_before_wait) {
                /* Use measured cycle time for budget; IOPOLL may return early without sleeping. */
                np_note_no_progress_measured(np_cycle_start, np_cycle_end);
                fprintf(stderr, "[warn] no-progress detected (count=%u, outstanding=%zu, budget_us=%llu, elapsed_ns=%" PRIu64 ")\n",
                        g_np.count, outstanding_after_wait,
                        (unsigned long long)g_np.budget_us, g_np.elapsed_ns);

                /* Stage 4: Attempt cancellation if enabled and mode supports it */
                if (cfg.cancel_on_no_progress == CANCEL_ALL) {
                    fprintf(stderr, "[info] attempting cancel (cancel_on_no_progress=%s)\n",
                            cancel_mode_str(cfg.cancel_on_no_progress));
                    int cret = submit_cancel_all(&ring, cfg.mode);
                    if (cret == 0) {
                        /* Cancel succeeded; reap any cancel results */
                        outstanding_ios = io_idx - completed_ios;
                        size_t canceled_before = canceled_ios;  /* Save canceled count before reap */
                        // reap_cq(&ring, lt, tr, op_u8, &completed, total_bytes,
                        //         &submitted, io_lens, max_ios,
                        //         &completed_ios, &canceled_ios, &error_cqes, &error_code);
                        reap_cq(&ring, lt, &completed, total_bytes,
                                &submitted, io_lens, max_ios,
                                &completed_ios, &canceled_ios, &error_cqes, &error_code);
                        /* If cancellations were reaped, consider it as progress and reset state */
                        if (canceled_ios > canceled_before) {
                            fprintf(stderr, "[info] cancel succeeded: reaped %zu canceled IOs; resetting no-progress\n",
                                    canceled_ios - canceled_before);
                            np_reset();
                        }
                    } else if (cret == -EAGAIN) {
                        fprintf(stderr, "[info] cancel not available for mode; continuing with retry\n");
                    } else {
                        /* Cancel failed with error */
                        error_code = -cret;
                        break;
                    }
                } else {
                    /* Cancel disabled: just log no-progress without attempting cancel */
                    fprintf(stderr, "[info] cancel disabled (cancel_on_no_progress=%s); will retry wait\n",
                            cancel_mode_str(cfg.cancel_on_no_progress));
                }

                if (np_should_abort(cfg.mode)) {
                    fprintf(stderr, "[error] no-progress abort: count=%u (max=%u) elapsed_ns=%llu (max=%llu) budget_us=%llu; forcing exit\n",
                            g_np.count, g_max_no_progress_count,
                            (unsigned long long)g_np.elapsed_ns, (unsigned long long)g_max_no_progress_ns,
                            (unsigned long long)g_np.budget_us);
                    error_code = ETIMEDOUT;
                    break;
                }

            } else if (completed_ios > completed_before_wait) {
                np_note_progress();
            }
        }

        if ((io_idx - completed_ios) == 0 && new_ios == 0 && submitted >= total_bytes)
            break;
    }

    unsigned long long t1 = now_ns();
    double sec = (double)(t1 - t0) / 1e9;
    double mib = (double)completed / (1024.0 * 1024.0);
    double throughput = sec > 0.0 ? (mib / sec) : 0.0;
    if (error_code)
        fprintf(stderr, "[error] I/O failed: %s\n", strerror(error_code));
    printf("[result] bytes=%zu time=%.6f sec throughput=%.2f MiB/s\n",
           completed, sec, throughput);

    latency_print_stats(lt);

    /* Cleanup registered buffers */
    cleanup_registered_buffers(&cfg, &ring, block_sz);

    free(io_lens);
    io_uring_ring_cleanup(&ring);
    close_trace_marker();
    free(buf);
    close(fd);
    return error_code ? 1 : 0;
}
