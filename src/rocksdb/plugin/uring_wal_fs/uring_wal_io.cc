#include "rocksdb/plugin/uring_wal_fs/uring_wal_io.h"

#include <errno.h>
#include <fcntl.h>
#include <string.h>

#include <algorithm>
#include <cstdlib>
#include <shared_mutex>

namespace rocksdb {
namespace plugin {

namespace {

IOStatus IOErrorFromErrno(const char* msg) {
  return IOStatus::IOError(msg, std::string(strerror(errno)));
}

IOStatus IOErrorFromUringRes(const char* msg, int res) {
  if (res >= 0) {
    return IOStatus::IOError(msg, "unexpected success code");
  }
  return IOStatus::IOError(msg, std::string(strerror(-res)));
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

IoUringContext::IoUringContext(const UringWalFsConfig& config)
  : config_(config) {
  params_ = {};
  params_.flags = config_.flags;
  params_.sq_thread_cpu = config_.sq_thread_cpu;
  params_.sq_thread_idle = config_.sq_thread_idle;

  ring_fd_ = io_uring_setup(config_.queue_depth, &params_);
  if (ring_fd_ < 0) {
    ring_fd_ = -1;
    return;
  }

  if (config_.submit_threshold == 0) {
    submit_threshold_ = std::max(1u, config_.queue_depth / 2);
  } else {
    submit_threshold_ = config_.submit_threshold;
  }

  long page_size = sysconf(_SC_PAGESIZE);
  if (page_size <= 0) {
    page_size = 4096;
  }
  buffer_size_ = static_cast<size_t>(page_size);

  sring_sz_ = params_.sq_off.array + params_.sq_entries * sizeof(unsigned);
  cring_sz_ = params_.cq_off.cqes + params_.cq_entries * sizeof(struct io_uring_cqe);

  if (params_.features & IORING_FEAT_SINGLE_MMAP) {
    if (sring_sz_ > cring_sz_) {
      cring_sz_ = sring_sz_;
    } else {
      sring_sz_ = cring_sz_;
    }
  }

  sq_ptr_ = mmap(nullptr, sring_sz_, PROT_READ | PROT_WRITE,
                 MAP_SHARED | MAP_POPULATE, ring_fd_, IORING_OFF_SQ_RING);
  if (sq_ptr_ == MAP_FAILED) {
    sq_ptr_ = nullptr;
    close(ring_fd_);
    ring_fd_ = -1;
    return;
  }

  if (params_.features & IORING_FEAT_SINGLE_MMAP) {
    cq_ptr_ = sq_ptr_;
  } else {
    cq_ptr_ = mmap(nullptr, cring_sz_, PROT_READ | PROT_WRITE,
                   MAP_SHARED | MAP_POPULATE, ring_fd_, IORING_OFF_CQ_RING);
    if (cq_ptr_ == MAP_FAILED) {
      cq_ptr_ = nullptr;
      munmap(sq_ptr_, sring_sz_);
      sq_ptr_ = nullptr;
      close(ring_fd_);
      ring_fd_ = -1;
      return;
    }
  }

  sqes_ = static_cast<struct io_uring_sqe*>(
      mmap(nullptr, params_.sq_entries * sizeof(struct io_uring_sqe),
           PROT_READ | PROT_WRITE, MAP_SHARED | MAP_POPULATE, ring_fd_,
           IORING_OFF_SQES));
  if (sqes_ == MAP_FAILED) {
    sqes_ = nullptr;
    UnmapRings();
    close(ring_fd_);
    ring_fd_ = -1;
    return;
  }

  SetupRingPointers();

  size_t pool_size = static_cast<size_t>(config_.queue_depth) * 2;
  buffer_slots_.resize(pool_size);
  buffer_pool_.reserve(pool_size);
  request_pool_.reserve(pool_size);
  registered_iovecs_.resize(pool_size);

  if (posix_memalign(&registered_buf_base_, buffer_size_,
                     buffer_size_ * pool_size) != 0) {
    UnmapRings();
    if (ring_fd_ >= 0) {
      close(ring_fd_);
      ring_fd_ = -1;
    }
    return;
  }

  for (size_t i = 0; i < pool_size; ++i) {
    uint8_t* ptr = static_cast<uint8_t*>(registered_buf_base_) +
                   (buffer_size_ * i);
    buffer_slots_[i].ptr = ptr;
    buffer_slots_[i].index = static_cast<uint16_t>(i);
    buffer_pool_.push_back(&buffer_slots_[i]);
    registered_iovecs_[i].iov_base = ptr;
    registered_iovecs_[i].iov_len = buffer_size_;
  }

  int reg_ret = io_uring_register(ring_fd_, IORING_REGISTER_BUFFERS,
                                  registered_iovecs_.data(),
                                  static_cast<unsigned>(registered_iovecs_.size()));
  if (reg_ret == 0) {
    registered_buffers_ = true;
  }

  for (size_t i = 0; i < pool_size; ++i) {
    request_pool_.push_back(new UringWalIoRequest());
  }
  if (request_pool_.size() != pool_size) {
    if (registered_buffers_) {
      io_uring_register(ring_fd_, IORING_UNREGISTER_BUFFERS, nullptr, 0);
      registered_buffers_ = false;
    }
    free(registered_buf_base_);
    registered_buf_base_ = nullptr;
    buffer_pool_.clear();
    buffer_slots_.clear();
    registered_iovecs_.clear();
    for (auto* req : request_pool_) {
      delete req;
    }
    request_pool_.clear();
    UnmapRings();
    if (ring_fd_ >= 0) {
      close(ring_fd_);
      ring_fd_ = -1;
    }
    return;
  }

  initialized_ = true;
}

IoUringContext::~IoUringContext() {
  if (!initialized_) {
    return;
  }

  if (registered_buffers_) {
    io_uring_register(ring_fd_, IORING_UNREGISTER_BUFFERS, nullptr, 0);
    registered_buffers_ = false;
  }
  if (registered_buf_base_ != nullptr) {
    free(registered_buf_base_);
    registered_buf_base_ = nullptr;
  }
  buffer_pool_.clear();
  buffer_slots_.clear();
  registered_iovecs_.clear();
  for (auto* req : request_pool_) {
    delete req;
  }
  request_pool_.clear();

  UnmapRings();

  if (ring_fd_ >= 0) {
    close(ring_fd_);
    ring_fd_ = -1;
  }

  initialized_ = false;
}

void IoUringContext::SetupRingPointers() {
  sq_head_ = reinterpret_cast<unsigned*>(static_cast<char*>(sq_ptr_) +
                                        params_.sq_off.head);
  sq_tail_ = reinterpret_cast<unsigned*>(static_cast<char*>(sq_ptr_) +
                                        params_.sq_off.tail);
  sq_mask_ = reinterpret_cast<unsigned*>(static_cast<char*>(sq_ptr_) +
                                        params_.sq_off.ring_mask);
  sq_ring_entries_ = reinterpret_cast<unsigned*>(static_cast<char*>(sq_ptr_) +
                                                params_.sq_off.ring_entries);
  sq_flags_ = reinterpret_cast<unsigned*>(static_cast<char*>(sq_ptr_) +
                                         params_.sq_off.flags);
  sq_dropped_ = reinterpret_cast<unsigned*>(static_cast<char*>(sq_ptr_) +
                                           params_.sq_off.dropped);
  sq_array_ = reinterpret_cast<unsigned*>(static_cast<char*>(sq_ptr_) +
                                         params_.sq_off.array);

  cq_head_ = reinterpret_cast<unsigned*>(static_cast<char*>(cq_ptr_) +
                                        params_.cq_off.head);
  cq_tail_ = reinterpret_cast<unsigned*>(static_cast<char*>(cq_ptr_) +
                                        params_.cq_off.tail);
  cq_mask_ = reinterpret_cast<unsigned*>(static_cast<char*>(cq_ptr_) +
                                        params_.cq_off.ring_mask);
  cq_ring_entries_ = reinterpret_cast<unsigned*>(static_cast<char*>(cq_ptr_) +
                                                params_.cq_off.ring_entries);
  cq_overflow_ = reinterpret_cast<unsigned*>(static_cast<char*>(cq_ptr_) +
                                            params_.cq_off.overflow);
  cq_flags_ = reinterpret_cast<unsigned*>(static_cast<char*>(cq_ptr_) +
                                         params_.cq_off.flags);
  cqes_ = reinterpret_cast<struct io_uring_cqe*>(static_cast<char*>(cq_ptr_) +
                                               params_.cq_off.cqes);
}

void IoUringContext::UnmapRings() {
  if (sqes_ != nullptr && sqes_ != MAP_FAILED) {
    munmap(sqes_, params_.sq_entries * sizeof(struct io_uring_sqe));
    sqes_ = nullptr;
  }

  if (cq_ptr_ != nullptr && cq_ptr_ != MAP_FAILED &&
      !(params_.features & IORING_FEAT_SINGLE_MMAP)) {
    munmap(cq_ptr_, cring_sz_);
    cq_ptr_ = nullptr;
  }

  if (sq_ptr_ != nullptr && sq_ptr_ != MAP_FAILED) {
    munmap(sq_ptr_, sring_sz_);
    sq_ptr_ = nullptr;
  }
}

IOStatus IoUringContext::EnsureSpaceLocked() {
  __atomic_thread_fence(__ATOMIC_ACQUIRE);
  unsigned head = *sq_head_;
  unsigned tail = *sq_tail_;
  if (tail - head < *sq_ring_entries_) {
    return IOStatus::OK();
  }

  // SQ ring is full: flush pending SQEs and wait for at least one CQE in a
  // single syscall (via SubmitAndWaitLocked) so a slot becomes available.
  IOStatus status = SubmitAndWaitLocked(pending_to_submit_, config_.min_complete, nullptr);
  if (!status.ok()) {
    return status;
  }

  // SQPOLL mode: the kernel SQ thread updates sq_head_ asynchronously.
  // A load-acquire fence is required to observe the latest value written
  // by the kernel before re-checking whether the ring has free slots.
  __atomic_thread_fence(__ATOMIC_ACQUIRE);
  head = *sq_head_;
  tail = *sq_tail_;
  if (tail - head < *sq_ring_entries_) {
    return IOStatus::OK();
  }
  return IOStatus::IOError("io_uring SQ ring full");
}

IOStatus IoUringContext::SubmitQueuedLocked() {
  if (pending_to_submit_ == 0) {
    return IOStatus::OK();
  }

  // IORING_SQ_NEED_WAKEUP is written asynchronously by the kernel SQ poll
  // thread. Reading it requires a load-acquire fence, not a store-release.
  __atomic_thread_fence(__ATOMIC_ACQUIRE);
  unsigned flags = 0;
  if (sq_flags_ != nullptr && (*sq_flags_ & IORING_SQ_NEED_WAKEUP)) {
    flags |= IORING_ENTER_SQ_WAKEUP;
  }
  int ret = io_uring_enter(ring_fd_, pending_to_submit_, 0, flags);
  if (ret < 0) {
    return IOErrorFromErrno("io_uring_enter submit failed");
  }
  pending_inflight_ += pending_to_submit_;
  pending_to_submit_ = 0;
  return IOStatus::OK();
}

IOStatus IoUringContext::WaitForCompletionsLocked(unsigned min_complete,
                                                  IODebugContext* dbg) {
  if (pending_inflight_ == 0) {
    return IOStatus::OK();
  }

  IOStatus first_error = IOStatus::OK();
  while (pending_inflight_ > 0 && min_complete > 0) {
    // In SQPOLL mode the kernel SQ thread may have gone to sleep after the
    // last io_uring_enter. Re-check NEED_WAKEUP (with an acquire fence) and
    // send SQ_WAKEUP together with GETEVENTS to avoid a deadlock where the
    // kernel never drains inflight requests because the SQ thread is asleep.
    unsigned enter_flags = IORING_ENTER_GETEVENTS;
    if (sq_flags_ != nullptr && (config_.flags & IORING_SETUP_SQPOLL)) {
      __atomic_thread_fence(__ATOMIC_ACQUIRE);
      if (*sq_flags_ & IORING_SQ_NEED_WAKEUP) {
        enter_flags |= IORING_ENTER_SQ_WAKEUP;
      }
    }
    int ret = io_uring_enter(ring_fd_, 0, 1, enter_flags);
    if (ret < 0) {
      return IOErrorFromErrno("io_uring_enter wait failed");
    }

    unsigned head = *cq_head_;
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    unsigned tail = *cq_tail_;
    while (head != tail && pending_inflight_ > 0) {
      struct io_uring_cqe* cqe = &cqes_[head & *cq_mask_];
      UringWalIoRequest* req =
          reinterpret_cast<UringWalIoRequest*>(cqe->user_data);
      if (req != nullptr) {
        if (req->op == UringWalIoRequest::OpType::kWrite) {
          if (cqe->res < 0 && first_error.ok()) {
            first_error = IOErrorFromUringRes("io_uring write failed", cqe->res);
            AddCounter(dbg, "uring_wal_fs.completion_write_errors", 1);
          } else if (cqe->res >= 0 &&
                     static_cast<uint32_t>(cqe->res) != req->length &&
                     first_error.ok()) {
            first_error = IOStatus::IOError("io_uring write short");
            AddCounter(dbg, "uring_wal_fs.completion_short_writes", 1);
          }
        } else if (req->op == UringWalIoRequest::OpType::kFsync) {
          if (cqe->res < 0 && first_error.ok()) {
            first_error = IOErrorFromUringRes("io_uring fsync failed",
                                              cqe->res);
            AddCounter(dbg, "uring_wal_fs.completion_fsync_errors", 1);
          }
        }
        if (req->slot != nullptr) {
          ReleaseBuffer(req->slot);
        }
        ReleaseRequest(req);
      }
      head++;
      pending_inflight_--;
      if (min_complete > 0) {
        min_complete--;
      }
    }
    __atomic_thread_fence(__ATOMIC_RELEASE);
    *cq_head_ = head;
  }

  if (!first_error.ok()) {
    AddCounter(dbg, "uring_wal_fs.completion_errors", 1);
  }
  return first_error;
}

IOStatus IoUringContext::SubmitAndWaitLocked(unsigned to_submit,
                                             unsigned min_complete,
                                             IODebugContext* dbg) {
  if (to_submit == 0 && min_complete == 0) {
    return IOStatus::OK();
  }

  // Check SQPOLL wakeup flag with acquire fence before entering the kernel.
  unsigned enter_flags = IORING_ENTER_GETEVENTS;
  __atomic_thread_fence(__ATOMIC_ACQUIRE);
  if (sq_flags_ != nullptr && (*sq_flags_ & IORING_SQ_NEED_WAKEUP)) {
    enter_flags |= IORING_ENTER_SQ_WAKEUP;
  }

  // Single syscall: submit to_submit SQEs and block until min_complete CQEs
  // are available in the completion ring.
  int ret = io_uring_enter(ring_fd_, to_submit, min_complete, enter_flags);
  if (ret < 0) {
    return IOErrorFromErrno("io_uring_enter submit+wait failed");
  }
  pending_inflight_ += to_submit;
  pending_to_submit_ -= to_submit;

  // Drain all CQEs currently available in the ring.
  // In interrupt mode (non-IOPOLL), io_uring_enter above blocked until
  // min_complete CQEs were present, so this loop drains all of them.
  // In IOPOLL mode, only the completions that arrived so far are drained here;
  // any remaining inflight requests are handled by the fallback below.
  IOStatus first_error = IOStatus::OK();
  unsigned head = *cq_head_;
  __atomic_thread_fence(__ATOMIC_ACQUIRE);
  unsigned tail = *cq_tail_;
  while (head != tail && pending_inflight_ > 0) {
    struct io_uring_cqe* cqe = &cqes_[head & *cq_mask_];
    UringWalIoRequest* req =
        reinterpret_cast<UringWalIoRequest*>(cqe->user_data);
    if (req != nullptr) {
      if (req->op == UringWalIoRequest::OpType::kWrite) {
        if (cqe->res < 0 && first_error.ok()) {
          first_error = IOErrorFromUringRes("io_uring write failed", cqe->res);
          AddCounter(dbg, "uring_wal_fs.completion_write_errors", 1);
        } else if (cqe->res >= 0 &&
                   static_cast<uint32_t>(cqe->res) != req->length &&
                   first_error.ok()) {
          first_error = IOStatus::IOError("io_uring write short");
          AddCounter(dbg, "uring_wal_fs.completion_short_writes", 1);
        }
      } else if (req->op == UringWalIoRequest::OpType::kFsync) {
        if (cqe->res < 0 && first_error.ok()) {
          first_error = IOErrorFromUringRes("io_uring fsync failed", cqe->res);
          AddCounter(dbg, "uring_wal_fs.completion_fsync_errors", 1);
        }
      }
      if (req->slot != nullptr) {
        ReleaseBuffer(req->slot);
      }
      ReleaseRequest(req);
    }
    head++;
    pending_inflight_--;
  }
  __atomic_thread_fence(__ATOMIC_RELEASE);
  *cq_head_ = head;

  if (!first_error.ok()) {
    AddCounter(dbg, "uring_wal_fs.completion_errors", 1);
  }

  // IOPOLL mode: io_uring_enter polls rather than blocking, so not all
  // completions may be present after the first call. Drain the remainder
  // via the existing reliable polling loop.
  if (pending_inflight_ > 0) {
    IOStatus wait_status = WaitForCompletionsLocked(pending_inflight_, dbg);
    if (first_error.ok()) {
      first_error = wait_status;
    }
  }

  return first_error;
}

IOStatus IoUringContext::EnqueueWrite(int fd, const Slice& data,
                                      uint64_t offset, BufferSlot* slot,
                                      IODebugContext* dbg) {
  if (!initialized_) {
    return IOStatus::NotSupported("io_uring not initialized");
  }
  if (data.size() == 0) {
    return IOStatus::OK();
  }

  IOStatus status = EnsureSpaceLocked();
  if (!status.ok()) {
    return status;
  }

  UringWalIoRequest* req = AcquireRequest();
  if (req == nullptr) {
    IOStatus wait_status = SubmitAndWaitLocked(pending_to_submit_, pending_to_submit_ + pending_inflight_, dbg);
    if (!wait_status.ok()) {
      return wait_status;
    }
    req = AcquireRequest();
    if (req == nullptr) {
      return IOStatus::IOError("io_uring request pool exhausted");
    }
  }

  req->op = UringWalIoRequest::OpType::kWrite;
  req->fd = fd;
  req->offset = offset;
  req->length = static_cast<uint32_t>(data.size());
  req->slot = slot;
  req->buffer = slot != nullptr ? slot->ptr : nullptr;
  req->issue_ts = std::chrono::steady_clock::now();

  unsigned tail = *sq_tail_;
  unsigned index = tail & *sq_mask_;
  sq_array_[index] = index;

  struct io_uring_sqe* sqe = &sqes_[index];
  memset(sqe, 0, sizeof(*sqe));
  sqe->fd = fd;
  sqe->off = static_cast<__u64>(offset);
  sqe->len = static_cast<__u32>(data.size());
  sqe->user_data = reinterpret_cast<__u64>(req);

  if (registered_buffers_ && slot != nullptr) {
    // Use IORING_OP_WRITE_FIXED with pre-registered buffer
    sqe->opcode = IORING_OP_WRITE_FIXED;
    sqe->addr = reinterpret_cast<__u64>(slot->ptr);
    sqe->buf_index = slot->index;
  } else {
    // Use IORING_OP_WRITE with user-provided buffer
    sqe->opcode = IORING_OP_WRITE;
    sqe->addr = reinterpret_cast<__u64>(data.data());
  }

  __atomic_thread_fence(__ATOMIC_RELEASE);
  *sq_tail_ = tail + 1;
  pending_to_submit_++;

  if (pending_to_submit_ >= submit_threshold_) {
    status = SubmitQueuedLocked();
    if (!status.ok()) {
      return status;
    }
  }
  AddCounter(dbg, "uring_wal_fs.enqueued_writes", 1);
  return status;
}

IoUringContext::BufferSlot* IoUringContext::AcquireBuffer() {
  if (buffer_pool_.empty()) {
    return nullptr;
  }
  BufferSlot* buf = buffer_pool_.back();
  buffer_pool_.pop_back();
  return buf;
}

void IoUringContext::ReleaseBuffer(BufferSlot* slot) {
  if (slot == nullptr) {
    return;
  }
  buffer_pool_.push_back(slot);
}

IoUringContext::UringWalIoRequest* IoUringContext::AcquireRequest() {
  if (request_pool_.empty()) {
    return nullptr;
  }
  UringWalIoRequest* req = request_pool_.back();
  request_pool_.pop_back();
  return req;
}

void IoUringContext::ReleaseRequest(UringWalIoRequest* req) {
  if (req == nullptr) {
    return;
  }
  request_pool_.push_back(req);
}

IOStatus IoUringContext::SubmitFsync(int fd, IODebugContext* dbg) {
  if (!initialized_) {
    return IOStatus::NotSupported("io_uring not initialized");
  }

  IOStatus status = EnsureSpaceLocked();
  if (!status.ok()) {
    return status;
  }

  UringWalIoRequest* req = AcquireRequest();
  if (req == nullptr) {
    IOStatus wait_status = SubmitAndWaitLocked(pending_to_submit_, pending_to_submit_ + pending_inflight_, dbg);
    if (!wait_status.ok()) {
      return wait_status;
    }
    req = AcquireRequest();
    if (req == nullptr) {
      return IOStatus::IOError("io_uring request pool exhausted");
    }
  }

  req->op = UringWalIoRequest::OpType::kFsync;
  req->fd = fd;
  req->offset = 0;
  req->length = 0;
  req->slot = nullptr;
  req->buffer = nullptr;
  req->issue_ts = std::chrono::steady_clock::now();

  unsigned tail = *sq_tail_;
  unsigned index = tail & *sq_mask_;
  sq_array_[index] = index;

  struct io_uring_sqe* sqe = &sqes_[index];
  memset(sqe, 0, sizeof(*sqe));
  sqe->opcode = IORING_OP_FSYNC;
  sqe->fd = fd;
  sqe->fsync_flags = 0;
  sqe->user_data = reinterpret_cast<__u64>(req);

  __atomic_thread_fence(__ATOMIC_RELEASE);
  *sq_tail_ = tail + 1;
  pending_to_submit_++;

  return SubmitAndWaitLocked(pending_to_submit_, 1, dbg);
}

IOStatus IoUringContext::SubmitQueued(IODebugContext* dbg) {
  (void)dbg;
  if (!initialized_) {
    return IOStatus::NotSupported("io_uring not initialized");
  }

  return SubmitQueuedLocked();
}

IOStatus IoUringContext::SubmitAndWaitAll(IODebugContext* dbg) {
  AddCounter(dbg, "uring_wal_fs.submit_and_wait_calls", 1);
  unsigned to_submit = pending_to_submit_;
  unsigned total = pending_to_submit_ + pending_inflight_;
  if (total == 0) {
    return IOStatus::OK();
  }
  return SubmitAndWaitLocked(to_submit, total, dbg);
}

IOStatus IoUringContext::HarvestCompletions(IODebugContext* dbg) {
  AddCounter(dbg, "uring_wal_fs.harvest_calls", 1);
  if (pending_inflight_ == 0) {
    return IOStatus::OK();
  }

  // For IOPOLL mode, trigger kernel polling via io_uring_enter.
  // harvest_min_complete=0 (default): non-blocking — just tickle the kernel
  //   to do a single polling pass, then drain whatever CQEs are ready.
  // harvest_min_complete=N: ask the kernel to wait until at least N CQEs are
  //   available before returning. Capped to pending_inflight_ to avoid a
  //   deadlock where we wait for more completions than we have in-flight.
  // Non-IOPOLL modes never enter this branch, so harvest_min_complete has
  // zero effect on interrupt/sqpoll modes.
  if (is_iopoll()) {
    unsigned mc = (config_.harvest_min_complete > 0)
                  ? std::min(config_.harvest_min_complete, pending_inflight_)
                  : 0u;
    int ret = io_uring_enter(ring_fd_, 0, mc, IORING_ENTER_GETEVENTS);
    if (ret < 0 && errno != EAGAIN && errno != EBUSY) {
      return IOErrorFromErrno("io_uring_enter polling failed");
    }
  }

  IOStatus first_error = IOStatus::OK();

  unsigned head = *cq_head_;
  __atomic_thread_fence(__ATOMIC_ACQUIRE);
  unsigned tail = *cq_tail_;

  while (head != tail && pending_inflight_ > 0) {
    struct io_uring_cqe* cqe = &cqes_[head & *cq_mask_];
    UringWalIoRequest* req =
        reinterpret_cast<UringWalIoRequest*>(cqe->user_data);
    if (req != nullptr) {
      if (req->op == UringWalIoRequest::OpType::kWrite) {
        if (cqe->res < 0 && first_error.ok()) {
          first_error = IOErrorFromUringRes("io_uring write failed", cqe->res);
          AddCounter(dbg, "uring_wal_fs.completion_write_errors", 1);
        } else if (cqe->res >= 0 &&
                   static_cast<uint32_t>(cqe->res) != req->length &&
                   first_error.ok()) {
          first_error = IOStatus::IOError("io_uring write short");
          AddCounter(dbg, "uring_wal_fs.completion_short_writes", 1);
        }
      } else if (req->op == UringWalIoRequest::OpType::kFsync) {
        if (cqe->res < 0 && first_error.ok()) {
          first_error = IOErrorFromUringRes("io_uring fsync failed",
                                            cqe->res);
          AddCounter(dbg, "uring_wal_fs.completion_fsync_errors", 1);
        }
      }
      if (req->slot != nullptr) {
        ReleaseBuffer(req->slot);
      }
      ReleaseRequest(req);
    }
    head++;
    pending_inflight_--;
  }

  __atomic_thread_fence(__ATOMIC_RELEASE);
  *cq_head_ = head;

  if (!first_error.ok()) {
    AddCounter(dbg, "uring_wal_fs.completion_errors", 1);
  }
  return first_error;
}

UringWalWritableFile::UringWalWritableFile(std::string fname, int fd,
                                           std::unique_ptr<IoUringContext> context)
    : fname_(std::move(fname)), fd_(fd), context_(std::move(context)) {}

IOStatus UringWalWritableFile::Open(const std::string& fname,
                                    const UringWalFsConfig& config,
                                    std::unique_ptr<FSWritableFile>* out) {
  auto context = std::make_unique<IoUringContext>(config);
  if (!context->initialized()) {
    return IOStatus::IOError("UringWalWritableFile::Open: io_uring init failed",
                             fname);
  }

  int flags = O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC | O_DIRECT;
  int fd = open(fname.c_str(), flags, 0644);
  if (fd < 0) {
    return IOErrorFromErrnoWithPath("open WAL file failed", fname);
  }
  std::unique_ptr<UringWalWritableFile> file(
      new UringWalWritableFile(fname, fd, std::move(context)));
  IOStatus status = file->InitAlignedBuffer();
  if (!status.ok()) {
    file->Close(IOOptions(), nullptr);
    return status;
  }
  out->reset(file.release());
  return IOStatus::OK();
}

UringWalWritableFile::~UringWalWritableFile() {
  if (fd_ >= 0) {
    IOOptions opts;
    Close(opts, nullptr);
  }
  if (buffer_slot_ != nullptr) {
    context_->ReleaseBuffer(buffer_slot_);
    buffer_slot_ = nullptr;
    buffer_ = nullptr;
  }
  if (tail_buffer_ != nullptr) {
    free(tail_buffer_);
    tail_buffer_ = nullptr;
  }
}

IOStatus UringWalWritableFile::InitAlignedBuffer() {
  long page_size = sysconf(_SC_PAGESIZE);
  if (page_size <= 0) {
    page_size = 4096;
  }
  alignment_ = static_cast<size_t>(page_size);
  buffer_size_ = context_->buffer_size();
  buffer_pos_ = 0;

  buffer_slot_ = context_->AcquireBuffer();
  if (buffer_slot_ == nullptr) {
    return IOStatus::IOError("io_uring buffer pool exhausted");
  }
  buffer_ = buffer_slot_->ptr;
  return IOStatus::OK();
}

IOStatus UringWalWritableFile::FlushBuffer(bool pad_to_alignment,
                                           bool acquire_next, IODebugContext* dbg) {
  if (buffer_pos_ == 0) {
    if (!acquire_next) {
      return IOStatus::OK();
    }
    if (buffer_ == nullptr) {
      buffer_slot_ = context_->AcquireBuffer();
      if (buffer_slot_ == nullptr) {
        AddCounter(dbg, "uring_wal_fs.buffer_pool_waits", 1);
        IOStatus wait_status = context_->SubmitAndWaitAll(dbg);
        if (!wait_status.ok()) {
          return wait_status;
        }
        buffer_slot_ = context_->AcquireBuffer();
      }
      if (buffer_slot_ == nullptr) {
        return IOStatus::IOError("io_uring buffer pool exhausted");
      }
      buffer_ = buffer_slot_->ptr;
    }
    return IOStatus::OK();
  }

  if (pad_to_alignment && buffer_pos_ < buffer_size_) {
    AddCounter(dbg, "uring_wal_fs.padded_write_bytes", buffer_size_ - buffer_pos_);
    memset(buffer_ + buffer_pos_, 0, buffer_size_ - buffer_pos_);
  }

  Slice data(reinterpret_cast<const char*>(buffer_), buffer_size_);
  IOStatus status = context_->EnqueueWrite(fd_, data, file_offset_, buffer_slot_, dbg);
  if (status.ok()) {
    file_offset_ += buffer_size_;
    buffer_pos_ = 0;
    buffer_ = nullptr;
    buffer_slot_ = nullptr;
    if (acquire_next) {
      buffer_slot_ = context_->AcquireBuffer();
      if (buffer_slot_ == nullptr) {
        AddCounter(dbg, "uring_wal_fs.buffer_pool_waits", 1);
        IOStatus wait_status = context_->SubmitAndWaitAll(dbg);
        if (!wait_status.ok()) {
          return wait_status;
        }
        buffer_slot_ = context_->AcquireBuffer();
      }
      if (buffer_slot_ == nullptr) {
        return IOStatus::IOError("io_uring buffer pool exhausted");
      }
      buffer_ = buffer_slot_->ptr;
    }
  } else {
    AddCounter(dbg, "uring_wal_fs.append_errors", 1);
  }
  return status;
}

IOStatus UringWalWritableFile::Append(const Slice& data,
                                      const IOOptions& options,
                                      IODebugContext* dbg) {
  (void)options;
  AddCounter(dbg, "uring_wal_fs.append_calls", 1);
  AddCounter(dbg, "uring_wal_fs.logical_bytes", data.size());
  size_t remaining = data.size();
  const char* src = data.data();
  while (remaining > 0) {
    if (buffer_ == nullptr) {
      if (has_tail_buffer_ && tail_size_ > 0) {
        AddCounter(dbg, "uring_wal_fs.tail_restore_calls", 1);
        buffer_slot_ = context_->AcquireBuffer();
        if (buffer_slot_ == nullptr) {
          AddCounter(dbg, "uring_wal_fs.buffer_pool_waits", 1);
          IOStatus wait_status = context_->SubmitAndWaitAll(dbg);
          if (!wait_status.ok()) {
            return wait_status;
          }
          buffer_slot_ = context_->AcquireBuffer();
        }
        if (buffer_slot_ == nullptr) {
          return IOStatus::IOError("io_uring buffer pool exhausted");
        }
        buffer_ = buffer_slot_->ptr;
        memcpy(buffer_, tail_buffer_, tail_size_);
        buffer_pos_ = tail_size_;
        file_offset_ = (logical_size_ / buffer_size_) * buffer_size_;
        has_tail_buffer_ = false;
        tail_size_ = 0;
      }
      if (buffer_ == nullptr) {
        IOStatus ensure_status = FlushBuffer(false, true, dbg);
        if (!ensure_status.ok()) {
          return ensure_status;
        }
      }
    }
    size_t space = buffer_size_ - buffer_pos_;
    size_t to_copy = std::min(space, remaining);
    memcpy(buffer_ + buffer_pos_, src, to_copy);
    buffer_pos_ += to_copy;
    src += to_copy;
    remaining -= to_copy;
    logical_size_ += to_copy;
    AddCounter(dbg, "uring_wal_fs.append_bytes", to_copy);

    if (buffer_pos_ == buffer_size_) {
      IOStatus status = FlushBuffer(false, true, dbg);
      if (!status.ok()) {
        return status;
      }
      // Harvest completions if queue is getting full
      if (context_->pending_inflight() >= context_->submit_threshold()) {
        IOStatus harvest_status = context_->HarvestCompletions(dbg);
        if (!harvest_status.ok()) {
          return harvest_status;
        }
      }
    }
  }
  return IOStatus::OK();
}

IOStatus UringWalWritableFile::Close(const IOOptions& options,
                                     IODebugContext* dbg) {
  (void)options;
  AddCounter(dbg, "uring_wal_fs.close_calls", 1);
  IOStatus status = FlushBuffer(true, false, dbg);
  if (!status.ok()) {
    return status;
  }
  status = context_->SubmitAndWaitAll(dbg);
  if (!status.ok()) {
    return status;
  }

  if (buffer_slot_ != nullptr) {
    context_->ReleaseBuffer(buffer_slot_);
    buffer_slot_ = nullptr;
    buffer_ = nullptr;
  }

  if (fd_ >= 0) {
    IOStatus ts = TruncateInternal(logical_size_, dbg);
    close(fd_);
    fd_ = -1;
    return ts;
  }
  return IOStatus::OK();
}

IOStatus UringWalWritableFile::Flush(const IOOptions& options,
                                     IODebugContext* dbg) {
  (void)options;
  AddCounter(dbg, "uring_wal_fs.flush_calls", 1);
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
  IOStatus status = FlushBuffer(true, false, dbg);
  if (!status.ok()) {
    AddCounter(dbg, "uring_wal_fs.flush_errors", 1);
    return status;
  }
  status = context_->SubmitQueued(dbg);
  if (!status.ok()) {
    AddCounter(dbg, "uring_wal_fs.flush_errors", 1);
    return status;
  }
  status = context_->HarvestCompletions(dbg);
  if (!status.ok()) {
    AddCounter(dbg, "uring_wal_fs.flush_errors", 1);
    return status;
  }
  
  // Truncate file to logical size to match exact data written
  {
    IOStatus ts = TruncateInternal(logical_size_, dbg);
    if (!ts.ok()) {
      AddCounter(dbg, "uring_wal_fs.flush_errors", 1);
      return ts;
    }
  }

  return status;
}

IOStatus UringWalWritableFile::Sync(const IOOptions& options,
                                    IODebugContext* dbg) {
  (void)options;
  AddCounter(dbg, "uring_wal_fs.sync_calls", 1);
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
  IOStatus status = FlushBuffer(true, false, dbg);
  if (!status.ok()) {
    return status;
  }
  status = context_->SubmitAndWaitAll(dbg);
  if (!status.ok()) {
    return status;
  }
  {
    IOStatus ts = TruncateInternal(logical_size_, dbg);
    if (!ts.ok()) {
      return ts;
    }
  }

  // In IOPOLL mode, io_uring_enter cannot execute non-polling operations like fsync.
  // Use regular fsync(2) syscall instead.
  if (context_->is_iopoll()) {
    if (fsync(fd_) != 0) {
      AddCounter(dbg, "uring_wal_fs.sync_errors", 1);
      return IOErrorFromErrno("fsync failed");
    }
  } else {
    status = context_->SubmitFsync(fd_, dbg);
    if (!status.ok()) {
      AddCounter(dbg, "uring_wal_fs.sync_errors", 1);
    }
  }
  return status;
}

IOStatus UringWalWritableFile::PositionedAppend(const Slice& /* data */,
                                                uint64_t /* offset */,
                                                const IOOptions& /* options */,
                                                IODebugContext* /* dbg */) {
  return IOStatus::NotSupported("PositionedAppend");
}

IOStatus UringWalWritableFile::PositionedAppend(
    const Slice& /* data */, uint64_t /* offset */,
    const IOOptions& /* options */,
    const DataVerificationInfo& /* verification_info */,
    IODebugContext* /* dbg */) {
  return IOStatus::NotSupported("PositionedAppend");
}

IOStatus UringWalWritableFile::TruncateInternal(uint64_t size,
                                                IODebugContext* dbg) {
  AddCounter(dbg, "uring_wal_fs.truncate_calls", 1);

  // Flush any data sitting in the in-memory buffer, then drain all inflight
  // io_uring requests so the file reflects everything up to logical_size_.
  IOStatus status = FlushBuffer(true, false, dbg);
  if (!status.ok()) {
    return status;
  }
  status = context_->SubmitAndWaitAll(dbg);
  if (!status.ok()) {
    return status;
  }

  // Release the current write buffer.
  if (buffer_slot_ != nullptr) {
    context_->ReleaseBuffer(buffer_slot_);
    buffer_slot_ = nullptr;
    buffer_ = nullptr;
  }
  buffer_pos_ = 0;

  // Determine tail state for the new size.
  // If size % buffer_size_ == 0, no partial tail is needed.
  // If tail_buffer_ already holds exactly the right content (e.g. prepared by
  // Flush/Sync before calling us), keep it.  Otherwise invalidate for safety.
  uint64_t aligned_offset = (size / buffer_size_) * buffer_size_;
  size_t tail_needed = static_cast<size_t>(size - aligned_offset);
  if (tail_needed == 0) {
    has_tail_buffer_ = false;
    tail_size_ = 0;
  } else if (has_tail_buffer_ && tail_size_ == tail_needed) {
    // tail_buffer_ is already valid; leave has_tail_buffer_ / tail_size_ intact.
  } else {
    has_tail_buffer_ = false;
    tail_size_ = 0;
  }

  // Truncate the file to the requested size.
  if (ftruncate(fd_, static_cast<off_t>(size)) != 0) {
    AddCounter(dbg, "uring_wal_fs.truncate_errors", 1);
    has_tail_buffer_ = false;
    tail_size_ = 0;
    return IOErrorFromErrno("ftruncate failed");
  }

  // Bring all state variables into consistency with the new size.
  logical_size_ = size;
  file_offset_ = aligned_offset;

  return IOStatus::OK();
}

IOStatus UringWalWritableFile::Truncate(uint64_t size,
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

IOStatus UringWalWritableFile::Fsync(const IOOptions& options, IODebugContext* dbg) {
  AddCounter(dbg, "uring_wal_fs.fsync_calls", 1);
  return Sync(options, dbg);
}

IOStatus UringWalWritableFile::RangeSync(uint64_t /* offset */,
                                         uint64_t /* nbytes */,
                                         const IOOptions& /* options */,
                                         IODebugContext* dbg) {
  // RangeSync is a hint to incrementally flush dirty pages (wal_bytes_per_sync).
  // This plugin controls write timing via io_uring batching, so we treat
  // RangeSync as a no-op (equivalent to wal_bytes_per_sync=0).
  AddCounter(dbg, "uring_wal_fs.range_sync_ignored", 1);
  return IOStatus::OK();
}

IOStatus UringWalWritableFile::InvalidateCache(size_t /* offset */,
                                               size_t /* length */) {
  // O_DIRECT bypasses the page cache; nothing to invalidate.
  return IOStatus::OK();
}

IOStatus UringWalWritableFile::Allocate(uint64_t offset, uint64_t len,
                                        const IOOptions& /* options */,
                                        IODebugContext* dbg) {
  AddCounter(dbg, "uring_wal_fs.allocate_calls", 1);
  AddCounter(dbg, "uring_wal_fs.allocate_bytes", len);
  // Pre-allocate file space
  if (fallocate(fd_, 0, static_cast<off_t>(offset),
                static_cast<off_t>(len)) != 0) {
    AddCounter(dbg, "uring_wal_fs.allocate_errors", 1);
    return IOErrorFromErrno("fallocate failed");
  }
  return IOStatus::OK();
}

uint64_t UringWalWritableFile::GetFileSize(const IOOptions& /* options */,
                                           IODebugContext* /* dbg */) {
  return logical_size_;
}

}  // namespace plugin
}  // namespace rocksdb

