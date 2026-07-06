/* Latency measurement add-on */
#ifndef LATENCY_ADDON_H
#define LATENCY_ADDON_H

#include <stdlib.h>
#include <stdio.h>
#include <string.h>

/* For recording latency */
struct latency_tracker {
    unsigned long long *submit_times;
    unsigned long long *complete_times;
    size_t capacity;
    size_t count;
    int enabled;
};

static inline struct latency_tracker* latency_tracker_init(size_t capacity) {
    struct latency_tracker *lt = malloc(sizeof(*lt));
    if (!lt) return NULL;
    
    lt->enabled = getenv("MEASURE_LATENCY") != NULL;
    if (!lt->enabled) {
        lt->submit_times = NULL;
        lt->complete_times = NULL;
        lt->capacity = 0;
        lt->count = 0;
        return lt;
    }
    
    lt->submit_times = calloc(capacity, sizeof(unsigned long long));
    lt->complete_times = calloc(capacity, sizeof(unsigned long long));
    lt->capacity = capacity;
    lt->count = 0;
    
    if (!lt->submit_times || !lt->complete_times) {
        free(lt->submit_times);
        free(lt->complete_times);
        free(lt);
        return NULL;
    }
    
    printf("[Latency tracking enabled: %zu IOs]\n", capacity);
    return lt;
}

static inline void latency_record_submit(struct latency_tracker *lt, size_t idx, unsigned long long time_ns) {
    if (!lt->enabled || idx >= lt->capacity) return;
    lt->submit_times[idx] = time_ns;
}

static inline void latency_record_complete(struct latency_tracker *lt, size_t idx, unsigned long long time_ns) {
    if (!lt->enabled || idx >= lt->capacity) return;
    lt->complete_times[idx] = time_ns;
    lt->count++;
}

static int compare_double(const void *a, const void *b) {
    double diff = *(double*)a - *(double*)b;
    return (diff > 0) - (diff < 0);
}

