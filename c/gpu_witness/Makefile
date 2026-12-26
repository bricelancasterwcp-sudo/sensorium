# Build the CUPTI injection library. `make -C c/gpu_witness` needs cupti.h
# and libcupti. The Python builder in sensorium.gpu.pkg is what a run uses;
# this Makefile is the same compile, for a machine that already has CUDA
# on the usual paths.
CC ?= gcc
CUDA_HOME ?= /usr/local/cuda
CUPTI_INC ?= $(CUDA_HOME)/include
CUPTI_LIB ?= $(CUDA_HOME)/lib64
CFLAGS = -O2 -fPIC -Wall -Wextra -I$(CUPTI_INC)
LDFLAGS = -shared -L$(CUPTI_LIB) -lcupti -ldl -lpthread \
	-Wl,-rpath,$(CUPTI_LIB)

.PHONY: all clean

all: libsensorium_gpu_witness.so

libsensorium_gpu_witness.so: sensorium_gpu_witness.c
	$(CC) $(CFLAGS) -o $@ $< $(LDFLAGS)

clean:
	rm -f libsensorium_gpu_witness.so
