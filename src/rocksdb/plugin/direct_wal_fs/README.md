# DirectWalFS Plugin

A RocksDB WAL filesystem plugin that uses the O_DIRECT flag. Does not use io_uring; instead uses standard `pwrite(2)` and `fsync(2)`.

## Purpose

Plugin designed to isolate and separately measure the effects of O_DIRECT and io_uring through comparison experiments with uring_wal_fs.

**Measurable effects:**
- **DirectWalFS only**: effect of O_DIRECT
- **UringWalFS**: combined effect of O_DIRECT + io_uring batching
- **Difference**: effect of io_uring batching

## Features

- **Simple implementation**: no io_uring dependency
- **O_DIRECT flag**: bypasses the page cache for direct I/O
- **Alignment support**: allocates page-aligned buffers
- **Measurement counters**: tracks per-operation details via IODebugContext

## Usage

### Build

You must include this plugin in rocksdb's CMakeLists.txt.

```cmake
add_subdirectory(plugin/direct_wal_fs)
```

### Load

```cpp
#include "rocksdb/plugin/direct_wal_fs/direct_wal_fs.h"

auto base_fs = rocksdb::FileSystem::Default();
auto direct_wal_fs = std::make_shared<rocksdb::plugin::DirectWalFS>(base_fs);
// Or via the external C interface:
auto direct_wal_fs = std::shared_ptr<rocksdb::FileSystem>(
    rocksdb::plugin::NewDirectWalFS(base_fs)
);
```

### Use with RocksDB

```cpp
rocksdb::DBOptions options;
options.file_system = direct_wal_fs;
// ... set other options
rocksdb::DB* db;
rocksdb::Status s = rocksdb::DB::Open(options, dbname, &db);
```

## Counters

The following counters are available:

- `direct_wal_fs.delegate.non_wal`: number of delegated non-WAL files
- `direct_wal_fs.using_direct`: number of files opened with O_DIRECT  
- `direct_wal_fs.append_calls`: number of Append() calls
- `direct_wal_fs.append_bytes`: total bytes written by Append()
- `direct_wal_fs.flush_calls`: number of Flush() calls
- `direct_wal_fs.sync_calls`: number of Sync() calls
- `direct_wal_fs.close_calls`: number of Close() calls
- `direct_wal_fs.write_errors`: number of pwrite errors
- `direct_wal_fs.sync_errors`: number of fsync errors
- `direct_wal_fs.flush_buffer_bytes`: bytes written by FlushBuffer

## Implementation Comparison

### DirectWalFS

```
WAL Write
  ↓
Append to in-memory aligned buffer
  ↓
Buffer full → write to file_offset via pwrite(2) without holding a lock
  ↓
Flush/Sync → pad alignment → ftruncate → fsync(2)
```

### UringWalFS

```
WAL Write
  ↓
Append to io_uring registered buffer
  ↓
Buffer full → enqueue to io_uring queue
  ↓
Threshold reached → batch submit via io_uring_enter
  ↓
Flush/Sync → wait for completion → io_uring fsync
```

## Edge Cases

- **Filesystem without O_DIRECT support**: open fails
- **Alignment requirement**: all writes must be page-aligned
- **Large buffer**: handled with a single 4 KB buffer (memory-efficiency priority)
