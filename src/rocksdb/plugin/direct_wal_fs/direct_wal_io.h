#pragma once

#include <memory>
#include <string>

#include "rocksdb/file_system.h"
#include "rocksdb/io_status.h"
#include "rocksdb/slice.h"

namespace rocksdb {
namespace plugin {

class DirectWalWritableFile : public FSWritableFile {
 public:
  static IOStatus Open(const std::string& fname,
                       std::unique_ptr<FSWritableFile>* out);

  DirectWalWritableFile(std::string fname, int fd);
  ~DirectWalWritableFile() override;

  IOStatus Append(const Slice& data, const IOOptions& options,
                  IODebugContext* dbg) override;
  IOStatus Close(const IOOptions& options, IODebugContext* dbg) override;
  IOStatus Flush(const IOOptions& options, IODebugContext* dbg) override;
  IOStatus Sync(const IOOptions& options, IODebugContext* dbg) override;

  IOStatus PositionedAppend(const Slice& data, uint64_t offset,
                            const IOOptions& options,
                            IODebugContext* dbg) override;
  IOStatus PositionedAppend(const Slice& data, uint64_t offset,
                            const IOOptions& options,
                            const DataVerificationInfo& verification_info,
                            IODebugContext* dbg) override;
  IOStatus Truncate(uint64_t size, const IOOptions& options,
                    IODebugContext* dbg) override;
  IOStatus Fsync(const IOOptions& options, IODebugContext* dbg) override;
  IOStatus RangeSync(uint64_t offset, uint64_t nbytes,
                     const IOOptions& options, IODebugContext* dbg) override;
  IOStatus InvalidateCache(size_t offset, size_t length) override;
  IOStatus Allocate(uint64_t offset, uint64_t len, const IOOptions& options,
                    IODebugContext* dbg) override;
  uint64_t GetFileSize(const IOOptions& options, IODebugContext* dbg) override;

 private:
  IOStatus InitAlignedBuffer();
  IOStatus FlushBuffer(bool pad_to_alignment, IODebugContext* dbg);
  IOStatus TruncateInternal(uint64_t size, IODebugContext* dbg);

  std::string fname_;
  int fd_ = -1;
  uint8_t* buffer_ = nullptr;
  uint8_t* tail_buffer_ = nullptr;
  size_t buffer_size_ = 0;
  size_t buffer_pos_ = 0;
  size_t tail_size_ = 0;
  bool has_tail_buffer_ = false;
  size_t alignment_ = 0;
  uint64_t file_offset_ = 0;
  uint64_t logical_size_ = 0;
};

}  // namespace plugin
}  // namespace rocksdb
