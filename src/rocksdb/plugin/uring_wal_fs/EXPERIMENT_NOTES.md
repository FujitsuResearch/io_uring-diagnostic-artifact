# UringWalFS Experiment Notes

This plugin is intended for comparing io_uring mode differences on
latency-critical WAL paths. The goal is to keep the data path simple and
repeatable while isolating WAL I/O on a separate device.

## Assumptions

- WAL writes are the latency-critical path under study.
- io_uring mode differences are evaluated by configuring io_uring flags.
- WAL files are placed on a dedicated device to avoid interference from
  other DB data.
- WAL I/O is forced through O_DIRECT at file open time for consistency.

## Separating WAL and data devices

Use separate mount points and point RocksDB to different directories.
WAL uses `DBOptions::wal_dir`, while data uses the DB path (and optionally
`DBOptions::db_paths` for multiple data tiers).

### Example filesystem layout

- Data device mounted at `/mnt/rocksdb_data`
- WAL device mounted at `/mnt/rocksdb_wal`

Example directory layout:

- `/mnt/rocksdb_data/mydb`
- `/mnt/rocksdb_wal/mydb_wal`

### Example DBOptions

```cpp
rocksdb::DBOptions db_opts;

db_opts.wal_dir = "/mnt/rocksdb_wal/mydb_wal";

auto status = rocksdb::DB::Open(db_opts, "/mnt/rocksdb_data/mydb", &db);
```

If you want multiple data paths, use `db_paths`:

```cpp
rocksdb::DBOptions db_opts;

db_opts.wal_dir = "/mnt/rocksdb_wal/mydb_wal";

db_opts.db_paths.emplace_back("/mnt/rocksdb_data/mydb", 100ULL * 1024 * 1024 * 1024);

auto status = rocksdb::DB::Open(db_opts, "/mnt/rocksdb_data/mydb", &db);
```

## io_uring mode parameters

Use `UringWalFsConfig` to control io_uring setup flags and queue depth.
This is the primary mechanism for comparing io_uring modes.

```cpp
rocksdb::plugin::UringWalFsConfig cfg;

cfg.queue_depth = 256;
cfg.flags = IORING_SETUP_SQPOLL; // or IORING_SETUP_IOPOLL
cfg.sq_thread_cpu = 2;           // optional
cfg.sq_thread_idle = 1000;       // optional
```

## Practical checklist

- Mount separate devices for WAL and data paths.
- Set `DBOptions::wal_dir` to the WAL device path.
- Optionally set `DBOptions::db_paths` for data placement control.
- Configure `UringWalFsConfig` for the io_uring mode under test.
- If strict O_DIRECT is required, add O_DIRECT to the WAL open flags and
  address buffer alignment as needed.
