// phase0_sanity.cc
//
// Phase 0 Sanity / Correctness Check for RocksDB WAL Plugin Experiment
// (rocksdb_wal_experiment_plan.md Phase 0)
//
// Purpose:
//   - Verify that the plugin is actually used (plugin counter validation)
//   - Check for unexpected fallbacks and API contract violations
//   - Verify data correctness (write -> read-back)
//
// Test structure:
//   [Unit Test]       : Calls the FS plugin directly and collects / validates
//                       counters via IODebugContext.
//   [RocksDB Test]    : Uses the plugin through RocksDB and validates DB
//                       correctness and the plugin activation counter.
//
// Usage:
//   ./phase0_sanity --mode <default|direct|uring>
//                   [--value-sizes 100,1024,4096]
//                   [--runs 3]
//                   [--keys 100]
//                   [--db-path /tmp/phase0_db]
//                   [--skip-unit-test]
//                   [--skip-rocksdb-test]
//
// Build: see plugin/build_phase0.sh

#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <iostream>
#include <map>
#include <memory>
#include <mutex>
#include <shared_mutex>
#include <sstream>
#include <string>
#include <vector>

#include "rocksdb/db.h"
#include "rocksdb/env.h"
#include "rocksdb/file_system.h"
#include "rocksdb/options.h"
#include "rocksdb/slice.h"
#include "rocksdb/status.h"

#include "rocksdb/plugin/direct_wal_fs/direct_wal_fs.h"
#include "rocksdb/plugin/uring_wal_fs/uring_wal_fs.h"

namespace fs = std::filesystem;
using namespace rocksdb;
using namespace rocksdb::plugin;

// ============================================================================
// CounterFS
//   FileSystemWrapper as thin shim that intercepts NewWritableFile.
//   It passes a local IODebugContext to the underlying plugin, then
//   accumulates the resulting counters into a persistent map.
//   This makes plugin counters observable from outside RocksDB's internal
//   call paths.
// ============================================================================
class CounterFS : public FileSystemWrapper {
 public:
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
      for (auto& kv : local_dbg.counters) {
        accumulated_[kv.first] += kv.second;
      }
      if (!local_dbg.msg.empty()) {
        last_msg_ = local_dbg.msg;
      }
    }

    // Propagate to caller's context if provided
    if (outer_dbg != nullptr) {
      std::lock_guard<std::shared_mutex> lk(outer_dbg->mutex);
      for (auto& kv : local_dbg.counters) {
        outer_dbg->counters[kv.first] += kv.second;
      }
      if (!local_dbg.msg.empty()) {
        outer_dbg->msg = local_dbg.msg;
      }
    }
    return s;
  }

  uint64_t Get(const std::string& key) const {
    std::lock_guard<std::mutex> lk(mu_);
    auto it = accumulated_.find(key);
    return it != accumulated_.end() ? it->second : 0;
  }

  std::map<std::string, uint64_t> All() const {
    std::lock_guard<std::mutex> lk(mu_);
    return accumulated_;
  }

  void Reset() {
    std::lock_guard<std::mutex> lk(mu_);
    accumulated_.clear();
    last_msg_.clear();
  }

  std::string LastMsg() const {
    std::lock_guard<std::mutex> lk(mu_);
    return last_msg_;
  }

 private:
  mutable std::mutex mu_;
  std::map<std::string, uint64_t> accumulated_;
  std::string last_msg_;
};

// ============================================================================
// Mode
// ============================================================================
enum class Mode { kDefault, kDirect, kUring };

const char* ModeName(Mode m) {
  switch (m) {
    case Mode::kDefault: return "default";
    case Mode::kDirect:  return "direct";
    case Mode::kUring:   return "uring";
  }
  return "?";
}

// ============================================================================
// Config
// ============================================================================
struct Config {
  Mode mode                    = Mode::kDefault;
  std::vector<size_t> value_sizes = {100, 1024, 4096};
  int runs                     = 3;
  int keys_per_rocksdb_run     = 100;
  std::string db_path          = "/tmp/phase0_db";
  bool skip_unit_test          = false;
  bool skip_rocksdb_test       = false;
};

