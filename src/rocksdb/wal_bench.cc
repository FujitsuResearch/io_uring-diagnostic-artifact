// wal_bench.cc
//
// Phase 2 Batch Sweep – RocksDB WAL Plugin Experiment
//
// Purpose:
//   - Compares the per-Put experiment (sync=true per Put) in phase1_main.cc
//     against batched writes using WriteBatch.
//   - sync=true is applied at the batch boundary (db->Write()).
//   - Sweeps batch_size (8 / 32 / 64), focusing on value_size >= 4 KiB.
//   - Comparison targets: default / direct_wal_fs / uring_wal_fs (multiple sub-modes)
//
// Measurement unit:
//   - 1 trial = 1 call to db->Write(batch) (= batch_size Puts)
//   - Latency is measured per-batch; p50/p95/p99 are reported
//   - Throughput is recorded as both puts/s (= batches/s × batch_size) and batches/s
//
// Fixed experiment options (SNIA Steady State compliant):
//   wal_bytes_per_sync=0, manual_wal_flush=false,
//   use_direct_reads=false, use_direct_io_for_flush_and_compaction=false,
//   disable_auto_compactions=true, write_buffer_size=4GB (no memtable flush),
//   recycle_log_file_num=0,
//   wal_dir=/mnt/rocksdb_wal/wal (or --wal-dir),
//   db_path=/mnt/tmpfs_rocksdb/rocksdb_db (or --db-path)
//
// Usage:
//   ./wal_bench [--systems default,direct,uring[,uring_sqpoll,...]]
//                       [--batch-sizes 8,32,64]
//                       [--threads 1,4]
//                       [--value-sizes 4096,16384]
//                       [--batches-per-thread 500]
//                       [--repeats 5]
//                       [--db-path /mnt/tmpfs_rocksdb/rocksdb_db]
//                       [--wal-dir /mnt/rocksdb_wal/wal]
//                       [--output batch_results.csv]
//                       [--seed 42]
//                       [--no-shuffle]
//                       [--dry-run]
//                       [--help]
//
// Build: see plugin/Makefile

#include <atomic>
#include <barrier>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <memory>
#include <mutex>
#include <random>
#include <sched.h>
#include <shared_mutex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>
#include <algorithm>
#include <numeric>

#include "rocksdb/db.h"
#include "rocksdb/env.h"
#include "rocksdb/file_system.h"
#include "rocksdb/options.h"
#include "rocksdb/slice.h"
#include "rocksdb/status.h"
#include "rocksdb/write_batch.h"

#include "rocksdb/plugin/direct_wal_fs/direct_wal_fs.h"
#include "rocksdb/plugin/uring_wal_fs/uring_wal_fs.h"

namespace fs = std::filesystem;
using namespace rocksdb;
using namespace rocksdb::plugin;

// ============================================================================
// CounterFS  (same implementation as phase1_main.cc)
//   FileSystemWrapper that intercepts both NewWritableFile (for open-time
//   counters) and every subsequent FSWritableFile operation (Append, Flush,
//   Sync, Fsync, Close, Truncate, RangeSync, Allocate) so that per-op plugin
//   counters are captured even when RocksDB passes nullptr as IODebugContext.
// ============================================================================
class CounterFS : public FileSystemWrapper {
 public:
  class CounterFile : public FSWritableFileOwnerWrapper {
   public:
    CounterFile(std::unique_ptr<FSWritableFile> base, IODebugContext* dbg)
        : FSWritableFileOwnerWrapper(std::move(base)), dbg_(dbg) {}

    IOStatus Append(const Slice& data, const IOOptions& opts,
                    IODebugContext*) override {
      return target()->Append(data, opts, dbg_);
    }
    IOStatus Append(const Slice& data, const IOOptions& opts,
                    const DataVerificationInfo& vi,
                    IODebugContext*) override {
      return target()->Append(data, opts, vi, dbg_);
    }
    IOStatus PositionedAppend(const Slice& data, uint64_t offset,
                              const IOOptions& opts,
                              IODebugContext*) override {
      return target()->PositionedAppend(data, offset, opts, dbg_);
    }
    IOStatus PositionedAppend(const Slice& data, uint64_t offset,
                              const IOOptions& opts,
                              const DataVerificationInfo& vi,
                              IODebugContext*) override {
      return target()->PositionedAppend(data, offset, opts, vi, dbg_);
    }
    IOStatus Flush(const IOOptions& opts, IODebugContext*) override {
      return target()->Flush(opts, dbg_);
    }
    IOStatus Sync(const IOOptions& opts, IODebugContext*) override {
      return target()->Sync(opts, dbg_);
    }
    IOStatus Fsync(const IOOptions& opts, IODebugContext*) override {
      return target()->Fsync(opts, dbg_);
    }
    IOStatus Close(const IOOptions& opts, IODebugContext*) override {
      return target()->Close(opts, dbg_);
    }
    IOStatus Truncate(uint64_t size, const IOOptions& opts,
                      IODebugContext*) override {
      return target()->Truncate(size, opts, dbg_);
    }
    IOStatus RangeSync(uint64_t off, uint64_t n, const IOOptions& opts,
                       IODebugContext*) override {
      return target()->RangeSync(off, n, opts, dbg_);
    }
    IOStatus Allocate(uint64_t off, uint64_t n, const IOOptions& opts,
                      IODebugContext*) override {
      return target()->Allocate(off, n, opts, dbg_);
    }
    uint64_t GetFileSize(const IOOptions& opts, IODebugContext*) override {
      return target()->GetFileSize(opts, dbg_);
    }
    void PrepareWrite(size_t offset, size_t len, const IOOptions& opts,
                      IODebugContext*) override {
      target()->PrepareWrite(offset, len, opts, dbg_);
    }

