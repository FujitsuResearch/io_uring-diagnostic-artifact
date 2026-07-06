#ifndef IO_BENCHMARK_COMMON_H
#define IO_BENCHMARK_COMMON_H

#include <time.h>
#include <sys/ioctl.h>
#include <linux/fs.h>

/**
 * Common utility functions
 */

/* High-resolution timestamp (nanoseconds) */
static inline unsigned long long now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (unsigned long long)ts.tv_sec * 1000000000ull + ts.tv_nsec;
}

/* Get block device size  */
static inline int get_blkdev_size(int fd, unsigned long long *size) {
    unsigned long long blk_size;
    if (ioctl(fd, BLKGETSIZE64, &blk_size) < 0) {
        return -1;
    }
    *size = blk_size;
    return 0;
}

#endif /* IO_BENCHMARK_COMMON_H */