// ============================================================================
// TestResult
// ============================================================================
struct TestResult {
  bool pass = false;
  std::string detail;
};

// ============================================================================
// helpers
// ============================================================================

// Counter keys per mode
const char* ActivationCounter(Mode m) {
  if (m == Mode::kDirect) return "direct_wal_fs.using_direct";
  if (m == Mode::kUring)  return "uring_wal_fs.using_uring";
  return nullptr;
}

const char* FallbackInitCounter(Mode m) {
  if (m == Mode::kUring) return "uring_wal_fs.delegate.uring_not_initialized";
  return nullptr;
}

const char* NonWalDelegateCounter(Mode m) {
  if (m == Mode::kDirect) return "direct_wal_fs.delegate.non_wal";
  if (m == Mode::kUring)  return "uring_wal_fs.delegate.non_wal";
  return nullptr;
}

// Error counters that must always be 0
std::vector<const char*> ErrorCounters(Mode m) {
  if (m == Mode::kDirect) {
    return {
      "direct_wal_fs.write_errors",
      "direct_wal_fs.short_writes",
      "direct_wal_fs.flush_errors",
      "direct_wal_fs.append_errors",
      "direct_wal_fs.sync_errors",
      "direct_wal_fs.truncate_errors",
      "direct_wal_fs.open_failed",
    };
  }
  if (m == Mode::kUring) {
    return {
      "uring_wal_fs.completion_write_errors",
      "uring_wal_fs.completion_short_writes",
      "uring_wal_fs.completion_fsync_errors",
      "uring_wal_fs.completion_errors",
      "uring_wal_fs.truncate_errors",
      "uring_wal_fs.sync_errors",
      "uring_wal_fs.open_failed",
    };
  }
  return {};
}

// Create the inner plugin FileSystem (no CounterFS wrapper yet)
std::shared_ptr<FileSystem> MakePluginFS(Mode m) {
  auto base = FileSystem::Default();
  if (m == Mode::kDirect) {
    return std::shared_ptr<FileSystem>(NewDirectWalFS(base));
  }
  if (m == Mode::kUring) {
    return std::shared_ptr<FileSystem>(NewUringWalFS(base, nullptr));
  }
  return base;
}

// Create FileOptions that marks this as a WAL open (mirrors how RocksDB sets it)
FileOptions MakeWalFileOptions() {
  FileOptions fopts;
  fopts.io_options.type = IOType::kWAL;
  return fopts;
}

// Check that all error counters in dbg.counters are 0; return error string or ""
std::string CheckErrorCounters(const IODebugContext& dbg, Mode m) {
  for (auto* key : ErrorCounters(m)) {
    auto it = dbg.counters.find(key);
    if (it != dbg.counters.end() && it->second != 0) {
      return std::string(key) + "=" + std::to_string(it->second);
    }
  }
  return "";
}

// Summary line builder for counter map
std::string FormatCounters(const std::map<std::string, uint64_t>& counters) {
  if (counters.empty()) return "(none)";
  std::ostringstream ss;
  bool first = true;
  for (auto& kv : counters) {
    if (!first) ss << ", ";
    ss << kv.first << "=" << kv.second;
    first = false;
  }
  return ss.str();
}

