#pragma once

#include <memory>
#include <string>

#include "rocksdb/file_system.h"
#include "rocksdb/io_status.h"
#include "rocksdb/plugin/uring_wal_fs/uring_wal_io.h"

namespace rocksdb {
namespace plugin {

class UringWalFS : public FileSystemWrapper {
 public:
  static const char* kClassName() { return "UringWalFS"; }

  explicit UringWalFS(const std::shared_ptr<FileSystem>& base,
                      const UringWalFsConfig& config = UringWalFsConfig());
  ~UringWalFS() override = default;

  const char* Name() const override { return kClassName(); }

  IOStatus NewWritableFile(const std::string& fname,
                           const FileOptions& file_opts,
                           std::unique_ptr<FSWritableFile>* result,
                           IODebugContext* dbg) override;

 private:
  bool IsWalRequest(const std::string& fname, const FileOptions& file_opts) const;

  UringWalFsConfig config_;
};

extern "C" FileSystem* NewUringWalFS(std::shared_ptr<FileSystem> base,
                                     const UringWalFsConfig* config);

}  // namespace plugin
}  // namespace rocksdb