   private:
    IODebugContext* dbg_;
  };

  explicit CounterFS(std::shared_ptr<FileSystem> base)
      : FileSystemWrapper(std::move(base)) {}

  const char* Name() const override { return "CounterFS"; }

  IOStatus NewWritableFile(const std::string& fname,
                           const FileOptions& file_opts,
                           std::unique_ptr<FSWritableFile>* result,
                           IODebugContext* outer_dbg) override {
    IODebugContext local_dbg;
    IOStatus s = target()->NewWritableFile(fname, file_opts, result, &local_dbg);
    {
      std::lock_guard<std::mutex> lk(mu_);
      for (auto& kv : local_dbg.counters) accumulated_[kv.first] += kv.second;
      if (!local_dbg.msg.empty()) last_msg_ = local_dbg.msg;
    }
    if (s.ok() && result->get() != nullptr) {
      *result = std::make_unique<CounterFile>(std::move(*result), &shared_dbg_);
    }
    if (outer_dbg) {
      std::lock_guard<std::shared_mutex> lk(outer_dbg->mutex);
      for (auto& kv : local_dbg.counters)
        outer_dbg->counters[kv.first] += kv.second;
      if (!local_dbg.msg.empty()) outer_dbg->msg = local_dbg.msg;
    }
    return s;
  }

  uint64_t Get(const std::string& key) const {
    uint64_t total = 0;
    {
      std::lock_guard<std::mutex> lk(mu_);
      auto it = accumulated_.find(key);
      if (it != accumulated_.end()) total += it->second;
    }
    {
      std::shared_lock<std::shared_mutex> slk(shared_dbg_.mutex);
      auto it = shared_dbg_.counters.find(key);
      if (it != shared_dbg_.counters.end()) total += it->second;
    }
    return total;
  }

  std::map<std::string, uint64_t> All() const {
    std::map<std::string, uint64_t> result;
    {
      std::lock_guard<std::mutex> lk(mu_);
      result = accumulated_;
    }
    {
      std::shared_lock<std::shared_mutex> slk(shared_dbg_.mutex);
      for (auto& kv : shared_dbg_.counters) result[kv.first] += kv.second;
    }
    return result;
  }

  void Reset() {
    {
      std::lock_guard<std::mutex> lk(mu_);
      accumulated_.clear();
      last_msg_.clear();
    }
    {
      std::lock_guard<std::shared_mutex> slk(shared_dbg_.mutex);
      shared_dbg_.counters.clear();
      shared_dbg_.msg.clear();
    }
  }

  std::string LastMsg() const {
    std::lock_guard<std::mutex> lk(mu_);
    return last_msg_;
  }

 private:
  mutable std::mutex mu_;
  mutable IODebugContext shared_dbg_;
  std::map<std::string, uint64_t> accumulated_;
  std::string last_msg_;
};

// ============================================================================
// SystemKind + SystemSpec
//
// SystemSpec represents a single comparison target (system).
// Uring variants can represent multiple sub-modes by populating UringWalFsConfig.
// ============================================================================
enum class SystemKind { kDefault, kDirect, kUring };

struct SystemSpec {
  std::string      name;          // Name shown in CSV / console output
  SystemKind       kind;
  UringWalFsConfig uring_config;  // Used only when kind == kUring
};

// --- String name → SystemSpec preset -------------------------------------
// Supported names:
//   default               Standard buffered WAL
//   direct                O_DIRECT + pwrite/fsync
//   uring                 io_uring, interrupt completion (flags=0)
//   uring_sqpoll          io_uring + IORING_SETUP_SQPOLL  (kernel SQ poll thread)
//   uring_iopoll          io_uring + IORING_SETUP_IOPOLL  (completion polling; NVMe only)
//   uring_sqpoll_iopoll   Combination of SQPOLL + IOPOLL
static SystemSpec MakeSystemSpec(const std::string& token) {
  if (token == "default")
    return {"default", SystemKind::kDefault, {}};
  if (token == "direct")
    return {"direct",  SystemKind::kDirect,  {}};
  if (token == "uring")
    return {"uring",   SystemKind::kUring,   {}};
  if (token == "uring_sqpoll") {
    UringWalFsConfig cfg;
    cfg.flags = IORING_SETUP_SQPOLL;
    return {"uring_sqpoll", SystemKind::kUring, cfg};
  }
  if (token == "uring_iopoll") {
    UringWalFsConfig cfg;
    cfg.flags = IORING_SETUP_IOPOLL;
    return {"uring_iopoll", SystemKind::kUring, cfg};
  }
  if (token == "uring_sqpoll_iopoll") {
    UringWalFsConfig cfg;
    cfg.flags = IORING_SETUP_SQPOLL | IORING_SETUP_IOPOLL;
    return {"uring_sqpoll_iopoll", SystemKind::kUring, cfg};
  }
  fprintf(stderr, "Unknown system: %s\n", token.c_str());
  fprintf(stderr, "Supported: default, direct, uring, uring_sqpoll, uring_iopoll, uring_sqpoll_iopoll\n");
  exit(1);
}

