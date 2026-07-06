# Build Instructions

## Microbenchmark

```bash
cd src/microbench
make        # builds the io_uring benchmark binary (uring_bench)
```

## RocksDB WAL io_uring Plugin

```bash
export ROCKSDB_INCLUDE=/path/to/install/include  # directory containing rocksdb/db.h etc.
export ROCKSDB_LIB=/path/to/install/lib          # directory containing librocksdb.a
bash src/rocksdb/plugin/make -C src/rocksdb wal_bench
bash src/rocksdb/plugin/make -C src/rocksdb wal_bench_mincomp
bash src/rocksdb/plugin/make -C src/rocksdb wal_bench_taskrun
```

See `src/rocksdb/README.md` for full build details and prerequisites.
RocksDB source tree is **not** required; only the installed headers and static library are needed.
