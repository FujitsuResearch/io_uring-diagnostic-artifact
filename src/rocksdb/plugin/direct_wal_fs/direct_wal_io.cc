#include "rocksdb/plugin/direct_wal_fs/direct_wal_io.h"

#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <unistd.h>

#include <algorithm>
#include <shared_mutex>

namespace rocksdb {
namespace plugin {

namespace {

IOStatus IOErrorFromErrno(const char* msg) {
  return IOStatus::IOError(msg, std::string(strerror(errno)));
}

IOStatus IOErrorFromErrnoWithPath(const char* msg, const std::string& path) {
  return IOStatus::IOError(std::string(msg) + ": " + path, std::string(strerror(errno)));
}

void AddCounter(IODebugContext* dbg, const char* name, uint64_t value) {
  if (dbg == nullptr) {
    return;
  }
  std::string key(name);
  std::lock_guard<std::shared_mutex> lock(dbg->mutex);
  dbg->counters[key] += value;
}

}  // namespace

DirectWalWritableFile::DirectWalWritableFile(std::string fname, int fd)
    : fname_(std::move(fname)), fd_(fd) {}

IOStatus DirectWalWritableFile::Open(const std::string& fname,
                                     std::unique_ptr<FSWritableFile>* out) {
  // O_DIRECT flag for direct I/O, O_CLOEXEC for security
  int flags = O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC | O_DIRECT;
  int fd = open(fname.c_str(), flags, 0644);
  if (fd < 0) {
    return IOErrorFromErrnoWithPath("open WAL file failed", fname);
  }

  std::unique_ptr<DirectWalWritableFile> file(
      new DirectWalWritableFile(fname, fd));
  IOStatus status = file->InitAlignedBuffer();
  if (!status.ok()) {
    file->Close(IOOptions(), nullptr);
    return status;
  }
  out->reset(file.release());
  return IOStatus::OK();
}

DirectWalWritableFile::~DirectWalWritableFile() {
  if (fd_ >= 0) {
    IOOptions opts;
    Close(opts, nullptr);
  }
  if (buffer_ != nullptr) {
    free(buffer_);
    buffer_ = nullptr;
  }
  if (tail_buffer_ != nullptr) {
    free(tail_buffer_);
    tail_buffer_ = nullptr;
  }
}

IOStatus DirectWalWritableFile::InitAlignedBuffer() {
  long page_size = sysconf(_SC_PAGESIZE);
  if (page_size <= 0) {
    page_size = 4096;
  }
  alignment_ = static_cast<size_t>(page_size);
  buffer_size_ = alignment_;
  buffer_pos_ = 0;
  // Allocate once here; reused for the lifetime of this file.
  if (posix_memalign(reinterpret_cast<void**>(&buffer_), alignment_,
                     buffer_size_) != 0) {
    return IOStatus::IOError("buffer allocation failed");
  }
  tail_buffer_ = nullptr;
  has_tail_buffer_ = false;
  tail_size_ = 0;
  return IOStatus::OK();
}

IOStatus DirectWalWritableFile::FlushBuffer(bool pad_to_alignment,
                                            IODebugContext* dbg) {
  if (buffer_pos_ == 0) {
    return IOStatus::OK();
  }

  if (pad_to_alignment && buffer_pos_ < buffer_size_) {
    AddCounter(dbg, "direct_wal_fs.padded_write_bytes", buffer_size_ - buffer_pos_);
    memset(buffer_ + buffer_pos_, 0, buffer_size_ - buffer_pos_);
  }

  // Write using pwrite(2)
  ssize_t written = pwrite(fd_, buffer_, buffer_size_, file_offset_);
  if (written < 0) {
    AddCounter(dbg, "direct_wal_fs.write_errors", 1);
    return IOErrorFromErrno("pwrite failed");
  }
  if (static_cast<size_t>(written) != buffer_size_) {
    AddCounter(dbg, "direct_wal_fs.short_writes", 1);
    return IOStatus::IOError("pwrite short write");
  }

  file_offset_ += buffer_size_;
  buffer_pos_ = 0;  // Keep buffer_ allocated; reuse it for the next page.
  AddCounter(dbg, "direct_wal_fs.flush_buffer_bytes", buffer_size_);
  return IOStatus::OK();
}

IOStatus DirectWalWritableFile::Append(const Slice& data,
                                       const IOOptions& options,
                                       IODebugContext* dbg) {
  (void)options;
  AddCounter(dbg, "direct_wal_fs.append_calls", 1);
  AddCounter(dbg, "direct_wal_fs.logical_bytes", data.size());

  size_t remaining = data.size();
  const char* src = data.data();

  while (remaining > 0) {
    // After a Flush/Sync, buffer_pos_ is 0 but has_tail_buffer_ may be set.
    // Restore the saved partial page so the next write continues from the
    // correct offset within the current block.
    if (buffer_pos_ == 0 && has_tail_buffer_ && tail_size_ > 0) {
      AddCounter(dbg, "direct_wal_fs.tail_restore_calls", 1);
      memcpy(buffer_, tail_buffer_, tail_size_);
      buffer_pos_ = tail_size_;
      file_offset_ = (logical_size_ / buffer_size_) * buffer_size_;
      has_tail_buffer_ = false;
      tail_size_ = 0;
    }

    size_t space = buffer_size_ - buffer_pos_;
    size_t to_copy = std::min(space, remaining);
    
    memcpy(buffer_ + buffer_pos_, src, to_copy);
    buffer_pos_ += to_copy;
    src += to_copy;
    remaining -= to_copy;
    logical_size_ += to_copy;
    AddCounter(dbg, "direct_wal_fs.append_bytes", to_copy);

    if (buffer_pos_ == buffer_size_) {
      IOStatus status = FlushBuffer(false, dbg);
      if (!status.ok()) {
        AddCounter(dbg, "direct_wal_fs.append_errors", 1);
        return status;
      }
    }
  }
  return IOStatus::OK();
}

IOStatus DirectWalWritableFile::Close(const IOOptions& options,
                                      IODebugContext* dbg) {
  (void)options;
  AddCounter(dbg, "direct_wal_fs.close_calls", 1);
  
  IOStatus status = FlushBuffer(true, dbg);
  if (!status.ok()) {
    return status;
  }

  if (fd_ >= 0) {
    IOStatus ts = TruncateInternal(logical_size_, dbg);
    close(fd_);
    fd_ = -1;
    return ts;
  }
  return IOStatus::OK();
}

IOStatus DirectWalWritableFile::Flush(const IOOptions& options,
                                      IODebugContext* dbg) {
  (void)options;
  AddCounter(dbg, "direct_wal_fs.flush_calls", 1);
  
  // Save partial buffer to tail_buffer for recovery in next Append
  if (buffer_pos_ > 0) {
    if (tail_buffer_ == nullptr) {
      if (posix_memalign(reinterpret_cast<void**>(&tail_buffer_), alignment_,
                         buffer_size_) != 0) {
        return IOStatus::IOError("tail buffer allocation failed");
      }
    }
    memcpy(tail_buffer_, buffer_, buffer_pos_);
    tail_size_ = buffer_pos_;
    has_tail_buffer_ = true;
  } else {
    has_tail_buffer_ = false;
    tail_size_ = 0;
  }
  
  IOStatus status = FlushBuffer(true, dbg);
  if (!status.ok()) {
    AddCounter(dbg, "direct_wal_fs.flush_errors", 1);
    return status;
  }

  // Truncate file to logical size to match exact data written
  {
    IOStatus ts = TruncateInternal(logical_size_, dbg);
    if (!ts.ok()) {
      AddCounter(dbg, "direct_wal_fs.flush_errors", 1);
      return ts;
    }
  }

  return IOStatus::OK();
}

IOStatus DirectWalWritableFile::Sync(const IOOptions& options,
                                     IODebugContext* dbg) {
  (void)options;
  AddCounter(dbg, "direct_wal_fs.sync_calls", 1);
  
  // Save partial buffer to tail_buffer for recovery in next Append
  if (buffer_pos_ > 0) {
    if (tail_buffer_ == nullptr) {
      if (posix_memalign(reinterpret_cast<void**>(&tail_buffer_), alignment_,
                         buffer_size_) != 0) {
        return IOStatus::IOError("tail buffer allocation failed");
      }
    }
    memcpy(tail_buffer_, buffer_, buffer_pos_);
    tail_size_ = buffer_pos_;
    has_tail_buffer_ = true;
  } else {
    has_tail_buffer_ = false;
    tail_size_ = 0;
  }
  
  IOStatus status = FlushBuffer(true, dbg);
  if (!status.ok()) {
    return status;
  }

  {
    IOStatus ts = TruncateInternal(logical_size_, dbg);
    if (!ts.ok()) {
      return ts;
    }
  }

  // Use fsync(2) for sync
  if (fsync(fd_) != 0) {
    AddCounter(dbg, "direct_wal_fs.sync_errors", 1);
    return IOErrorFromErrno("fsync failed");
  }

  return IOStatus::OK();
}

IOStatus DirectWalWritableFile::PositionedAppend(const Slice& /* data */,
                                                 uint64_t /* offset */,
                                                 const IOOptions& /* options */,
                                                 IODebugContext* /* dbg */) {
  return IOStatus::NotSupported("PositionedAppend");
}

IOStatus DirectWalWritableFile::PositionedAppend(
    const Slice& /* data */, uint64_t /* offset */,
    const IOOptions& /* options */,
    const DataVerificationInfo& /* verification_info */,
    IODebugContext* /* dbg */) {
  return IOStatus::NotSupported("PositionedAppend");
}

IOStatus DirectWalWritableFile::TruncateInternal(uint64_t size,
                                                 IODebugContext* dbg) {
  AddCounter(dbg, "direct_wal_fs.truncate_calls", 1);

  // Discard any buffered data; keep buffer_ allocated for reuse.
  buffer_pos_ = 0;

  // Determine tail state for the new size.
  // If size % buffer_size_ == 0, no partial tail is needed.
  // If tail_buffer_ already holds exactly the right content (e.g. prepared by
  // Flush/Sync before calling us), keep it.  Otherwise invalidate for safety.
  size_t tail_needed = static_cast<size_t>(size % buffer_size_);
  if (tail_needed == 0) {
    has_tail_buffer_ = false;
    tail_size_ = 0;
  } else if (has_tail_buffer_ && tail_size_ == tail_needed) {
    // tail_buffer_ is already valid; leave has_tail_buffer_ / tail_size_ intact.
  } else {
    has_tail_buffer_ = false;
    tail_size_ = 0;
  }

  // Truncate the file.
  if (ftruncate(fd_, static_cast<off_t>(size)) != 0) {
    AddCounter(dbg, "direct_wal_fs.truncate_errors", 1);
    has_tail_buffer_ = false;
    tail_size_ = 0;
    return IOErrorFromErrno("ftruncate failed");
  }

  // Adjust state to the new size.
  logical_size_ = size;
  file_offset_ = (size / buffer_size_) * buffer_size_;

  return IOStatus::OK();
}

IOStatus DirectWalWritableFile::Truncate(uint64_t size,
                                         const IOOptions& options,
                                         IODebugContext* dbg) {
  (void)options;
  // External Truncate is only expected with block-aligned sizes.
  if (size % buffer_size_ != 0) {
    return IOStatus::InvalidArgument(
        "Truncate: non-aligned size not supported from external callers");
  }
  return TruncateInternal(size, dbg);
}

IOStatus DirectWalWritableFile::Fsync(const IOOptions& options,
                                      IODebugContext* dbg) {
  AddCounter(dbg, "direct_wal_fs.fsync_calls", 1);
  return Sync(options, dbg);
}

IOStatus DirectWalWritableFile::RangeSync(uint64_t /* offset */,
                                          uint64_t /* nbytes */,
                                          const IOOptions& /* options */,
                                          IODebugContext* dbg) {
  // RangeSync is a hint to incrementally flush dirty pages (wal_bytes_per_sync).
  // This plugin uses O_DIRECT so page cache is not involved; treat
  // RangeSync as a no-op (equivalent to wal_bytes_per_sync=0).
  AddCounter(dbg, "direct_wal_fs.range_sync_ignored", 1);
  return IOStatus::OK();
}

IOStatus DirectWalWritableFile::InvalidateCache(size_t /* offset */,
                                                size_t /* length */) {
  // O_DIRECT bypasses the page cache; nothing to invalidate.
  return IOStatus::OK();
}

IOStatus DirectWalWritableFile::Allocate(uint64_t offset, uint64_t len,
                                         const IOOptions& options,
                                         IODebugContext* dbg) {
  (void)options;
  AddCounter(dbg, "direct_wal_fs.allocate_calls", 1);
  AddCounter(dbg, "direct_wal_fs.allocate_bytes", len);
  // Pre-allocate file space
  if (fallocate(fd_, 0, static_cast<off_t>(offset),
                static_cast<off_t>(len)) != 0) {
    AddCounter(dbg, "direct_wal_fs.allocate_errors", 1);
    return IOErrorFromErrno("fallocate failed");
  }
  return IOStatus::OK();
}

uint64_t DirectWalWritableFile::GetFileSize(const IOOptions& options,
                                            IODebugContext* dbg) {
  (void)options;
  (void)dbg;
  return logical_size_;
}

}  // namespace plugin
}  // namespace rocksdb