// ============================================================================
// Config
// ============================================================================
struct Config {
  std::vector<SystemSpec> systems = {
      MakeSystemSpec("default"),
      MakeSystemSpec("direct"),
      MakeSystemSpec("uring"),
  };
  std::vector<int>    batch_sizes        = {8, 32, 64};
  std::vector<int>    thread_counts      = {1, 4};
  std::vector<size_t> value_sizes        = {4096, 16384};
  int    batches_per_thread = 500;   // Write() calls per worker thread per run
  int    repeats            = 5;
  std::string db_path       = "/mnt/tmpfs_rocksdb/rocksdb_db";
  std::string wal_dir       = "/mnt/rocksdb_wal/wal";  // WAL-only path (NVMe)
  std::string output        = "batch_results.csv";
  uint32_t seed             = 42;
  bool shuffle              = true;
  bool dry_run              = false;
  bool affinity_enabled     = false;  // CPU affinity pinning
  int  affinity_base        = 0;      // Starting CPU core for workers
  int  sqpoll_cpu           = -1;     // CPU for sqpoll kthread (-1 = auto)
};

// ============================================================================
// Condition
//   One logical benchmark cell: (sys × batch_size × threads × value_size × repeat)
// ============================================================================
struct Condition {
  SystemSpec sys;
  int        batch_size;
  int        threads;
  size_t     value_size;
  int        repeat;
};

// ============================================================================
// RunResult
// ============================================================================
struct RunResult {
  int           run_idx              = 0;
  Condition     cond                 = {MakeSystemSpec("default"), 8, 1, 4096, 1};
  int           batches_per_thread   = 0;
  bool          success              = false;
  std::string   error;
  // total completed batch Write() calls across all threads
  int           batches_actual       = 0;
  // total puts = batches_actual × batch_size
  int64_t       puts_actual          = 0;
  double        elapsed_sec          = 0.0;
  // throughput expressed as puts/s (primary comparison axis)
  double        throughput_puts_sec  = 0.0;
  // throughput expressed as batches/s (secondary; reflects sync overhead rate)
  double        throughput_batches_sec = 0.0;
  // per-batch latency percentiles (μs)
  double        p50_us               = 0.0;
  double        p90_us               = 0.0;
  double        p95_us               = 0.0;
  double        p99_us               = 0.0;
  double        p999_us              = 0.0;
  std::map<std::string, uint64_t> counters;
};

// ============================================================================
// Helpers
// ============================================================================
std::shared_ptr<FileSystem> MakePluginFS(const SystemSpec& spec, int sqpoll_cpu) {
  auto base = FileSystem::Default();
  if (spec.kind == SystemKind::kDirect)
    return std::shared_ptr<FileSystem>(NewDirectWalFS(base));
  if (spec.kind == SystemKind::kUring) {
    auto cfg = spec.uring_config;
    if (sqpoll_cpu >= 0) {
      cfg.sq_thread_cpu = sqpoll_cpu;
    }
    return std::shared_ptr<FileSystem>(NewUringWalFS(base, &cfg));
  }
  return base;
}

double Percentile(const std::vector<int64_t>& sorted, double p) {
  if (sorted.empty()) return 0.0;
  double idx  = p / 100.0 * (static_cast<double>(sorted.size()) - 1.0);
  size_t lo   = static_cast<size_t>(idx);
  size_t hi   = (lo + 1 < sorted.size()) ? lo + 1 : lo;
  double frac = idx - static_cast<double>(lo);
  return sorted[lo] * (1.0 - frac) + sorted[hi] * frac;
}

static uint64_t C(const std::map<std::string, uint64_t>& m, const char* key) {
  auto it = m.find(key);
  return it != m.end() ? it->second : 0;
}

static uint64_t DirectErrors(const std::map<std::string, uint64_t>& c) {
  uint64_t total = 0;
  for (const char* k : {
        "direct_wal_fs.write_errors",
        "direct_wal_fs.short_writes",
        "direct_wal_fs.flush_errors",
        "direct_wal_fs.append_errors",
        "direct_wal_fs.sync_errors",
        "direct_wal_fs.truncate_errors",
        "direct_wal_fs.open_failed",
      }) {
    auto it = c.find(k);
    if (it != c.end()) total += it->second;
  }
  return total;
}

static uint64_t UringErrors(const std::map<std::string, uint64_t>& c) {
  uint64_t total = 0;
  for (const char* k : {
        "uring_wal_fs.completion_write_errors",
        "uring_wal_fs.completion_short_writes",
        "uring_wal_fs.completion_fsync_errors",
        "uring_wal_fs.completion_errors",
        "uring_wal_fs.truncate_errors",
        "uring_wal_fs.sync_errors",
        "uring_wal_fs.open_failed",
      }) {
    auto it = c.find(k);
    if (it != c.end()) total += it->second;
  }
  return total;
}

