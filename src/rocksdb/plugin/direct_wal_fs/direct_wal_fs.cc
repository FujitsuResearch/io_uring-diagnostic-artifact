#include "rocksdb/plugin/direct_wal_fs/direct_wal_fs.h"
#include "rocksdb/plugin/direct_wal_fs/direct_wal_io.h"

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

DirectWalFS::DirectWalFS(const std::shared_ptr<FileSystem>& base)
    : FileSystemWrapper(base) {}

bool DirectWalFS::IsWalRequest(const std::string& fname,
                               const FileOptions& file_opts) const {
  if (file_opts.io_options.type == IOType::kWAL) {
    return true;
  }
  return EndsWith(fname, ".log");
//   return false;
}

IOStatus DirectWalFS::NewWritableFile(const std::string& fname,
                                      const FileOptions& file_opts,
                                      std::unique_ptr<FSWritableFile>* result,
                                      IODebugContext* dbg) {
  if (!IsWalRequest(fname, file_opts)) {
    AddCounter(dbg, "direct_wal_fs.delegate.non_wal", 1);
    return FileSystemWrapper::NewWritableFile(fname, file_opts, result, dbg);
  }

  IOStatus status = DirectWalWritableFile::Open(fname, result);
  if (!status.ok()) {
    AddCounter(dbg, "direct_wal_fs.open_failed", 1);
    return status;
  }
  AddCounter(dbg, "direct_wal_fs.using_direct", 1);
  if (dbg != nullptr) {
    dbg->msg = "DirectWalFS: using O_DIRECT WAL writer";
  }
  return IOStatus::OK();
}

extern "C" FileSystem* NewDirectWalFS(std::shared_ptr<FileSystem> base) {
  return new DirectWalFS(std::move(base));
}

}  // namespace plugin
}  // namespace rocksdb
