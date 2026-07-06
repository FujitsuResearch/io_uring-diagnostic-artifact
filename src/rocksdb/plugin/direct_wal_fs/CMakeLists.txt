# CMake configuration for DirectWalFS plugin

set(direct_wal_fs_SOURCES
    ${CMAKE_CURRENT_SOURCE_DIR}/direct_wal_fs.cc
    ${CMAKE_CURRENT_SOURCE_DIR}/direct_wal_io.cc
)

set(direct_wal_fs_HEADERS
    ${CMAKE_CURRENT_SOURCE_DIR}/direct_wal_fs.h
    ${CMAKE_CURRENT_SOURCE_DIR}/direct_wal_io.h
)