static inline void latency_print_stats(struct latency_tracker *lt) {
    if (!lt->enabled || lt->count == 0) {
        free(lt->submit_times);
        free(lt->complete_times);
        free(lt);
        return;
    }
    
    // Build latency array (in microseconds)
    double *latencies = malloc(lt->capacity * sizeof(double));
    if (!latencies) {
        fprintf(stderr, "WARNING: Failed to allocate latency array\n");
        free(lt->submit_times);
        free(lt->complete_times);
        free(lt);
        return;
    }
    
    size_t valid = 0;
    
    for (size_t i = 0; i < lt->capacity; i++) {
        if (lt->complete_times[i] > 0 && lt->submit_times[i] > 0) {
            latencies[valid++] = (double)(lt->complete_times[i] - lt->submit_times[i]) / 1000.0;
        }
    }
    
    if (valid == 0) {
        free(latencies);
        free(lt->submit_times);
        free(lt->complete_times);
        free(lt);
        return;
    }
    
    // Sort
    qsort(latencies, valid, sizeof(double), compare_double);
    
    // Compute statistics
    double sum = 0, min = latencies[0], max = latencies[0];
    for (size_t i = 0; i < valid; i++) {
        sum += latencies[i];
        if (latencies[i] < min) min = latencies[i];
        if (latencies[i] > max) max = latencies[i];
    }
    double avg = sum / valid;
    // 0-based index: percentile position = (valid - 1) * (percentile / 100)
    double p50 = latencies[(size_t)((valid - 1) * 0.50)];
    double p90 = latencies[(size_t)((valid - 1) * 0.90)];
    double p95 = latencies[(size_t)((valid - 1) * 0.95)];
    double p99 = latencies[(size_t)((valid - 1) * 0.99)];
    double p999 = latencies[(size_t)((valid - 1) * 0.999)];
    
    printf("\n=== Latency Statistics (usec) ===\n");
    printf("  Valid IOs: %zu\n", valid);
    printf("  Average:   %.2f\n", avg);
    printf("  Min:       %.2f\n", min);
    printf("  p50:       %.2f\n", p50);
    printf("  p90:       %.2f\n", p90);
    printf("  p95:       %.2f\n", p95);
    printf("  p99:       %.2f\n", p99);
    printf("  p99.9:     %.2f\n", p999);
    printf("  Max:       %.2f\n", max);
    
    // Simple histogram
    printf("\n=== Latency Histogram ===\n");
    double buckets[] = {10, 50, 100, 200, 500, 1000, 2000, 5000, 10000};
    size_t num_buckets = sizeof(buckets) / sizeof(buckets[0]);
    size_t bucket_counts[sizeof(buckets) / sizeof(buckets[0]) + 1];
    memset(bucket_counts, 0, sizeof(bucket_counts));
    
    for (size_t i = 0; i < valid; i++) {
        size_t bucket = num_buckets;  // default: >=10ms
        for (size_t b = 0; b < num_buckets; b++) {
            if (latencies[i] < buckets[b]) {
                bucket = b;
                break;
            }
        }
        bucket_counts[bucket]++;
    }
    
    printf("  <10us:      %6zu (%.1f%%)\n", bucket_counts[0], 100.0 * bucket_counts[0] / valid);
    printf("  <50us:      %6zu (%.1f%%)\n", bucket_counts[1], 100.0 * bucket_counts[1] / valid);
    printf("  <100us:     %6zu (%.1f%%)\n", bucket_counts[2], 100.0 * bucket_counts[2] / valid);
    printf("  <200us:     %6zu (%.1f%%)\n", bucket_counts[3], 100.0 * bucket_counts[3] / valid);
    printf("  <500us:     %6zu (%.1f%%)\n", bucket_counts[4], 100.0 * bucket_counts[4] / valid);
    printf("  <1ms:       %6zu (%.1f%%)\n", bucket_counts[5], 100.0 * bucket_counts[5] / valid);
    printf("  <2ms:       %6zu (%.1f%%)\n", bucket_counts[6], 100.0 * bucket_counts[6] / valid);
    printf("  <5ms:       %6zu (%.1f%%)\n", bucket_counts[7], 100.0 * bucket_counts[7] / valid);
    printf("  <10ms:      %6zu (%.1f%%)\n", bucket_counts[8], 100.0 * bucket_counts[8] / valid);
    printf("  >=10ms:     %6zu (%.1f%%)\n", bucket_counts[9], 100.0 * bucket_counts[9] / valid);
    
    free(latencies);
    free(lt->submit_times);
    free(lt->complete_times);
    free(lt);
}

