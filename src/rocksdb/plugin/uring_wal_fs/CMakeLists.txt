# CMake configuration for UringWalFS plugin

set(uring_wal_fs_SOURCES
    ${CMAKE_CURRENT_SOURCE_DIR}/uring_wal_fs.cc
    ${CMAKE_CURRENT_SOURCE_DIR}/uring_wal_io.cc
)

set(uring_wal_fs_HEADERS
    ${CMAKE_CURRENT_SOURCE_DIR}/uring_wal_fs.h
    ${CMAKE_CURRENT_SOURCE_DIR}/uring_wal_io.h
)