// ============================================================================
// BatchWriterWorker
//
//   What one worker thread does:
//     1. Wait at barrier until all threads are ready, then start writing
//     2. Loop batches_per_thread times, constructing a WriteBatch each iteration
//     3. Append batch_size Puts, then call db->Write(wo, &batch)
//     4. Set WriteOptions::sync = true at the batch boundary (per-batch sync, not per-Put)
//     5. Record the latency of each Write() into out_latencies_us
// ============================================================================
static void BatchWriterWorker(DB*                    db,
                               int                    thread_id,
                               int                    batches_per_thread,
                               int                    batch_size,
                               const std::string&     value,
                               uint64_t               rng_seed,
                               std::barrier<>&        ready,
                               std::atomic<bool>&     failure,
                               std::vector<int64_t>&  out_latencies_us,
                               int                    affinity_base,
                               bool                   affinity_enabled) {
  // --- CPU affinity configuration (Linux) ---
  #ifdef __linux__
  if (affinity_enabled) {
    cpu_set_t cpuset;
    CPU_ZERO(&cpuset);
    int num_cpus = static_cast<int>(std::thread::hardware_concurrency());
    int target_cpu = (affinity_base + thread_id) % num_cpus;
    CPU_SET(target_cpu, &cpuset);
    if (pthread_setaffinity_np(pthread_self(), sizeof(cpu_set_t), &cpuset) != 0) {
      perror("[WARN] pthread_setaffinity_np failed");
      // Continue anyway; affinity is advisory
    }
  }
  #endif

  const uint64_t kGoldenRatio = 0x9e3779b97f4a7c15ULL;
  std::mt19937_64 rng(rng_seed ^ (static_cast<uint64_t>(thread_id) * kGoldenRatio));
  std::uniform_int_distribution<uint64_t> dist;

  // sync=true is applied at the batch boundary only (per-batch sync)
  WriteOptions wo;
  // wo.sync       = true; // sweep_20260415_174644
  wo.sync       = false;
  wo.disableWAL = false;

  out_latencies_us.reserve(batches_per_thread);

  ready.arrive_and_wait();

  char key_buf[17];
  for (int b = 0; b < batches_per_thread; ++b) {
    if (failure.load(std::memory_order_relaxed)) break;

    // Append batch_size Puts to the WriteBatch
    WriteBatch batch;
    for (int k = 0; k < batch_size; ++k) {
      snprintf(key_buf, sizeof(key_buf), "%016llx",
               static_cast<unsigned long long>(dist(rng)));
      batch.Put(Slice(key_buf, 16), value);
    }

    // Write with sync=true at the batch boundary; this is where fsync/fdatasync is issued
    auto t0 = std::chrono::steady_clock::now();
    Status s = db->Write(wo, &batch);
    auto t1 = std::chrono::steady_clock::now();

    if (!s.ok()) {
      failure.store(true, std::memory_order_relaxed);
      break;
    }
    out_latencies_us.push_back(
        std::chrono::duration_cast<std::chrono::microseconds>(t1 - t0).count());
  }
}

// ============================================================================
// RunBenchmark
// ============================================================================
static RunResult RunBenchmark(int                               run_idx,
                              const Condition&                  cond,
                              const Config&                     cfg,
                              const std::shared_ptr<CounterFS>& counter_fs) {
  RunResult result;
  result.run_idx           = run_idx;
  result.cond              = cond;
  result.batches_per_thread = cfg.batches_per_thread;

  const std::string db_path =
      cfg.db_path + "_" + cond.sys.name +
      "_b" + std::to_string(cond.batch_size) +
      "_t" + std::to_string(cond.threads) +
      "_v" + std::to_string(cond.value_size) +
      "_r" + std::to_string(cond.repeat) +
      "_" + std::to_string(getpid());

  fs::remove_all(db_path);

  // Clean WAL directory before DB::Open (all modes that use a dedicated wal_dir)
  if (!cfg.wal_dir.empty()) {
    if (fs::exists(cfg.wal_dir)) {
      for (auto& entry : fs::directory_iterator(cfg.wal_dir)) {
        fs::remove(entry.path());
      }
    }
  }

  Options opts;
  opts.create_if_missing                      = true;
  opts.wal_bytes_per_sync                     = 0;
  opts.manual_wal_flush                       = false;
  opts.use_direct_reads                       = false;
  opts.use_direct_io_for_flush_and_compaction = false;
  opts.disable_auto_compactions               = true;
  opts.write_buffer_size                      = 4ULL << 30;  // 4 GiB: prevents memtable flush across all test conditions
  opts.recycle_log_file_num                   = 0;
  opts.wal_dir                                = cfg.wal_dir;  // WAL-only NVMe path for all modes (avoids tmpfs capacity issues)

  std::unique_ptr<Env> custom_env;
  if (cond.sys.kind != SystemKind::kDefault) {
    counter_fs->Reset();
    custom_env = NewCompositeEnv(counter_fs);
    opts.env = custom_env.get();
  }

  DB* db = nullptr;
  Status s = DB::Open(opts, db_path, &db);
  if (!s.ok()) {
    result.success = false;
    result.error   = "DB::Open failed: " + s.ToString();
    fs::remove_all(db_path);
    return result;
  }

  const std::string value(cond.value_size, 'V');

  const uint64_t rng_seed =
      static_cast<uint64_t>(cfg.seed) * 1000003ULL +
      static_cast<uint64_t>(run_idx)  * 999983ULL;

  std::vector<std::vector<int64_t>> thread_latencies(cond.threads);
  std::atomic<bool> failure{false};

  std::barrier<> ready(cond.threads + 1);

  std::vector<std::thread> threads;
  threads.reserve(cond.threads);
  for (int t = 0; t < cond.threads; ++t) {
    threads.emplace_back(BatchWriterWorker,
                         db, t,
                         cfg.batches_per_thread,
                         cond.batch_size,
                         std::cref(value),
                         rng_seed,
                         std::ref(ready),
                         std::ref(failure),
                         std::ref(thread_latencies[t]),
                         cfg.affinity_base,
                         cfg.affinity_enabled);
  }

  ready.arrive_and_wait();
  auto wall_t0 = std::chrono::steady_clock::now();

  for (auto& thr : threads) thr.join();
  auto wall_t1 = std::chrono::steady_clock::now();

  delete db;
  db = nullptr;
  custom_env.reset();
  fs::remove_all(db_path);

  if (failure.load()) {
    result.success = false;
    result.error   = "Write error during benchmark run";
    return result;
  }

  // ---- Aggregate latencies (per-batch) -----------------------------------
  std::vector<int64_t> all_latencies;
  all_latencies.reserve(cond.threads * cfg.batches_per_thread);
  for (auto& v : thread_latencies)
    all_latencies.insert(all_latencies.end(), v.begin(), v.end());
  std::sort(all_latencies.begin(), all_latencies.end());

  const double elapsed_sec =
      std::chrono::duration<double>(wall_t1 - wall_t0).count();
  const int batches_actual = static_cast<int>(all_latencies.size());
  const int64_t puts_actual =
      static_cast<int64_t>(batches_actual) * cond.batch_size;

  result.success               = true;
  result.batches_actual        = batches_actual;
  result.puts_actual           = puts_actual;
  result.elapsed_sec           = elapsed_sec;
  result.throughput_puts_sec   =
      (elapsed_sec > 0.0) ? static_cast<double>(puts_actual) / elapsed_sec : 0.0;
  result.throughput_batches_sec =
      (elapsed_sec > 0.0) ? static_cast<double>(batches_actual) / elapsed_sec : 0.0;
  result.p50_us                = Percentile(all_latencies, 50.0);
  result.p90_us                = Percentile(all_latencies, 90.0);
  result.p95_us                = Percentile(all_latencies, 95.0);
  result.p99_us                = Percentile(all_latencies, 99.0);
  result.p999_us               = Percentile(all_latencies, 99.9);

  if (cond.sys.kind != SystemKind::kDefault)
    result.counters = counter_fs->All();

  return result;
}

