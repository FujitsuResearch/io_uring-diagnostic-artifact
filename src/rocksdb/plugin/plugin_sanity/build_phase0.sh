#!/bin/bash
# build_phase0.sh
#
# Build script for the Phase 0 Sanity Check program
#
# Prerequisites:
#   - Set ROCKSDB_INCLUDE to the RocksDB public header directory
#     (rocksdb/db.h etc. must exist under ${ROCKSDB_INCLUDE}/rocksdb/)
#   - Set ROCKSDB_LIB to the directory containing librocksdb.a
#   - Plugin sources (direct_wal_fs/, uring_wal_fs/) must exist
#     under the same plugin/ directory as this script
#   - liburing must be installed on the system
#
# Usage:
#   export ROCKSDB_INCLUDE=/path/to/install/include  # directory containing rocksdb/db.h etc.
#   export ROCKSDB_LIB=/path/to/install/lib          # directory containing librocksdb.a
#   bash src/rocksdb/plugin/optional_exploratory/build_phase0.sh
#
# See src/rocksdb/README.md for details
#
# Output: produces the phase0_sanity binary in the optional_exploratory/ directory

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
: "${ROCKSDB_INCLUDE:?'ROCKSDB_INCLUDE is not set. Export it to your RocksDB include directory (see src/rocksdb/README.md).'}"
: "${ROCKSDB_LIB:?'ROCKSDB_LIB is not set. Export it to the directory containing librocksdb.a (see src/rocksdb/README.md).'}"
PLUGIN_DIR="$(dirname "${SCRIPT_DIR}")"           # parent of optional_exploratory/ = plugin/
ROCKSDB_SRC="$(dirname "${PLUGIN_DIR}")"           # parent of plugin/ = rocksdb/
WORKSPACE_ROOT="$(dirname "${ROCKSDB_SRC}")"       # parent of rocksdb/ = src/

# Include paths:
#   - Installed headers (rocksdb/db.h etc.)
#   - Workspace root (resolves plugin-internal includes like rocksdb/plugin/**/*.h)
INCLUDES=(
  "-I${ROCKSDB_INCLUDE}"
  "-I${WORKSPACE_ROOT}"
)

# Plugin source files
PLUGIN_SOURCES=(
  "${PLUGIN_DIR}/direct_wal_fs/direct_wal_fs.cc"
  "${PLUGIN_DIR}/direct_wal_fs/direct_wal_io.cc"
  "${PLUGIN_DIR}/uring_wal_fs/uring_wal_fs.cc"
  "${PLUGIN_DIR}/uring_wal_fs/uring_wal_io.cc"
)

MAIN_SOURCE="${SCRIPT_DIR}/phase0_sanity.cc"
OUTPUT="${SCRIPT_DIR}/phase0_sanity"

echo "=== Building Phase 0 Sanity Check ==="
echo "  Source      : ${MAIN_SOURCE}"
echo "  Plugin srcs : ${#PLUGIN_SOURCES[@]} files"
echo "  Output      : ${OUTPUT}"
echo ""

g++ -std=c++20 \
    -O2 \
    -fno-rtti \
    "${INCLUDES[@]}" \
    "${MAIN_SOURCE}" \
    "${PLUGIN_SOURCES[@]}" \
    -o "${OUTPUT}" \
    "${ROCKSDB_LIB}/librocksdb.a" \
    -lpthread \
    -ldl \
    -lz \
    -lbz2 \
    -lzstd \
    -luring \
    -ltbb \
    -lsnappy \
    2>&1

echo ""
echo "✓ Build successful: ${OUTPUT}"
echo ""
echo "Usage examples:"
echo ""
echo "  # Default RocksDB (buffered WAL)"
echo "  ${OUTPUT} --mode default"
echo ""
echo "  # Direct plugin (O_DIRECT + pwrite/fsync)"
echo "  ${OUTPUT} --mode direct"
echo ""
echo "  # io_uring plugin (O_DIRECT + io_uring)"
echo "  ${OUTPUT} --mode uring"
echo ""
echo "  # Skip unit test, RocksDB integration only"
echo "  ${OUTPUT} --mode direct --skip-unit-test"
echo ""
echo "  # Skip RocksDB test, unit test only"
echo "  ${OUTPUT} --mode uring --skip-rocksdb-test"
