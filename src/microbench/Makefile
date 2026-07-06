CC = gcc
CFLAGS = -O2 -Wall -Wextra -D_GNU_SOURCE -Iinclude
LDFLAGS =

PROGRAMS = uring_bench

.PHONY: all clean

all: $(PROGRAMS)

$(PROGRAMS): %: %.o
	$(CC) $(CFLAGS) -o $@ $< $(LDFLAGS)

%.o: %.c
	$(CC) $(CFLAGS) -c -o $@ $<

clean:
	rm -f $(PROGRAMS) *.o
