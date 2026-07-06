# ============================================================
# Makefile — RocksDB WAL io_uring plugin binaries
#
# Required environment variables:
#   ROCKSDB_INCLUDE  directory containing rocksdb/db.h etc.
#   ROCKSDB_LIB      directory containing librocksdb.a
#
# Usage (from the artifact root):
#   export ROCKSDB_INCLUDE=/path/to/install/include
#   export ROCKSDB_LIB=/path/to/install/lib
#   make -C src/rocksdb              # wal_bench (paper evaluation baseline)
#   make -C src/rocksdb all          # all 3 binaries
#   make -C src/rocksdb wal_bench_mincomp   # intervention: min_complete
#   make -C src/rocksdb wal_bench_taskrun   # intervention: taskrun_policy
#   make -C src/rocksdb clean
#
# See src/rocksdb/README.md for details
# ============================================================

ifndef ROCKSDB_INCLUDE
$(error ROCKSDB_INCLUDE is not set. Export it to your RocksDB include directory (see src/rocksdb/README.md).)
endif
ifndef ROCKSDB_LIB
$(error ROCKSDB_LIB is not set. Export it to the directory containing librocksdb.a (see src/rocksdb/README.md).)
endif

# ---------- Compiler settings ----------
CXX      := g++
CXXFLAGS := -std=c++20 -O2 -fno-rtti

# -I.. refers to one level above rocksdb/ = src/.
# This resolves #include "rocksdb/plugin/uring_wal_fs/..." includes.
INCLUDES := -I$(ROCKSDB_INCLUDE) -I..

LDLIBS   := $(ROCKSDB_LIB)/librocksdb.a \
             -lpthread -ldl -lz -lbz2 -lzstd -ltbb -lsnappy

PLUGIN_SRCS := \
        plugin/direct_wal_fs/direct_wal_fs.cc \
        plugin/direct_wal_fs/direct_wal_io.cc \
        plugin/uring_wal_fs/uring_wal_fs.cc \
        plugin/uring_wal_fs/uring_wal_io.cc
# ---------- Targets ----------
.PHONY: all clean

# Default: paper evaluation baseline only
all: wal_bench wal_bench_mincomp wal_bench_taskrun

# wal_bench -- baseline sweep measurement (paper §5.6)
wal_bench: wal_bench.cc $(PLUGIN_SRCS)
	$(CXX) $(CXXFLAGS) $(INCLUDES) $^ -o $@ $(LDLIBS)

# wal_bench_mincomp -- intervention: io_uring min_complete handle (Step 3-A)
wal_bench_mincomp: wal_bench_mincomp.cc $(PLUGIN_SRCS)
	$(CXX) $(CXXFLAGS) $(INCLUDES) $^ -o $@ $(LDLIBS)

# wal_bench_taskrun -- intervention: io_uring taskrun_policy handle (Step 3-B)
#   Kernel requirements:
#     uring_coop/sqpoll_coop  : Linux >= 5.19 (IORING_SETUP_COOP_TASKRUN)
#     uring_defer/sqpoll_defer: Linux >= 6.1  (IORING_SETUP_DEFER_TASKRUN)
wal_bench_taskrun: wal_bench_taskrun.cc $(PLUGIN_SRCS)
	$(CXX) $(CXXFLAGS) $(INCLUDES) $^ -o $@ $(LDLIBS)

clean:
	rm -f wal_bench wal_bench_mincomp wal_bench_taskrun