// ============================================================================
// CSV output
//
// Columns:
//   run_idx, mode, batch_size, threads, value_size_bytes, batches_per_thread,
//   batches_actual, puts_actual, elapsed_sec,
//   throughput_puts_sec, throughput_batches_sec,
//   p50_us, p90_us, p95_us, p99_us, p999_us,
//   (direct plugin counters identical to phase1)
//   (uring plugin counters identical to phase1)
// ============================================================================
static const char* kCsvHeader =
    "run_idx,mode,batch_size,threads,value_size_bytes,batches_per_thread,"
    "batches_actual,puts_actual,elapsed_sec,"
    "throughput_puts_sec,throughput_batches_sec,"
    "p50_us,p90_us,p95_us,p99_us,p999_us,"
    // direct
    "d_using_direct,d_append_calls,d_append_bytes,d_flush_calls,"
    "d_sync_calls,d_fsync_calls,d_range_sync_ignored,d_non_wal,"
    "d_logical_bytes,d_padded_write_bytes,"
    "d_truncate_calls,d_tail_restore_calls,d_buffer_alloc_calls,d_errors,"
    // uring
    "u_using_uring,u_append_calls,u_append_bytes,u_flush_calls,"
    "u_sync_calls,u_fsync_calls,u_range_sync_ignored,u_non_wal,"
    "u_logical_bytes,u_padded_write_bytes,"
    "u_truncate_calls,u_tail_restore_calls,u_enqueued_writes,"
    "u_submit_and_wait_calls,u_harvest_calls,u_buffer_pool_waits,"
    "u_not_initialized,u_errors\n";