// ============================================================================
// Unit Test
//   Directly exercises the plugin FileSystem without going through RocksDB.
//   Passes explicit IODebugContext so we can inspect all per-op counters.
// ============================================================================
TestResult RunUnitTest(Mode mode,
                       const std::shared_ptr<FileSystem>& fs,
                       size_t value_size,
                       int run) {
  const std::string tmp_dir =
      "/tmp/phase0_unit_" + std::string(ModeName(mode)) + "_" +
      std::to_string(getpid());
  fs::create_directories(tmp_dir);
  const std::string wal_path = tmp_dir + "/000001.log";

  // --- NewWritableFile ---
  FileOptions fopts = MakeWalFileOptions();
  IODebugContext dbg;
  std::unique_ptr<FSWritableFile> wal_file;
  IOStatus s = fs->NewWritableFile(wal_path, fopts, &wal_file, &dbg);
  if (!s.ok()) {
    fs::remove_all(tmp_dir);
    return {false, "NewWritableFile failed: " + s.ToString()};
  }

  // Check plugin activation
  if (mode == Mode::kDirect) {
    uint64_t cnt = 0;
    {
      std::shared_lock<std::shared_mutex> lk(dbg.mutex);
      auto it = dbg.counters.find("direct_wal_fs.using_direct");
      if (it != dbg.counters.end()) cnt = it->second;
    }
    if (cnt != 1) {
      fs::remove_all(tmp_dir);
      return {false,
              "expected using_direct=1 after NewWritableFile, got " +
                  std::to_string(cnt)};
    }
  } else if (mode == Mode::kUring) {
    uint64_t cnt_ok = 0, cnt_fallback = 0;
    {
      std::shared_lock<std::shared_mutex> lk(dbg.mutex);
      auto it1 = dbg.counters.find("uring_wal_fs.using_uring");
      if (it1 != dbg.counters.end()) cnt_ok = it1->second;
      auto it2 = dbg.counters.find("uring_wal_fs.delegate.uring_not_initialized");
      if (it2 != dbg.counters.end()) cnt_fallback = it2->second;
    }
    if (cnt_ok == 0 && cnt_fallback == 0) {
      fs::remove_all(tmp_dir);
      return {false,
              "neither using_uring nor uring_not_initialized was set - "
              "plugin may not be intercepting WAL files"};
    }
    if (cnt_fallback > 0) {
      // io_uring failed to initialize - report clearly but continue
      // so the user knows the kernel/config is the issue, not a logic bug
      fs::remove_all(tmp_dir);
      return {false,
              "io_uring not initialized: uring_not_initialized=" +
                  std::to_string(cnt_fallback) +
                  " (check kernel support / RLIMIT_MEMLOCK)"};
    }
  }

  // --- Repeated Append → Flush → Sync sequence ---
  // Simulates one WAL segment being written and synced (sync=true path)
  const int kAppendRounds = 10;
  IOOptions iopts;
  const std::string data(value_size, 'W');
  const Slice slice(data);

  for (int i = 0; i < kAppendRounds; ++i) {
    s = wal_file->Append(slice, iopts, &dbg);
    if (!s.ok()) {
      fs::remove_all(tmp_dir);
      return {false,
              "Append[" + std::to_string(i) + "] failed: " + s.ToString()};
    }
  }

  s = wal_file->Flush(iopts, &dbg);
  if (!s.ok()) {
    fs::remove_all(tmp_dir);
    return {false, "Flush failed: " + s.ToString()};
  }

  s = wal_file->Sync(iopts, &dbg);
  if (!s.ok()) {
    fs::remove_all(tmp_dir);
    return {false, "Sync failed: " + s.ToString()};
  }

  s = wal_file->Close(iopts, &dbg);
  if (!s.ok()) {
    fs::remove_all(tmp_dir);
    return {false, "Close failed: " + s.ToString()};
  }
  wal_file.reset();

  // --- Verify error counters are all zero ---
  std::string err_msg;
  {
    std::shared_lock<std::shared_mutex> lk(dbg.mutex);
    err_msg = CheckErrorCounters(dbg, mode);
  }
  if (!err_msg.empty()) {
    fs::remove_all(tmp_dir);
    return {false, "Error counter non-zero: " + err_msg};
  }

  // --- Verify append_calls counter (sanity) ---
  if (mode == Mode::kDirect || mode == Mode::kUring) {
    const char* append_key = (mode == Mode::kDirect)
                                 ? "direct_wal_fs.append_calls"
                                 : "uring_wal_fs.append_calls";
    uint64_t append_cnt = 0;
    {
      std::shared_lock<std::shared_mutex> lk(dbg.mutex);
      auto it = dbg.counters.find(append_key);
      if (it != dbg.counters.end()) append_cnt = it->second;
    }
    if (append_cnt != static_cast<uint64_t>(kAppendRounds)) {
      fs::remove_all(tmp_dir);
      return {false,
              "append_calls expected " + std::to_string(kAppendRounds) +
                  ", got " + std::to_string(append_cnt)};
    }
  }

  // Print verbose counter table for this run
  {
    std::shared_lock<std::shared_mutex> lk(dbg.mutex);
    printf("       counters: %s\n", FormatCounters(dbg.counters).c_str());
  }
  if (!dbg.msg.empty()) {
    printf("       fs.msg:   %s\n", dbg.msg.c_str());
  }

  fs::remove_all(tmp_dir);
  return {true, "OK"};
}

