# Make configuration for UringWalFS plugin

uring_wal_fs_SOURCES = \
	plugin/uring_wal_fs/uring_wal_fs.cc \
	plugin/uring_wal_fs/uring_wal_io.cc

uring_wal_fs_HEADERS = \
	plugin/uring_wal_fs/uring_wal_fs.h \
	plugin/uring_wal_fs/uring_wal_io.h

uring_wal_fs_CXXFLAGS =