static void WriteCsvRow(std::ostream& out, const RunResult& r) {
  const auto& c = r.counters;
  out << std::fixed << std::setprecision(6);

  out << r.run_idx                        << ","
      << r.cond.sys.name                  << ","
      << r.cond.batch_size               << ","
      << r.cond.threads                  << ","
      << r.cond.value_size               << ","
      << r.batches_per_thread            << ","
      << r.batches_actual                << ","
      << r.puts_actual                   << ","
      << r.elapsed_sec                   << ","
      << r.throughput_puts_sec           << ","
      << r.throughput_batches_sec        << ","
      << r.p50_us                        << ","
      << r.p90_us                        << ","
      << r.p95_us                        << ","
      << r.p99_us                        << ","
      << r.p999_us                       << ","
      // direct counters
      << C(c, "direct_wal_fs.using_direct")        << ","
      << C(c, "direct_wal_fs.append_calls")         << ","
      << C(c, "direct_wal_fs.append_bytes")         << ","
      << C(c, "direct_wal_fs.flush_calls")          << ","
      << C(c, "direct_wal_fs.sync_calls")           << ","
      << C(c, "direct_wal_fs.fsync_calls")          << ","
      << C(c, "direct_wal_fs.range_sync_ignored")   << ","
      << C(c, "direct_wal_fs.delegate.non_wal")     << ","
      << C(c, "direct_wal_fs.logical_bytes")        << ","
      << C(c, "direct_wal_fs.padded_write_bytes")   << ","
      << C(c, "direct_wal_fs.truncate_calls")       << ","
      << C(c, "direct_wal_fs.tail_restore_calls")   << ","
      << C(c, "direct_wal_fs.buffer_alloc_calls")   << ","
      << DirectErrors(c)                            << ","
      // uring counters
      << C(c, "uring_wal_fs.using_uring")                    << ","
      << C(c, "uring_wal_fs.append_calls")                   << ","
      << C(c, "uring_wal_fs.append_bytes")                   << ","
      << C(c, "uring_wal_fs.flush_calls")                    << ","
      << C(c, "uring_wal_fs.sync_calls")                     << ","
      << C(c, "uring_wal_fs.fsync_calls")                    << ","
      << C(c, "uring_wal_fs.range_sync_ignored")             << ","
      << C(c, "uring_wal_fs.delegate.non_wal")               << ","
      << C(c, "uring_wal_fs.logical_bytes")                  << ","
      << C(c, "uring_wal_fs.padded_write_bytes")             << ","
      << C(c, "uring_wal_fs.truncate_calls")                 << ","
      << C(c, "uring_wal_fs.tail_restore_calls")             << ","
      << C(c, "uring_wal_fs.enqueued_writes")                << ","
      << C(c, "uring_wal_fs.submit_and_wait_calls")          << ","
      << C(c, "uring_wal_fs.harvest_calls")                  << ","
      << C(c, "uring_wal_fs.buffer_pool_waits")              << ","
      << C(c, "uring_wal_fs.delegate.uring_not_initialized") << ","
      << UringErrors(c)
      << "\n";
}

// ============================================================================
// Argument Parsing
// ============================================================================
static Config ParseArgs(int argc, char** argv) {
  Config cfg;

  auto ParseSystemList = [](const std::string& s) {
    std::vector<SystemSpec> result;
    std::istringstream ss(s);
    std::string tok;
    while (std::getline(ss, tok, ','))
      result.push_back(MakeSystemSpec(tok));
    return result;
  };

  auto ParseIntList = [](const std::string& s) {
    std::vector<int> result;
    std::istringstream ss(s);
    std::string tok;
    while (std::getline(ss, tok, ',')) result.push_back(std::stoi(tok));
    return result;
  };

  auto ParseSizeList = [](const std::string& s) {
    std::vector<size_t> result;
    std::istringstream ss(s);
    std::string tok;
    while (std::getline(ss, tok, ',')) result.push_back(std::stoull(tok));
    return result;
  };

  for (int i = 1; i < argc; ++i) {
    std::string arg(argv[i]);
    if ((arg == "--systems" || arg == "--system") && i + 1 < argc) {
      cfg.systems = ParseSystemList(argv[++i]);
    } else if (arg == "--batch-sizes" && i + 1 < argc) {
      auto v = ParseIntList(argv[++i]);
      cfg.batch_sizes.assign(v.begin(), v.end());
    } else if (arg == "--threads" && i + 1 < argc) {
      cfg.thread_counts = ParseIntList(argv[++i]);
    } else if (arg == "--value-sizes" && i + 1 < argc) {
      cfg.value_sizes = ParseSizeList(argv[++i]);
    } else if (arg == "--batches-per-thread" && i + 1 < argc) {
      cfg.batches_per_thread = std::stoi(argv[++i]);
    } else if (arg == "--repeats" && i + 1 < argc) {
      cfg.repeats = std::stoi(argv[++i]);
    } else if (arg == "--db-path" && i + 1 < argc) {
      cfg.db_path = argv[++i];
    } else if (arg == "--wal-dir" && i + 1 < argc) {
      cfg.wal_dir = argv[++i];
    } else if (arg == "--output" && i + 1 < argc) {
      cfg.output = argv[++i];
    } else if (arg == "--seed" && i + 1 < argc) {
      cfg.seed = static_cast<uint32_t>(std::stoul(argv[++i]));
    } else if (arg == "--affinity" && i + 1 < argc) {
      cfg.affinity_enabled = true;
      cfg.affinity_base = std::stoi(argv[++i]);
    } else if (arg == "--sqpoll-cpu" && i + 1 < argc) {
      cfg.sqpoll_cpu = std::stoi(argv[++i]);
    } else if (arg == "--no-shuffle") {
      cfg.shuffle = false;
    } else if (arg == "--dry-run") {
      cfg.dry_run = true;
    } else if (arg == "--help" || arg == "-h") {
      printf(
          "Usage: wal_bench [OPTIONS]\n"
          "\n"
          "This experiment uses WriteBatch with sync=true at the batch boundary\n"
          "and sweeps batch_size (8/32/64) to measure throughput and latency.\n"
          "Compare with the strict per-Put experiment in phase1_main.\n"
          "\n"
          "Systems / Modes:\n"
          "  --systems <name,...>        Comma-separated list of systems to compare.\n"
          "                               default            buffered WAL (baseline)\n"
          "                               direct             O_DIRECT + pwrite/fsync\n"
          "                               uring              io_uring, interrupt (flags=0)\n"
          "                               uring_sqpoll       io_uring + IORING_SETUP_SQPOLL\n"
          "                               uring_iopoll       io_uring + IORING_SETUP_IOPOLL (*)\n"
          "                               uring_sqpoll_iopoll  SQPOLL + IOPOLL combined (*)\n"
          "                               (*) IOPOLL requires NVMe with polling queues\n"
          "                               (default: default,direct,uring)\n"
          "\n"
          "Batch workload:\n"
          "  --batch-sizes <N,...>       WriteBatch size sweep (default: 8,32,64)\n"
          "  --threads <N,...>           Concurrent writer thread counts (default: 1,4)\n"
          "  --value-sizes <N,...>       Value sizes in bytes (default: 4096,16384)\n"
          "  --batches-per-thread <N>    db->Write() calls per thread per run\n"
          "                               (default: 500)\n"
          "                               total puts = threads × batches-per-thread\n"
          "                                          × batch-size\n"
          "  --repeats <N>               Repetitions per condition (default: 5)\n"
          "\n"
          "Execution:\n"
          "  --seed <N>                  RNG seed (default: 42)\n"
          "  --affinity <base_cpu>       Enable CPU affinity for workers;\n"
          "                               workers pinned to CPUs base_cpu, base_cpu+1, ...\n"
          "  --sqpoll-cpu <N>            Pin sqpoll kthread to CPU N (io_uring only)\n"
          "  --no-shuffle                Disable randomized execution order\n"
          "  --dry-run                   Print planned conditions without running\n"
          "\n"
          "Output:\n"
          "  --db-path <path>            DB/SST base path (default: /mnt/tmpfs_rocksdb/rocksdb_db)\n"
          "  --wal-dir <path>            WAL-only directory on NVMe (default: /mnt/rocksdb_wal/wal)\n"
          "  --output <file>             CSV output file (default: batch_results.csv)\n"
          "\n"
          "Fixed options (SNIA-compliant):\n"
          "  sync=true (per batch), wal_bytes_per_sync=0, manual_wal_flush=false,\n"
          "  disable_auto_compactions=true, write_buffer_size=4GB (prevents memtable flush)\n");
      exit(0);
    } else {
      fprintf(stderr, "Unknown argument: %s  (use --help)\n", arg.c_str());
      exit(1);
    }
  }

  if (cfg.systems.empty()) {
    fprintf(stderr, "No --systems specified.\n");
    exit(1);
  }
  for (int bs : cfg.batch_sizes) {
    if (bs <= 0) {
      fprintf(stderr, "--batch-sizes must all be > 0.\n");
      exit(1);
    }
  }
  if (cfg.thread_counts.empty() || cfg.value_sizes.empty() || cfg.batch_sizes.empty()) {
    fprintf(stderr, "--threads, --value-sizes, and --batch-sizes must be non-empty.\n");
    exit(1);
  }
  if (cfg.batches_per_thread <= 0 || cfg.repeats <= 0) {
    fprintf(stderr, "--batches-per-thread and --repeats must be > 0.\n");
    exit(1);
  }
  return cfg;
}