// ============================================================================
// RocksDB Integration Test
//   Opens RocksDB with the plugin (via NewCompositeEnv + CounterFS).
//   Writes keys with sync=true, reads back, verifies counters.
// ============================================================================
TestResult RunRocksDBTest(Mode mode,
                          const std::shared_ptr<CounterFS>& counter_fs,
                          size_t value_size,
                          int keys,
                          int run) {
  const std::string db_path =
      "/tmp/phase0_rocksdb_" + std::string(ModeName(mode)) + "_" +
      std::to_string(getpid()) + "_run" + std::to_string(run);

  fs::remove_all(db_path);

  // Phase 0 fixed options (per experiment design §3)
  Options opts;
  opts.create_if_missing          = true;
  opts.wal_bytes_per_sync         = 0;       // disable RangeSync
  opts.manual_wal_flush           = false;
  opts.use_direct_reads           = false;   // do not mix Direct I/O for non-WAL files
  opts.use_direct_io_for_flush_and_compaction = false;
  opts.disable_auto_compactions   = true;    // eliminate compaction noise
  opts.write_buffer_size          = 256ULL * 1024 * 1024;  // 256MB - avoid flush
  opts.recycle_log_file_num       = 0;       // disable WAL file recycling

  // Custom env with plugin (CounterFS wraps the plugin FS)
  std::unique_ptr<Env> custom_env;
  if (mode != Mode::kDefault) {
    counter_fs->Reset();
    custom_env = NewCompositeEnv(counter_fs);
    opts.env = custom_env.get();
  }

  DB* db = nullptr;
  Status s = DB::Open(opts, db_path, &db);
  if (!s.ok()) {
    fs::remove_all(db_path);
    return {false, "DB::Open failed: " + s.ToString()};
  }

  // --- Write ---
  WriteOptions wo;
  wo.sync = true;  // WAL sync path
  wo.disableWAL = false;
  const std::string val_template(value_size, 'V');

  for (int i = 0; i < keys; ++i) {
    const std::string key = "k" + std::to_string(i);
    s = db->Put(wo, key, val_template);
    if (!s.ok()) {
      delete db;
      fs::remove_all(db_path);
      return {false,
              "Put(" + key + ") failed: " + s.ToString()};
    }
  }

  // --- Read back ---
  ReadOptions ro;
  for (int i = 0; i < keys; ++i) {
    const std::string key = "k" + std::to_string(i);
    std::string read_val;
    s = db->Get(ro, key, &read_val);
    if (!s.ok()) {
      delete db;
      fs::remove_all(db_path);
      return {false,
              "Get(" + key + ") failed: " + s.ToString()};
    }
    if (read_val != val_template) {
      delete db;
      fs::remove_all(db_path);
      return {false, "Data mismatch for " + key};
    }
  }

  delete db;
  db = nullptr;
  // custom_env must outlive db; deleting db first is safe because
  // DB::~DB() / Close() completes all internal cleanup before returning.
  custom_env.reset();

  fs::remove_all(db_path);

  // --- Check plugin counters ---
  if (mode == Mode::kDirect) {
    uint64_t cnt = counter_fs->Get("direct_wal_fs.using_direct");
    if (cnt == 0) {
      return {false,
              "direct_wal_fs.using_direct=0 after DB run: plugin not active"};
    }
    uint64_t non_wal = counter_fs->Get("direct_wal_fs.delegate.non_wal");
    printf("       direct_wal_fs.using_direct=%lu, delegate.non_wal=%lu\n",
           cnt, non_wal);

  } else if (mode == Mode::kUring) {
    uint64_t cnt_ok       = counter_fs->Get("uring_wal_fs.using_uring");
    uint64_t cnt_fallback = counter_fs->Get("uring_wal_fs.delegate.uring_not_initialized");
    uint64_t non_wal      = counter_fs->Get("uring_wal_fs.delegate.non_wal");
    if (cnt_ok == 0 && cnt_fallback == 0) {
      return {false,
              "no WAL open counter set: plugin may not be intercepting"};
    }
    if (cnt_fallback > 0 && cnt_ok == 0) {
      return {false,
              "uring_not_initialized=" + std::to_string(cnt_fallback) +
                  " (all WAL opens fell back to base FS)"};
    }
    printf("       uring_wal_fs.using_uring=%lu, "
           "delegate.non_wal=%lu, uring_not_initialized=%lu\n",
           cnt_ok, non_wal, cnt_fallback);

  } else {
    // default mode: just confirm success
    printf("       (default mode: no plugin counters)\n");
  }

  return {true, "OK"};
}

