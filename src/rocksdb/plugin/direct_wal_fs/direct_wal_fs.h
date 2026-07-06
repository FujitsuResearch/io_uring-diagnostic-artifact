#pragma once

#include <memory>
#include <string>

#include "rocksdb/file_system.h"
#include "rocksdb/io_status.h"

namespace rocksdb {
namespace plugin {

class DirectWalFS : public FileSystemWrapper {
 public:
  static const char* kClassName() { return "DirectWalFS"; }

  explicit DirectWalFS(const std::shared_ptr<FileSystem>& base);
  ~DirectWalFS() override = default;

  const char* Name() const override { return kClassName(); }

  IOStatus NewWritableFile(const std::string& fname,
                           const FileOptions& file_opts,
                           std::unique_ptr<FSWritableFile>* result,
                           IODebugContext* dbg) override;

 private:
  bool IsWalRequest(const std::string& fname, const FileOptions& file_opts) const;
};

extern "C" FileSystem* NewDirectWalFS(std::shared_ptr<FileSystem> base);

}  // namespace plugin
}  // namespace rocksdb
