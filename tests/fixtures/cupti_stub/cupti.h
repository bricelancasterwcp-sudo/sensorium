/* Minimal CUPTI stand-in so the injector can be compiled on CI without
 * a CUDA toolkit. Field names match the real activity records the
 * injector reads. This is not a CUPTI implementation. */
#ifndef SENSORIUM_CUPTI_STUB_H
#define SENSORIUM_CUPTI_STUB_H

#include <stddef.h>
#include <stdint.h>

#define CUPTI_API_VERSION 26
#ifndef CUPTIAPI
#define CUPTIAPI
#endif

typedef int CUptiResult;
typedef void *CUcontext;

#define CUPTI_SUCCESS 0
#define CUPTI_ERROR_MAX_LIMIT_REACHED 1
#define CUPTI_ACTIVITY_FLAG_FLUSH_FORCED 1u

typedef enum {
    CUPTI_ACTIVITY_KIND_KERNEL = 3,
    CUPTI_ACTIVITY_KIND_MEMCPY = 4,
    CUPTI_ACTIVITY_KIND_MEMSET = 5,
    CUPTI_ACTIVITY_KIND_DRIVER = 1,
    CUPTI_ACTIVITY_KIND_RUNTIME = 2,
    CUPTI_ACTIVITY_KIND_OVERHEAD = 6,
    CUPTI_ACTIVITY_KIND_CONCURRENT_KERNEL = 10,
    CUPTI_ACTIVITY_KIND_SYNCHRONIZATION = 13
} CUpti_ActivityKind;

typedef enum {
    CUPTI_ACTIVITY_ATTR_DEVICE_BUFFER_SIZE = 0
} CUpti_ActivityAttribute;

typedef struct {
    CUpti_ActivityKind kind;
} CUpti_Activity;

typedef struct {
    CUpti_ActivityKind kind;
    uint16_t registersPerThread;
    uint64_t start;
    uint64_t end;
    uint32_t deviceId;
    uint32_t streamId;
    int32_t gridX, gridY, gridZ;
    int32_t blockX, blockY, blockZ;
    int32_t staticSharedMemory;
    int32_t dynamicSharedMemory;
    uint32_t correlationId;
    const char *name;
    uint64_t graphNodeId;
    uint32_t graphId;
} CUpti_ActivityKernel11;
typedef CUpti_ActivityKernel11 CUpti_ActivityKernel;

typedef struct {
    CUpti_ActivityKind kind;
    uint8_t copyKind;
    uint64_t bytes;
    uint64_t start;
    uint64_t end;
    uint32_t deviceId;
    uint32_t streamId;
    uint32_t correlationId;
    uint32_t graphId;
} CUpti_ActivityMemcpy6;
typedef CUpti_ActivityMemcpy6 CUpti_ActivityMemcpy;

typedef struct {
    CUpti_ActivityKind kind;
    uint64_t bytes;
    uint64_t start;
    uint64_t end;
    uint32_t deviceId;
    uint32_t streamId;
    uint32_t correlationId;
    uint32_t graphId;
} CUpti_ActivityMemset4;
typedef CUpti_ActivityMemset4 CUpti_ActivityMemset;

typedef struct {
    CUpti_ActivityKind kind;
    uint32_t type;
    uint64_t start;
    uint64_t end;
    uint32_t correlationId;
    uint32_t streamId;
} CUpti_ActivitySynchronization;
typedef CUpti_ActivitySynchronization CUpti_ActivitySynchronization2;

typedef struct {
    CUpti_ActivityKind kind;
    uint32_t cbid;
    uint64_t start;
    uint64_t end;
    uint32_t threadId;
    uint32_t correlationId;
} CUpti_ActivityAPI;

typedef struct {
    CUpti_ActivityKind kind;
    uint32_t overheadKind;
    uint64_t start;
    uint64_t end;
} CUpti_ActivityOverhead3;
typedef CUpti_ActivityOverhead3 CUpti_ActivityOverhead;

typedef void (*CUpti_BuffersCallbackRequestFunc)(uint8_t **buffer, size_t *size,
                                                 size_t *maxNumRecords);
typedef void (*CUpti_BuffersCallbackCompleteFunc)(CUcontext ctx, uint32_t streamId,
                                                 uint8_t *buffer, size_t size,
                                                 size_t validSize);

CUptiResult cuptiActivityRegisterCallbacks(
    CUpti_BuffersCallbackRequestFunc, CUpti_BuffersCallbackCompleteFunc);
CUptiResult cuptiActivityEnable(CUpti_ActivityKind kind);
CUptiResult cuptiActivityFlushAll(uint32_t flag);
CUptiResult cuptiActivityGetNextRecord(uint8_t *buffer, size_t validSize,
                                       CUpti_Activity **record);
CUptiResult cuptiGetTimestamp(uint64_t *timestamp);
CUptiResult cuptiActivityGetNumDroppedRecords(CUcontext context, uint32_t streamId,
                                              size_t *dropped);
CUptiResult cuptiActivitySetAttribute(CUpti_ActivityAttribute attr,
                                      size_t *valueSize, void *value);
CUptiResult cuptiGetLastError(void);

#endif