// ============================================================================
// Argument Parsing
// ============================================================================
Config ParseArgs(int argc, char** argv) {
  Config cfg;
  for (int i = 1; i < argc; ++i) {
    std::string arg(argv[i]);
    if (arg == "--mode" && i + 1 < argc) {
      ++i;
      std::string m(argv[i]);
      if (m == "default")     cfg.mode = Mode::kDefault;
      else if (m == "direct") cfg.mode = Mode::kDirect;
      else if (m == "uring")  cfg.mode = Mode::kUring;
      else {
        fprintf(stderr, "Unknown mode: %s (use default|direct|uring)\n", argv[i]);
        exit(1);
      }
    } else if (arg == "--value-sizes" && i + 1 < argc) {
      ++i;
      cfg.value_sizes.clear();
      std::istringstream ss(argv[i]);
      std::string tok;
      while (std::getline(ss, tok, ',')) {
        cfg.value_sizes.push_back(static_cast<size_t>(std::stoul(tok)));
      }
    } else if (arg == "--runs" && i + 1 < argc) {
      cfg.runs = std::stoi(argv[++i]);
    } else if (arg == "--keys" && i + 1 < argc) {
      cfg.keys_per_rocksdb_run = std::stoi(argv[++i]);
    } else if (arg == "--db-path" && i + 1 < argc) {
      cfg.db_path = argv[++i];
    } else if (arg == "--skip-unit-test") {
      cfg.skip_unit_test = true;
    } else if (arg == "--skip-rocksdb-test") {
      cfg.skip_rocksdb_test = true;
    } else if (arg == "--help" || arg == "-h") {
      printf(
          "Usage: phase0_sanity [OPTIONS]\n"
          "  --mode <default|direct|uring>   Plugin mode (default: default)\n"
          "  --value-sizes <N,...>           Comma-separated value sizes in bytes (default: 100,1024,4096)\n"
          "  --runs <N>                      Repetitions per condition (default: 3)\n"
          "  --keys <N>                      Keys per RocksDB run (default: 100)\n"
          "  --db-path <path>                DB base path (default: /tmp/phase0_db)\n"
          "  --skip-unit-test                Skip FS-level unit test\n"
          "  --skip-rocksdb-test             Skip RocksDB integration test\n");
      exit(0);
    } else {
      fprintf(stderr, "Unknown argument: %s (use --help for usage)\n", arg.c_str());
      exit(1);
    }
  }
  return cfg;
}

