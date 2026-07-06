#include "rocksdb/plugin/uring_wal_fs/uring_wal_fs.h"

#include <shared_mutex>
#include <string>

namespace rocksdb {
namespace plugin {

namespace {

void AddCounter(IODebugContext* dbg, const char* name, uint64_t value) {
  if (dbg == nullptr) {
    return;
  }
  std::string key(name);
  std::lock_guard<std::shared_mutex> lock(dbg->mutex);
  dbg->counters[key] += value;
}

bool EndsWith(const std::string& value, const char* suffix) {
  size_t suffix_len = strlen(suffix);
  if (value.size() < suffix_len) {
    return false;
  }
  return value.compare(value.size() - suffix_len, suffix_len, suffix) == 0;
}

}  // namespace

UringWalFS::UringWalFS(const std::shared_ptr<FileSystem>& base,
                       const UringWalFsConfig& config)
    : FileSystemWrapper(base), config_(config) {}

bool UringWalFS::IsWalRequest(const std::string& fname,
                              const FileOptions& file_opts) const {
  if (file_opts.io_options.type == IOType::kWAL) {
    return true;
  }
  return EndsWith(fname, ".log");
}

IOStatus UringWalFS::NewWritableFile(const std::string& fname,
                                     const FileOptions& file_opts,
                                     std::unique_ptr<FSWritableFile>* result,
                                     IODebugContext* dbg) {
  if (!IsWalRequest(fname, file_opts)) {
    AddCounter(dbg, "uring_wal_fs.delegate.non_wal", 1);
    return FileSystemWrapper::NewWritableFile(fname, file_opts, result, dbg);
  }
  IOStatus status = UringWalWritableFile::Open(fname, config_, result);
  if (!status.ok()) {
    AddCounter(dbg, "uring_wal_fs.open_failed", 1);
    return status;
  }
  AddCounter(dbg, "uring_wal_fs.using_uring", 1);
  if (dbg != nullptr) {
    dbg->msg = "UringWalFS: using io_uring WAL writer";
  }
  return IOStatus::OK();
}

extern "C" FileSystem* NewUringWalFS(std::shared_ptr<FileSystem> base,
                                     const UringWalFsConfig* config) {
  if (config == nullptr) {
    return new UringWalFS(std::move(base));
  }
  return new UringWalFS(std::move(base), *config);
}

}  // namespace plugin
}  // namespace rocksdb

