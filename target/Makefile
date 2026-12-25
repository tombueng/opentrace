CC = arm-linux-gnueabi-gcc
CFLAGS = -march=armv5te -marm -mfloat-abi=soft -Os -Wall -Wextra \
         -ffreestanding -fno-builtin -fno-stack-protector -fno-pic
LDFLAGS = -nostdlib -static -s -Wl,-N -Wl,--build-id=none -no-pie -Wl,--no-warn-rwx-segments

all: ownd otdog

# the device service otd is built in otd/ (make -C target/otd arm host); ownd/ownui are the fallback sources

fpgaprobe: fpgaprobe.c
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $< -lgcc

clean:
	rm -f fpgaprobe

banner: banner.c
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $< -lgcc

bootfill: bootfill.c
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $< -lgcc

fbtest: fbtest.c font5x7.h
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $< -lgcc

acq: acq.c
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $< -lgcc

ownscope: ownscope.c font5x7.h
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $< -lgcc

ownd: ownd.c
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $< -lgcc

ownui: ownui.c
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $< -lgcc

otdog: otdog.c
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $< -lgcc