// ============================================================================
// main
// ============================================================================
int main(int argc, char** argv) {
  Config cfg = ParseArgs(argc, argv);

  printf("========================================\n");
  printf("  Phase 0 Sanity Check\n");
  printf("========================================\n");
  printf("  mode        : %s\n", ModeName(cfg.mode));
  printf("  value_sizes : ");
  for (size_t i = 0; i < cfg.value_sizes.size(); ++i) {
    printf("%zuB%s", cfg.value_sizes[i],
           i + 1 < cfg.value_sizes.size() ? ", " : "\n");
  }
  printf("  runs        : %d\n", cfg.runs);
  printf("  keys/run    : %d (RocksDB test)\n", cfg.keys_per_rocksdb_run);
  printf("  unit test   : %s\n", cfg.skip_unit_test ? "SKIP" : "enabled");
  printf("  rocksdb test: %s\n", cfg.skip_rocksdb_test ? "SKIP" : "enabled");
  printf("\n");

  // Build plugin FS and CounterFS wrapper (shared across all runs)
  std::shared_ptr<FileSystem> plugin_fs = MakePluginFS(cfg.mode);
  auto counter_fs = std::make_shared<CounterFS>(plugin_fs);

  // For unit test, use plugin_fs directly (not CounterFS) so we get
  // the raw IODebugContext counters without the wrapper intercepting.
  // (CounterFS is used for RocksDB-level tests where we can't pass dbg directly.)

  int total_unit    = 0;
  int passed_unit   = 0;
  int total_rocksdb = 0;
  int passed_rocksdb = 0;

  // ---- Unit Test Loop ----
  if (!cfg.skip_unit_test) {
    printf("--- [Unit Test: FS-level, explicit IODebugContext] ---\n");

    for (size_t vsz : cfg.value_sizes) {
      for (int run = 1; run <= cfg.runs; ++run) {
        ++total_unit;
        printf("[Unit %d/%d] mode=%s value_size=%zuB run=%d/%d\n",
               total_unit,
               static_cast<int>(cfg.value_sizes.size()) * cfg.runs,
               ModeName(cfg.mode), vsz, run, cfg.runs);

        TestResult r = RunUnitTest(cfg.mode, plugin_fs, vsz, run);
        if (r.pass) {
          ++passed_unit;
          printf("  => [PASS] %s\n", r.detail.c_str());
        } else {
          printf("  => [FAIL] %s\n", r.detail.c_str());
        }
      }
    }
    printf("\n");
  }

  // ---- RocksDB Integration Test Loop ----
  if (!cfg.skip_rocksdb_test) {
    printf("--- [RocksDB Integration Test: sync=true, threads=1] ---\n");
    printf("    Fixed options: wal_bytes_per_sync=0, manual_wal_flush=false,\n");
    printf("                   disable_auto_compactions=true, write_buffer=256MB\n\n");

    for (size_t vsz : cfg.value_sizes) {
      for (int run = 1; run <= cfg.runs; ++run) {
        ++total_rocksdb;
        printf("[RocksDB %d/%d] mode=%s value_size=%zuB run=%d/%d\n",
               total_rocksdb,
               static_cast<int>(cfg.value_sizes.size()) * cfg.runs,
               ModeName(cfg.mode), vsz, run, cfg.runs);

        TestResult r = RunRocksDBTest(cfg.mode, counter_fs,
                                      vsz, cfg.keys_per_rocksdb_run, run);
        if (r.pass) {
          ++passed_rocksdb;
          printf("  => [PASS] wrote+read %d keys (%zuB each)\n",
                 cfg.keys_per_rocksdb_run, vsz);
        } else {
          printf("  => [FAIL] %s\n", r.detail.c_str());
        }
      }
    }
    printf("\n");
  }

  // ---- Summary ----
  printf("========================================\n");
  printf("  Summary\n");
  printf("========================================\n");
  printf("  mode: %s\n", ModeName(cfg.mode));

  if (!cfg.skip_unit_test) {
    bool all_pass = (passed_unit == total_unit);
    printf("  Unit Test   : %d/%d %s\n",
           passed_unit, total_unit, all_pass ? "PASS" : "FAIL");
  }
  if (!cfg.skip_rocksdb_test) {
    bool all_pass = (passed_rocksdb == total_rocksdb);
    printf("  RocksDB Test: %d/%d %s\n",
           passed_rocksdb, total_rocksdb, all_pass ? "PASS" : "FAIL");
  }

  bool overall_pass =
      (!cfg.skip_unit_test    ? (passed_unit    == total_unit)    : true) &&
      (!cfg.skip_rocksdb_test ? (passed_rocksdb == total_rocksdb) : true);

  printf("  Overall     : %s\n", overall_pass ? "PASS" : "FAIL");
  printf("========================================\n");

  return overall_pass ? 0 : 1;
}
