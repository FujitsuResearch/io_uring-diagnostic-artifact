#pragma once

#include <linux/io_uring.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <unistd.h>

#include <chrono>
#include <memory>
#include <string>
#include <vector>

#include "rocksdb/file_system.h"
#include "rocksdb/io_status.h"
#include "rocksdb/slice.h"

namespace rocksdb {
namespace plugin {

// Syscall wrappers for low-level io_uring API
static inline int io_uring_setup(unsigned entries, struct io_uring_params* p) {
  return syscall(__NR_io_uring_setup, entries, p);
}

static inline int io_uring_enter(int fd, unsigned to_submit, unsigned min_complete,
                                 unsigned flags) {
  return syscall(__NR_io_uring_enter, fd, to_submit, min_complete, flags, NULL,
                 0);
}

static inline int io_uring_register(int fd, unsigned opcode, void* arg,
                                    unsigned nr_args) {
  return syscall(__NR_io_uring_register, fd, opcode, arg, nr_args);
}

struct UringWalFsConfig {
  // queue_depth must cover the worst-case concurrent SQE count:
  //   max_batch x max_threads x (max_value_size / buffer_size_4k)
  // e.g. batch=64 x threads=8 x (131072/4096) = 16384 SQEs.
  // Increasing queue_depth scales the registered buffer pool
  // (pool_size = queue_depth * 2), so memory usage grows ~128 MB at depth=16384.
  // unsigned queue_depth = 512;
  // unsigned queue_depth = 2048;  // covers batch=64 x threads=4 x value_size=16384
  unsigned queue_depth = 16384;
  unsigned flags = 0;
  unsigned sq_thread_cpu = -1;
  unsigned sq_thread_idle = 2000;
  unsigned submit_threshold = 0;
  // min_complete: minimum number of completions to wait for when draining the
  // SQ ring in EnsureSpaceLocked(). Relevant primarily for IOPOLL mode where
  // completion polling frequency is controlled by this threshold.
  // Default 1: wait for at least 1 completion before re-checking ring space.
  unsigned min_complete = 1;
  // harvest_min_complete: minimum number of completions to request in the
  // io_uring_enter(GETEVENTS) call inside HarvestCompletions(). Only takes
  // effect in IOPOLL mode (non-IOPOLL modes do not call io_uring_enter from
  // HarvestCompletions at all, so this field has zero effect on them).
  // 0 = non-blocking poll (current behavior: just trigger kernel-side polling,
  //     then drain whatever CQEs are already available).
  // N > 0 = ask the kernel to wait until at least N completions are ready
  //     before returning, capped to pending_inflight_ to avoid deadlock.
  // Default 0: preserves the existing non-blocking harvest behavior.
  unsigned harvest_min_complete = 0;
};

class IoUringContext {
 public:
  explicit IoUringContext(const UringWalFsConfig& config);
  ~IoUringContext();

  bool initialized() const { return initialized_; }
  struct BufferSlot {
    uint8_t* ptr = nullptr;
    uint16_t index = 0;
  };

  IOStatus EnqueueWrite(int fd, const Slice& data, uint64_t offset,
                        BufferSlot* slot, IODebugContext* dbg);
  IOStatus SubmitQueued(IODebugContext* dbg);
  IOStatus SubmitFsync(int fd, IODebugContext* dbg);
  IOStatus SubmitAndWaitAll(IODebugContext* dbg);
  IOStatus HarvestCompletions(IODebugContext* dbg);

  BufferSlot* AcquireBuffer();
  void ReleaseBuffer(BufferSlot* slot);
  size_t buffer_size() const { return buffer_size_; }
  unsigned pending_inflight() const { return pending_inflight_; }
  unsigned submit_threshold() const { return submit_threshold_; }
  bool is_iopoll() const { return config_.flags & IORING_SETUP_IOPOLL; }

  struct UringWalIoRequest {
    enum class OpType : uint8_t {
      kWrite,
      kFsync,
    };

