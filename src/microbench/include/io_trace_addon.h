/* Add-on for time-series IO tracing
 * - Records submit/complete events for each IO in chronological order
 * - Analysis use cases: bootstrap (95% CI), steady-state verification, drift detection
 *
 * Activation:
 *   USER_IO_TRACE=/path/to/trace.bin   (required)
 *   IO_TRACE_FORMAT=binary|csv        (optional; default=binary)
 *   IO_TRACE_SAMPLE_N=1|10|100...     (optional; default=1; records only when seq%N==0)
 *
 * Binary format uses fixed-length records. CSV format includes a header row.
 */
#ifndef IO_TRACE_ADDON_H
#define IO_TRACE_ADDON_H

#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <errno.h>
#include <unistd.h>
#include <fcntl.h>

#ifdef __cplusplus
extern "C" {
#endif

enum io_trace_format {
    IO_TRACE_FMT_BINARY = 0,
    IO_TRACE_FMT_CSV = 1,
};

enum io_trace_event_type {
    IO_TRACE_EV_SUBMIT = 0,
    IO_TRACE_EV_COMPLETE = 1,
    IO_TRACE_EV_TIMEOUT = 2,
};

#ifndef IO_TRACE_DEFAULT_BUF_BYTES
#define IO_TRACE_DEFAULT_BUF_BYTES (1u << 20) /* 1MiB */
#endif

struct io_trace_file_header_v1 {
    char magic[8];            /* "IOTRACE\0" */
    uint32_t version;         /* 1 */
    uint32_t record_size;     /* sizeof(io_trace_event_v1) */
    uint32_t format;          /* enum io_trace_format */
    uint32_t reserved;
};

struct io_trace_event_v1 {
    uint64_t ts_ns;           /* monotonic timestamp (ns) */
    uint64_t seq;             /* user_data / io index */
    int64_t off;              /* offset at submit time (0 if unknown) */
    uint32_t len;             /* length at submit time (0 if unknown) */
    int32_t res;              /* cqe->res at completion / timeout result */
    uint8_t type;             /* enum io_trace_event_type */
    uint8_t op;               /* 0=read, 1=write (as defined by caller) */
    uint16_t reserved2;
} __attribute__((packed));

struct io_trace_recorder {
    int enabled;
    int fd;
    enum io_trace_format fmt;
    uint32_t sample_n;

    uint8_t *buf;
    size_t buf_cap;
    size_t buf_len;

    uint64_t dropped_bytes;
};

static inline uint32_t io_trace_parse_u32_env(const char *name, uint32_t defval) {
    const char *v = getenv(name);
    if (!v || !*v)
        return defval;
    errno = 0;
    unsigned long x = strtoul(v, NULL, 0);
    if (errno != 0)
        return defval;
    if (x == 0)
        return defval;
    if (x > 0xffffffffUL)
        return 0xffffffffU;
    return (uint32_t)x;
}

static inline enum io_trace_format io_trace_parse_format_env(void) {
    const char *v = getenv("IO_TRACE_FORMAT");
    if (!v)
        return IO_TRACE_FMT_BINARY;
    if (!strcasecmp(v, "csv"))
        return IO_TRACE_FMT_CSV;
    if (!strcasecmp(v, "binary") || !strcasecmp(v, "bin"))
        return IO_TRACE_FMT_BINARY;
    return IO_TRACE_FMT_BINARY;
}

static inline int io_trace_flush(struct io_trace_recorder *tr) {
    if (!tr || !tr->enabled)
        return 0;
    if (tr->buf_len == 0)
        return 0;
    ssize_t wr = write(tr->fd, tr->buf, tr->buf_len);
    if (wr < 0) {
        tr->dropped_bytes += tr->buf_len;
        tr->buf_len = 0;
        return -1;
    }
    if ((size_t)wr < tr->buf_len) {
        tr->dropped_bytes += (tr->buf_len - (size_t)wr);
    }
    tr->buf_len = 0;
    return 0;
}

static inline void io_trace_close(struct io_trace_recorder *tr) {
    if (!tr)
        return;
    if (tr->enabled) {
        io_trace_flush(tr);
        if (tr->fd >= 0)
            close(tr->fd);
    }
    free(tr->buf);
    free(tr);
}

static inline struct io_trace_recorder *io_trace_init(void) {
    const char *path = getenv("USER_IO_TRACE");
    struct io_trace_recorder *tr = (struct io_trace_recorder *)calloc(1, sizeof(*tr));
    if (!tr)
        return NULL;

    tr->enabled = (path && *path);
    tr->fd = -1;
    tr->fmt = io_trace_parse_format_env();
    tr->sample_n = io_trace_parse_u32_env("IO_TRACE_SAMPLE_N", 1);

    if (!tr->enabled)
        return tr;

    tr->fd = open(path, O_CREAT | O_TRUNC | O_WRONLY | O_CLOEXEC, 0644);
    if (tr->fd < 0) {
        fprintf(stderr, "[io_trace] open(%s) failed: %s\n", path, strerror(errno));
        tr->enabled = 0;
        return tr;
    }

    tr->buf_cap = (size_t)io_trace_parse_u32_env("IO_TRACE_BUF_BYTES", IO_TRACE_DEFAULT_BUF_BYTES);
    if (tr->buf_cap < 4096)
        tr->buf_cap = 4096;
    tr->buf = (uint8_t *)malloc(tr->buf_cap);
    if (!tr->buf) {
        fprintf(stderr, "[io_trace] malloc(buf) failed\n");
        close(tr->fd);
        tr->fd = -1;
        tr->enabled = 0;
        return tr;
    }

    if (tr->fmt == IO_TRACE_FMT_CSV) {
        const char *hdr = "ts_ns,seq,type,op,off,len,res\n";
        ssize_t wr0 = write(tr->fd, hdr, strlen(hdr));
        (void)wr0;
    } else {
        struct io_trace_file_header_v1 h;
        memset(&h, 0, sizeof(h));
        memcpy(h.magic, "IOTRACE\0", 8);
        h.version = 1;
        h.record_size = (uint32_t)sizeof(struct io_trace_event_v1);
        h.format = (uint32_t)tr->fmt;
        ssize_t wr1 = write(tr->fd, &h, sizeof(h));
        (void)wr1;
    }

    fprintf(stderr, "[io_trace] enabled path=%s format=%s sample_n=%u\n",
            path, (tr->fmt == IO_TRACE_FMT_CSV) ? "csv" : "binary", tr->sample_n);
    return tr;
}

static inline void io_trace_emit_binary(struct io_trace_recorder *tr, const struct io_trace_event_v1 *ev) {
    if (tr->buf_len + sizeof(*ev) > tr->buf_cap)
        io_trace_flush(tr);
    if (sizeof(*ev) > tr->buf_cap) {
        /* extremely small buffer: direct write */
        ssize_t wr2 = write(tr->fd, ev, sizeof(*ev));
        (void)wr2;
        return;
    }
    memcpy(tr->buf + tr->buf_len, ev, sizeof(*ev));
    tr->buf_len += sizeof(*ev);
}

static inline void io_trace_emit_csv(struct io_trace_recorder *tr, const struct io_trace_event_v1 *ev) {
    char line[256];
    int n = snprintf(line, sizeof(line), "%llu,%llu,%u,%u,%lld,%u,%d\n",
                     (unsigned long long)ev->ts_ns,
                     (unsigned long long)ev->seq,
                     (unsigned)ev->type,
                     (unsigned)ev->op,
                     (long long)ev->off,
                     (unsigned)ev->len,
                     (int)ev->res);
    if (n <= 0)
        return;
    size_t nn = (size_t)n;
    if (tr->buf_len + nn > tr->buf_cap)
        io_trace_flush(tr);
    if (nn > tr->buf_cap) {
        ssize_t wr3 = write(tr->fd, line, nn);
        (void)wr3;
        return;
    }
    memcpy(tr->buf + tr->buf_len, line, nn);
    tr->buf_len += nn;
}

static inline void io_trace_record(struct io_trace_recorder *tr,
                                  uint8_t type,
                                  uint64_t ts_ns,
                                  uint64_t seq,
                                  int64_t off,
                                  uint32_t len,
                                  int32_t res,
                                  uint8_t op) {
    if (!tr || !tr->enabled)
        return;
    if (tr->sample_n > 1 && (seq % tr->sample_n) != 0)
        return;

    struct io_trace_event_v1 ev;
    memset(&ev, 0, sizeof(ev));
    ev.ts_ns = ts_ns;
    ev.seq = seq;
    ev.off = off;
    ev.len = len;
    ev.res = res;
    ev.type = type;
    ev.op = op;

    if (tr->fmt == IO_TRACE_FMT_CSV)
        io_trace_emit_csv(tr, &ev);
    else
        io_trace_emit_binary(tr, &ev);
}

#ifdef __cplusplus
}
#endif

#endif /* IO_TRACE_ADDON_H */