// ============================================================================
// main
// ============================================================================
int main(int argc, char** argv) {
  Config cfg = ParseArgs(argc, argv);

  // ---- Build condition list ----------------------------------------------
  std::vector<Condition> conditions;
  for (const SystemSpec& sys : cfg.systems) {
    for (int bs : cfg.batch_sizes) {
      for (int threads : cfg.thread_counts) {
        for (size_t vsz : cfg.value_sizes) {
          for (int rep = 1; rep <= cfg.repeats; ++rep) {
            conditions.push_back({sys, bs, threads, vsz, rep});
          }
        }
      }
    }
  }

  if (cfg.shuffle) {
    std::mt19937 rng(cfg.seed);
    std::shuffle(conditions.begin(), conditions.end(), rng);
  }

  const int total_runs = static_cast<int>(conditions.size());

  // ---- Print header ------------------------------------------------------
  printf("============================================================\n");
  printf("  Phase 2 Batch Sweep\n");
  printf("============================================================\n");
  printf("  systems           : ");
  for (size_t i = 0; i < cfg.systems.size(); ++i)
    printf("%s%s", cfg.systems[i].name.c_str(),
           i + 1 < cfg.systems.size() ? ", " : "\n");
  printf("  batch_sizes       : ");
  for (size_t i = 0; i < cfg.batch_sizes.size(); ++i)
    printf("%d%s", cfg.batch_sizes[i],
           i + 1 < cfg.batch_sizes.size() ? ", " : "\n");
  printf("  threads           : ");
  for (size_t i = 0; i < cfg.thread_counts.size(); ++i)
    printf("%d%s", cfg.thread_counts[i],
           i + 1 < cfg.thread_counts.size() ? ", " : "\n");
  printf("  value_sizes       : ");
  for (size_t i = 0; i < cfg.value_sizes.size(); ++i)
    printf("%zuB%s", cfg.value_sizes[i],
           i + 1 < cfg.value_sizes.size() ? ", " : "\n");
  printf("  batches/thread    : %d\n", cfg.batches_per_thread);
  printf("  repeats           : %d\n", cfg.repeats);
  printf("  total runs        : %d\n", total_runs);
  printf("  shuffle           : %s (seed=%u)\n",
         cfg.shuffle ? "yes" : "no", cfg.seed);
  printf("  affinity          : %s", cfg.affinity_enabled ? "yes" : "no");
  if (cfg.affinity_enabled)
    printf(" (base_cpu=%d)\n", cfg.affinity_base);
  else
    printf("\n");
  printf("  output            : %s\n", cfg.output.c_str());
  printf("  dry_run           : %s\n", cfg.dry_run ? "yes" : "no");
  printf("\n");
  printf("  Fixed options     : sync=true (per batch), wal_bytes_per_sync=0,\n");
  printf("                      manual_wal_flush=false,\n");
  printf("                      disable_auto_compactions=true,\n");
  printf("                      write_buffer_size=4GB (prevents memtable flush)\n");
  printf("  WAL config        : db_path=%s, wal_dir=%s\n", cfg.db_path.c_str(), cfg.wal_dir.c_str());
  printf("============================================================\n\n");

  if (cfg.dry_run) {
    printf("Planned execution order (%d runs):\n", total_runs);
    for (int i = 0; i < total_runs; ++i) {
      const auto& c = conditions[i];
      printf("  [%3d/%d] mode=%-20s batch=%2d threads=%2d value_size=%6zuB repeat=%d\n",
             i + 1, total_runs, c.sys.name.c_str(), c.batch_size,
             c.threads, c.value_size, c.repeat);
    }
    return 0;
  }

  // ---- Build plugin FS / CounterFS map -----------------------------------
  // Each system has its own FileSystem instance and CounterFS.
  // Multiple uring sub-modes are distinguished by their name key.
  std::map<std::string, std::shared_ptr<FileSystem>> plugin_fs_map;
  for (const SystemSpec& sys : cfg.systems) {
    if (plugin_fs_map.find(sys.name) == plugin_fs_map.end())
      plugin_fs_map[sys.name] = MakePluginFS(sys, cfg.sqpoll_cpu);
  }

  std::map<std::string, std::shared_ptr<CounterFS>> counter_fs_map;
  for (const SystemSpec& sys : cfg.systems) {
    if (sys.kind != SystemKind::kDefault &&
        counter_fs_map.find(sys.name) == counter_fs_map.end())
      counter_fs_map[sys.name] = std::make_shared<CounterFS>(plugin_fs_map[sys.name]);
  }
  auto dummy_counter_fs = std::make_shared<CounterFS>(FileSystem::Default());

  // ---- Open CSV output file ----------------------------------------------
  std::ofstream csv_out(cfg.output, std::ios::trunc);
  if (!csv_out.is_open()) {
    fprintf(stderr, "Cannot open output file: %s\n", cfg.output.c_str());
    return 1;
  }
  csv_out << kCsvHeader;

  // ---- Execute runs ------------------------------------------------------
  int pass_count = 0;
  int fail_count = 0;

  for (int i = 0; i < total_runs; ++i) {
    const Condition& cond = conditions[i];
    const int run_idx     = i + 1;

    printf("[%3d/%d] mode=%-20s batch=%2d threads=%2d value_size=%6zuB repeat=%d/%-2d ... ",
           run_idx, total_runs, cond.sys.name.c_str(), cond.batch_size,
           cond.threads, cond.value_size, cond.repeat, cfg.repeats);
    fflush(stdout);

    auto& cfs = (cond.sys.kind == SystemKind::kDefault)
                    ? dummy_counter_fs
                    : counter_fs_map[cond.sys.name];

    RunResult r = RunBenchmark(run_idx, cond, cfg, cfs);

    if (r.success) {
      ++pass_count;
      printf("OK  puts/s=%.0f  batches/s=%.0f  p50=%.1fμs p90=%.1fμs p95=%.1fμs p99=%.1fμs p999=%.1fμs\n",
             r.throughput_puts_sec, r.throughput_batches_sec,
             r.p50_us, r.p90_us, r.p95_us, r.p99_us, r.p999_us);

      if (cond.sys.kind == SystemKind::kDirect) {
        uint64_t act = C(r.counters, "direct_wal_fs.using_direct");
        uint64_t err = DirectErrors(r.counters);
        if (act == 0)
          printf("  [WARN] direct_wal_fs.using_direct=0: plugin may not be active\n");
        if (err > 0)
          printf("  [WARN] direct plugin errors: %llu\n",
                 static_cast<unsigned long long>(err));
      } else if (cond.sys.kind == SystemKind::kUring) {
        uint64_t act = C(r.counters, "uring_wal_fs.using_uring");
        uint64_t ni  = C(r.counters, "uring_wal_fs.delegate.uring_not_initialized");
        uint64_t err = UringErrors(r.counters);
        if (act == 0 && ni == 0)
          printf("  [WARN] uring plugin: no WAL activation counter set\n");
        if (ni > 0)
          printf("  [WARN] uring_not_initialized=%llu (io_uring fallback to base FS)\n",
                 static_cast<unsigned long long>(ni));
        if (err > 0)
          printf("  [WARN] uring plugin errors: %llu\n",
                 static_cast<unsigned long long>(err));
      }
    } else {
      ++fail_count;
      printf("FAIL %s\n", r.error.c_str());
    }

    WriteCsvRow(csv_out, r);
    csv_out.flush();
  }

  // ---- Summary -----------------------------------------------------------
  printf("\n");
  printf("============================================================\n");
  printf("  Summary\n");
  printf("============================================================\n");
  printf("  Total runs : %d\n", total_runs);
  printf("  Passed     : %d\n", pass_count);
  printf("  Failed     : %d\n", fail_count);
  printf("  Output     : %s\n", cfg.output.c_str());
  printf("============================================================\n");

  return (fail_count == 0) ? 0 : 1;
}