    OpType op = OpType::kWrite;
    int fd = -1;
    uint64_t offset = 0;
    uint32_t length = 0;
    BufferSlot* slot = nullptr;
    uint8_t* buffer = nullptr;
    std::chrono::steady_clock::time_point issue_ts;
  };

  UringWalIoRequest* AcquireRequest();
  void ReleaseRequest(UringWalIoRequest* req);

 private:
  IOStatus EnsureSpaceLocked();
  IOStatus SubmitQueuedLocked();
  IOStatus WaitForCompletionsLocked(unsigned min_complete,
                                    IODebugContext* dbg);
  // Submits `to_submit` pending SQEs and waits for `min_complete` CQEs in a
  // single io_uring_enter syscall, then drains all available CQE entries.
  IOStatus SubmitAndWaitLocked(unsigned to_submit, unsigned min_complete,
                                IODebugContext* dbg);
  void SetupRingPointers();
  void UnmapRings();

  UringWalFsConfig config_;
  unsigned submit_threshold_ = 0;
  unsigned pending_to_submit_ = 0;
  unsigned pending_inflight_ = 0;
  size_t buffer_size_ = 0;
  std::vector<BufferSlot> buffer_slots_;
  std::vector<BufferSlot*> buffer_pool_;
  void* registered_buf_base_ = nullptr;
  std::vector<struct iovec> registered_iovecs_;
  bool registered_buffers_ = false;
  std::vector<UringWalIoRequest*> request_pool_;

  int ring_fd_ = -1;
  struct io_uring_params params_ {};

  void* sq_ptr_ = nullptr;
  struct io_uring_sqe* sqes_ = nullptr;
  unsigned* sq_head_ = nullptr;
  unsigned* sq_tail_ = nullptr;
  unsigned* sq_mask_ = nullptr;
  unsigned* sq_ring_entries_ = nullptr;
  unsigned* sq_flags_ = nullptr;
  unsigned* sq_dropped_ = nullptr;
  unsigned* sq_array_ = nullptr;

  void* cq_ptr_ = nullptr;
  unsigned* cq_head_ = nullptr;
  unsigned* cq_tail_ = nullptr;
  unsigned* cq_mask_ = nullptr;
  unsigned* cq_ring_entries_ = nullptr;
  unsigned* cq_overflow_ = nullptr;
  unsigned* cq_flags_ = nullptr;
  struct io_uring_cqe* cqes_ = nullptr;

  size_t sring_sz_ = 0;
  size_t cring_sz_ = 0;
  bool initialized_ = false;
};

class UringWalWritableFile : public FSWritableFile {
 public:
  // Creates a new WAL file at fname using a freshly constructed IoUringContext
  // built from config.  Each UringWalWritableFile owns its ring independently.
  static IOStatus Open(const std::string& fname,
                       const UringWalFsConfig& config,
                       std::unique_ptr<FSWritableFile>* out);

  UringWalWritableFile(std::string fname, int fd,
                       std::unique_ptr<IoUringContext> context);
  ~UringWalWritableFile() override;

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
  IOStatus FlushBuffer(bool pad_to_alignment, bool acquire_next, IODebugContext* dbg);
  IOStatus TruncateInternal(uint64_t size, IODebugContext* dbg);

  std::string fname_;
  int fd_ = -1;
  std::unique_ptr<IoUringContext> context_;
  IoUringContext::BufferSlot* buffer_slot_ = nullptr;
  uint8_t* buffer_ = nullptr;
  uint8_t* tail_buffer_ = nullptr;
  size_t tail_size_ = 0;
  bool has_tail_buffer_ = false;
  size_t buffer_size_ = 0;
  size_t buffer_pos_ = 0;
  size_t alignment_ = 0;
  uint64_t file_offset_ = 0;
  uint64_t logical_size_ = 0;
};

}  // namespace plugin
}  // namespace rocksdb

