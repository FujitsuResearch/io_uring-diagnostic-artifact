#ifndef IO_URING_HELPERS_H
#define IO_URING_HELPERS_H

#include <string.h>
#include <time.h>
#include <sys/syscall.h>
#include <sys/mman.h>
#include <linux/io_uring.h>

/* Wrapper functions for io_uring system calls */

static inline int io_uring_setup(unsigned entries, struct io_uring_params *p) {
    return syscall(__NR_io_uring_setup, entries, p);
}

static inline int io_uring_enter(int fd, unsigned to_submit, unsigned min_complete, unsigned flags) {
    return syscall(__NR_io_uring_enter, fd, to_submit, min_complete, flags, NULL, 0);
}

/* io_uring ring structure */

struct io_uring_ring {
    int ring_fd;
    struct io_uring_params params;
    
    /* mmap-ed regions */
    void *sq_ptr;
    void *cq_ptr;
    struct io_uring_sqe *sqes;
    int sring_sz;
    int cring_sz;
    
    /* SQ (Submission Queue) pointers */
    unsigned *sq_head;
    unsigned *sq_tail;
    unsigned *sq_mask;
    unsigned *sq_ring_entries;
    unsigned *sq_flags;
    unsigned *sq_dropped;
    unsigned *sq_array;
    
    /* CQ (Completion Queue) pointers */
    unsigned *cq_head;
    unsigned *cq_tail;
    unsigned *cq_mask;
    unsigned *cq_ring_entries;
    unsigned *cq_overflow;
    unsigned *cq_flags;
    struct io_uring_cqe *cqes;
};

/* Internal function: common initialisation steps after setup */
static inline int io_uring_ring_mmap_and_init(struct io_uring_ring *ring) {
    /* Calculate ring buffer sizes */
    ring->sring_sz = ring->params.sq_off.array + ring->params.sq_entries * sizeof(unsigned);
    ring->cring_sz = ring->params.cq_off.cqes + ring->params.cq_entries * sizeof(struct io_uring_cqe);
    
    /* Handle SINGLE_MMAP */
    if (ring->params.features & IORING_FEAT_SINGLE_MMAP) {
        if (ring->sring_sz > ring->cring_sz)
            ring->cring_sz = ring->sring_sz;
        else
            ring->sring_sz = ring->cring_sz;
    }
    
    /* Map the SQ ring */
    ring->sq_ptr = mmap(0, ring->sring_sz, PROT_READ | PROT_WRITE,
                        MAP_SHARED | MAP_POPULATE, ring->ring_fd, IORING_OFF_SQ_RING);
    if (ring->sq_ptr == MAP_FAILED) {
        close(ring->ring_fd);
        return -1;
    }
    
    /* Map the CQ ring */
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
    
    /* Map the SQE array */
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
    
    /* Initialise SQ pointers */
    ring->sq_head = (unsigned *)((char *)ring->sq_ptr + ring->params.sq_off.head);
    ring->sq_tail = (unsigned *)((char *)ring->sq_ptr + ring->params.sq_off.tail);
    ring->sq_mask = (unsigned *)((char *)ring->sq_ptr + ring->params.sq_off.ring_mask);
    ring->sq_ring_entries = (unsigned *)((char *)ring->sq_ptr + ring->params.sq_off.ring_entries);
    ring->sq_flags = (unsigned *)((char *)ring->sq_ptr + ring->params.sq_off.flags);
    ring->sq_dropped = (unsigned *)((char *)ring->sq_ptr + ring->params.sq_off.dropped);
    ring->sq_array = (unsigned *)((char *)ring->sq_ptr + ring->params.sq_off.array);
    
    /* Initialise CQ pointers */
    ring->cq_head = (unsigned *)((char *)ring->cq_ptr + ring->params.cq_off.head);
    ring->cq_tail = (unsigned *)((char *)ring->cq_ptr + ring->params.cq_off.tail);
    ring->cq_mask = (unsigned *)((char *)ring->cq_ptr + ring->params.cq_off.ring_mask);
    ring->cq_ring_entries = (unsigned *)((char *)ring->cq_ptr + ring->params.cq_off.ring_entries);
    ring->cq_overflow = (unsigned *)((char *)ring->cq_ptr + ring->params.cq_off.overflow);
    ring->cq_flags = (unsigned *)((char *)ring->cq_ptr + ring->params.cq_off.flags);
    ring->cqes = (struct io_uring_cqe *)((char *)ring->cq_ptr + ring->params.cq_off.cqes);
    
    return 0;
}

/* Initialise an io_uring ring (flags version) */
static inline int io_uring_ring_init(struct io_uring_ring *ring, unsigned entries, unsigned flags) {
    memset(ring, 0, sizeof(*ring));
    ring->params.flags = flags;
    
    ring->ring_fd = io_uring_setup(entries, &ring->params);
    if (ring->ring_fd < 0) {
        return -1;
    }
    
    return io_uring_ring_mmap_and_init(ring);
}

/* Initialise an io_uring ring (params version: for SQPOLL) */
static inline int io_uring_ring_init_params(struct io_uring_ring *ring, unsigned entries, struct io_uring_params *params) {
    memset(ring, 0, sizeof(*ring));
    ring->params = *params;
    
    ring->ring_fd = io_uring_setup(entries, &ring->params);
    if (ring->ring_fd < 0) {
        return -1;
    }
    
    return io_uring_ring_mmap_and_init(ring);
}

/* Tear down an io_uring ring */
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

/* Statistics helpers */

/* Get the number of dropped entries in the SQ */
static inline unsigned io_uring_sq_dropped(struct io_uring_ring *ring) {
    return *ring->sq_dropped;
}

/* Get the number of overflow events in the CQ */
static inline unsigned io_uring_cq_overflow(struct io_uring_ring *ring) {
    return *ring->cq_overflow;
}

/* Get the number of pending (unsubmitted) entries in the SQ */
static inline unsigned io_uring_sq_ready(struct io_uring_ring *ring) {
    return *ring->sq_tail - *ring->sq_head;
}

/* Get the number of available (unreaped) events in the CQ */
static inline unsigned io_uring_cq_ready(struct io_uring_ring *ring) {
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    return *ring->cq_tail - *ring->cq_head;
}

/* Get the number of free entries remaining in the SQ */
static inline unsigned io_uring_sq_space_left(struct io_uring_ring *ring) {
    return ring->params.sq_entries - (*ring->sq_tail - *ring->sq_head);
}

#endif /* IO_URING_HELPERS_H */
