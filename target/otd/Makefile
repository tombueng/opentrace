# otd: the device service. `make arm` -> otd (ARM binary, no libc), `make host` -> otd_host (x86 with simulated FPGA).
# the vector splash renderer lives in ../splash.c (shared with the host test of tools/splash_test.py), not copied
CORE = main.c link.c pairing.c sha256.c busgold.c config.c ui.c hw.c profile.c stat.c measure.c menu.c dsp.c proc.c trend.c detect.c autodet.c history.c ref.c mask.c analog.c vert.c led.c sound.c extras.c busview.c busdec.c busstream.c busnode.c insight.c integrity.c intg_live.c intg_text.c overlay.c horiz.c tour.c tips.c guide.c snap.c auto.c ../splash.c
HDR = profile.h pairing.h pairing_ui.inc sha256.h busview.h busview_ui.inc busview_help.inc insight.h integrity.h integrity_ui.inc ui_extra.inc sound_help.inc otd.h platform.h hw.h detect.h ../splash.h ../splash_data.h

ARM_CC = arm-linux-gnueabi-gcc
ARM_CFLAGS = -march=armv5te -marm -mfloat-abi=soft -Os -Wall -Wextra -ffreestanding -fno-builtin -fno-stack-protector -fno-pic -fno-strict-aliasing
ARM_LDFLAGS = -nostdlib -static -Wl,-N -Wl,--build-id=none -no-pie -Wl,--no-warn-rwx-segments

HOST_CFLAGS = -DHOST -O2 -g -Wall -Wextra -fno-strict-aliasing
# line coverage (tools/coverage.py): make COV=1 builds the host binaries with gcov instrumentation; the *.gcda files land next to them
ifdef COV
HOST_CFLAGS += --coverage -O1
endif

# sanitizer build (tools/otd_fuzz.py): every undefined behaviour and every memory error ends the process
# shift-base is off: GCC defines "<<" of a negative value as arithmetic (documented), the code uses it on purpose
ASAN_FLAGS = -fsanitize=address,undefined -fno-sanitize=shift-base -fno-sanitize-recover=all -fno-omit-frame-pointer -g -O1
HOST_ASAN_CFLAGS = -DHOST $(ASAN_FLAGS) -Wall -Wextra -fno-strict-aliasing

all: arm host

arm: otd

otd.elf: $(CORE) platform_arm.c $(HDR)
	$(ARM_CC) $(ARM_CFLAGS) -I.. $(ARM_LDFLAGS) -o $@ $(CORE) platform_arm.c -lgcc

# the stripped binary is what goes to the device; the check shows that no undefined symbol is left in the unstripped one
otd: otd.elf
	@u=$$(arm-linux-gnueabi-nm -u otd.elf); if [ -n "$$u" ]; then echo "undefined symbols:"; echo "$$u"; exit 1; fi
	arm-linux-gnueabi-strip -o $@ otd.elf

host: otd_host

otd_host: $(CORE) platform_host.c hw_sim.c $(HDR)
	gcc $(HOST_CFLAGS) -I.. -o $@ $(CORE) platform_host.c hw_sim.c -lm

# host harness of the SHA-256 of the pairing (sha256.c alone, stdin in, digest out): tools/tests/test_otd_pair.py
sha256_host: sha256_host.c sha256.c sha256.h
	gcc $(HOST_CFLAGS) -I. -o $@ sha256_host.c sha256.c

# host harness of the bus view decoders (busdec.c + detect.c, raw records in, events as JSON out): tools/tests/test_otd_busview.py
busview_host: busview_host.c busdec.c busview.h detect.c detect.h
	gcc $(HOST_CFLAGS) -I. -o $@ busview_host.c busdec.c detect.c

# host harness of the stream over records (busstream.c + busdec.c): tools/tests/test_otd_busview.py
busstream_host: busstream_host.c busstream.c busnode.c busgold.c busdec.c busview.h detect.c detect.h
	gcc $(HOST_CFLAGS) -I. -o $@ busstream_host.c busstream.c busnode.c busgold.c busdec.c detect.c

# host harness of the layout helpers of busnode.c (UART text layout, matrix and grid mapping): tools/tests/test_otd_busview.py
busnode_host: busnode_host.c busnode.c busstream.c busview.h detect.h
	gcc $(HOST_CFLAGS) -I. -o $@ busnode_host.c busnode.c busstream.c

# host harness of the recognition (detect.c alone, raw int8 records in, JSON out): tools/tests/test_otd_detect.py
detect_host: detect_host.c detect.c detect.h
	gcc $(HOST_CFLAGS) -I. -o $@ detect_host.c detect.c

# the same sources with AddressSanitizer + UBSan: otd_host_asan (link fuzzer) and fuzz_detect_asan (recognition on random records)
host-asan: otd_host_asan fuzz_detect_asan fuzz_busview_asan

otd_host_asan: $(CORE) platform_host.c hw_sim.c $(HDR)
	gcc $(HOST_ASAN_CFLAGS) -I.. -o $@ $(CORE) platform_host.c hw_sim.c -lm

fuzz_detect_asan: fuzz_detect.c detect.c detect.h
	gcc $(HOST_ASAN_CFLAGS) -I. -o $@ fuzz_detect.c detect.c

fuzz_busview_asan: fuzz_busview.c busdec.c busstream.c busnode.c busgold.c busview.h detect.c detect.h
	gcc $(HOST_ASAN_CFLAGS) -I. -o $@ fuzz_busview.c busdec.c busstream.c busnode.c busgold.c detect.c

# the recognition for the ARM core (soft float, glibc static) to run under qemu-arm: the result must equal detect_host (tools/tests/test_otd_robust.py)
detect_host_arm: detect_host.c detect.c detect.h
	$(ARM_CC) -static -O2 -march=armv5te -marm -mfloat-abi=soft -Wall -Wextra -I. -o $@ detect_host.c detect.c

clean:
	$(RM) sha256_host fuzz_busview_asan busview_host busstream_host busnode_host otd otd.elf otd_host detect_host otd_host_asan fuzz_detect_asan detect_host_arm

.PHONY: all arm host host-asan clean sha256_host fuzz_busview_asan busview_host busstream_host busnode_host detect_host detect_host_arm