/* For multi-threaded use: aggregate latency data from all threads and print statistics */
static inline void latency_print_stats_mt(struct latency_tracker **lts, int num_threads) {
    if (!lts || num_threads <= 0) return;
    
    /* Validity check */
    int any_enabled = 0;
    for (int i = 0; i < num_threads; i++) {
        if (lts[i] && lts[i]->enabled) {
            any_enabled = 1;
            break;
        }
    }
    
    if (!any_enabled) {
        /* Cleanup */
        for (int i = 0; i < num_threads; i++) {
            if (lts[i]) {
                free(lts[i]->submit_times);
                free(lts[i]->complete_times);
                free(lts[i]);
            }
        }
        return;
    }
    
    /* Count total IOs across all threads */
    size_t total_capacity = 0;
    for (int i = 0; i < num_threads; i++) {
        if (lts[i] && lts[i]->enabled) {
            total_capacity += lts[i]->capacity;
        }
    }
    
    /* Build aggregated latency array */
    double *latencies = malloc(total_capacity * sizeof(double));
    if (!latencies) {
        fprintf(stderr, "WARNING: Failed to allocate latency array\\n");
        for (int i = 0; i < num_threads; i++) {
            if (lts[i]) {
                free(lts[i]->submit_times);
                free(lts[i]->complete_times);
                free(lts[i]);
            }
        }
        return;
    }
    
    size_t valid = 0;
    
    /* Aggregate latency data from all threads */
    for (int t = 0; t < num_threads; t++) {
        if (!lts[t] || !lts[t]->enabled) continue;
        
        for (size_t i = 0; i < lts[t]->capacity; i++) {
            if (lts[t]->complete_times[i] > 0 && lts[t]->submit_times[i] > 0) {
                latencies[valid++] = (double)(lts[t]->complete_times[i] - lts[t]->submit_times[i]) / 1000.0;
            }
        }
    }
    
    if (valid == 0) {
        free(latencies);
        for (int i = 0; i < num_threads; i++) {
            if (lts[i]) {
                free(lts[i]->submit_times);
                free(lts[i]->complete_times);
                free(lts[i]);
            }
        }
        return;
    }
    
    /* Sort */
    qsort(latencies, valid, sizeof(double), compare_double);
    
    /* Compute statistics */
    double sum = 0, min = latencies[0], max = latencies[0];
    for (size_t i = 0; i < valid; i++) {
        sum += latencies[i];
        if (latencies[i] < min) min = latencies[i];
        if (latencies[i] > max) max = latencies[i];
    }
    double avg = sum / valid;
    double p50 = latencies[(size_t)((valid - 1) * 0.50)];
    double p90 = latencies[(size_t)((valid - 1) * 0.90)];
    double p95 = latencies[(size_t)((valid - 1) * 0.95)];
    double p99 = latencies[(size_t)((valid - 1) * 0.99)];
    double p999 = latencies[(size_t)((valid - 1) * 0.999)];
    
    printf("\n=== Aggregated Latency Statistics (usec) ===\n");
    printf("  Valid IOs: %zu\n", valid);
    printf("  Average:   %.2f\n", avg);
    printf("  Min:       %.2f\n", min);
    printf("  p50:       %.2f\n", p50);
    printf("  p90:       %.2f\n", p90);
    printf("  p95:       %.2f\n", p95);
    printf("  p99:       %.2f\n", p99);
    printf("  p99.9:     %.2f\n", p999);
    printf("  Max:       %.2f\n", max);
    
    /* Simple histogram */
    printf("\n=== Latency Histogram ===\n");
    double buckets[] = {10, 50, 100, 200, 500, 1000, 2000, 5000, 10000};
    size_t num_buckets = sizeof(buckets) / sizeof(buckets[0]);
    size_t bucket_counts[sizeof(buckets) / sizeof(buckets[0]) + 1];
    memset(bucket_counts, 0, sizeof(bucket_counts));
    
    for (size_t i = 0; i < valid; i++) {
        size_t bucket = num_buckets;
        for (size_t b = 0; b < num_buckets; b++) {
            if (latencies[i] < buckets[b]) {
                bucket = b;
                break;
            }
        }
        bucket_counts[bucket]++;
    }
    
    printf("  <10us:      %6zu (%.1f%%)\n", bucket_counts[0], 100.0 * bucket_counts[0] / valid);
    printf("  <50us:      %6zu (%.1f%%)\n", bucket_counts[1], 100.0 * bucket_counts[1] / valid);
    printf("  <100us:     %6zu (%.1f%%)\n", bucket_counts[2], 100.0 * bucket_counts[2] / valid);
    printf("  <200us:     %6zu (%.1f%%)\n", bucket_counts[3], 100.0 * bucket_counts[3] / valid);
    printf("  <500us:     %6zu (%.1f%%)\n", bucket_counts[4], 100.0 * bucket_counts[4] / valid);
    printf("  <1ms:       %6zu (%.1f%%)\n", bucket_counts[5], 100.0 * bucket_counts[5] / valid);
    printf("  <2ms:       %6zu (%.1f%%)\n", bucket_counts[6], 100.0 * bucket_counts[6] / valid);
    printf("  <5ms:       %6zu (%.1f%%)\n", bucket_counts[7], 100.0 * bucket_counts[7] / valid);
    printf("  <10ms:      %6zu (%.1f%%)\n", bucket_counts[8], 100.0 * bucket_counts[8] / valid);
    printf("  >=10ms:     %6zu (%.1f%%)\n", bucket_counts[9], 100.0 * bucket_counts[9] / valid);
    
    free(latencies);
    
    /* Cleanup */
    for (int i = 0; i < num_threads; i++) {
        if (lts[i]) {
            free(lts[i]->submit_times);
            free(lts[i]->complete_times);
            free(lts[i]);
        }
    }
}

#endif /* LATENCY_ADDON_H */
