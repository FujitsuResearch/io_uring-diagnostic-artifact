# UringWalFS Plugin

A FileSystem wrapper plugin that routes WAL writes through a custom io_uring-based writable file while delegating all other operations to the underlying filesystem.

## Overview

UringWalFS is a small wrapper around the default RocksDB FileSystem. It overrides only `NewWritableFile()` and creates a custom WAL-only `FSWritableFile` when the request is identified as WAL. All non-WAL operations are delegated to the base FileSystem.

The custom WAL file overrides the key `FSWritableFile` methods:
- `Append` — buffers data into a registered buffer slot; submits when threshold is reached
- `Flush` — preserves partial-block tail data, submits and waits for all queued IOs, then truncates the file to logical size (no fsync)
- `Sync` — same as Flush, then issues an io_uring fsync
- `Close` — same as Sync, then closes file and ring
- `Fsync` — delegates to `Sync`
- `RangeSync` — no-op (plugin controls write timing via io_uring batching)
- `PositionedAppend` — returns `NotSupported`

io_uring is used via low-level syscalls (no liburing dependency). Each WAL file (`UringWalWritableFile`) owns its io_uring ring independently; the ring lifecycle is per-file.

## Build

Make:

```
make ROCKSDB_PLUGINS="uring_wal_fs"
```

CMake:

```
cmake .. -DROCKSDB_PLUGINS="uring_wal_fs"
```

## Usage

### C++ (static linking)

```cpp
#include "rocksdb/db.h"
#include "rocksdb/file_system.h"
#include "rocksdb/plugin/uring_wal_fs/uring_wal_fs.h"

rocksdb::plugin::UringWalFsConfig cfg;
cfg.queue_depth = 256;
cfg.flags = IORING_SETUP_SQPOLL;
cfg.submit_threshold = 128;

auto base_fs = rocksdb::FileSystem::Default();
auto wal_fs = std::make_shared<rocksdb::plugin::UringWalFS>(base_fs, cfg);

rocksdb::DBOptions db_opts;
db_opts.file_system = wal_fs;

rocksdb::DB* db = nullptr;
auto status = rocksdb::DB::Open(db_opts, "path/to/db", &db);
```

### WAL detection

WAL requests are detected using:
- `file_opts.io_options.type == IOType::kWAL`
- or a filename suffix of `.log` as a fallback

If neither condition matches, the request is delegated to the base FileSystem.

## Backend parameters

UringWalFS accepts `UringWalFsConfig` at construction time. This struct controls io_uring setup and is intended to be configured by the application when opening a DB instance.

```cpp
struct UringWalFsConfig {
  unsigned queue_depth = 16384;
  unsigned flags = 0;
  unsigned sq_thread_cpu = static_cast<unsigned>(-1);  // -1 = not pinned
  unsigned sq_thread_idle = 2000;                       // ms
  unsigned submit_threshold = 0;
};
```

- `queue_depth`: Number of entries in the io_uring submit queue
- `flags`: io_uring setup flags (e.g., `IORING_SETUP_SQPOLL`, `IORING_SETUP_IOPOLL`)
- `sq_thread_cpu`: CPU affinity for SQPOLL thread (when SQPOLL is enabled)
- `sq_thread_idle`: SQPOLL idle timeout in milliseconds
- `submit_threshold`: Number of queued SQEs before calling `io_uring_enter` to submit (0 means `queue_depth / 2`)

## Notes

- io_uring writes are queued in `Append()` and completion is enforced in `Sync()`/`Close()` to match WAL durability semantics.
- Each `UringWalWritableFile` owns its io_uring ring independently (one ring per WAL file). This avoids cross-file lock contention: sharing a single ring across files requires locking on every submission and completion path, which increased overhead in practice. The ring is still "shared" in the sense that multiple RocksDB writer threads may call `Append()`/`Sync()` on the same WAL file concurrently via RocksDB's group-writer path.
- `IORING_SETUP_DEFER_TASKRUN` is not used: it requires `IORING_SETUP_SINGLE_ISSUER`, which is incompatible with multi-thread WAL write access to the same file.

## Files

- `uring_wal_fs.h/.cc`: FileSystem wrapper and routing logic
- `uring_wal_io.h/.cc`: io_uring context and WAL writable file implementation
