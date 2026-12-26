/* Link-time stand-in for libcupti. The compile test only needs symbols. */
#include "cupti.h"

CUptiResult cuptiActivityRegisterCallbacks(
    CUpti_BuffersCallbackRequestFunc req, CUpti_BuffersCallbackCompleteFunc cmp)
{
    (void)req;
    (void)cmp;
    return CUPTI_SUCCESS;
}

CUptiResult cuptiActivityEnable(CUpti_ActivityKind kind)
{
    (void)kind;
    return CUPTI_SUCCESS;
}

CUptiResult cuptiActivityFlushAll(uint32_t flag)
{
    (void)flag;
    return CUPTI_SUCCESS;
}

CUptiResult cuptiActivityGetNextRecord(uint8_t *buffer, size_t validSize,
                                       CUpti_Activity **record)
{
    (void)buffer;
    (void)validSize;
    (void)record;
    return CUPTI_ERROR_MAX_LIMIT_REACHED;
}

CUptiResult cuptiGetTimestamp(uint64_t *timestamp)
{
    if (timestamp) {
        *timestamp = 0;
    }
    return CUPTI_SUCCESS;
}

CUptiResult cuptiActivityGetNumDroppedRecords(CUcontext context, uint32_t streamId,
                                              size_t *dropped)
{
    (void)context;
    (void)streamId;
    if (dropped) {
        *dropped = 0;
    }
    return CUPTI_SUCCESS;
}

CUptiResult cuptiActivitySetAttribute(CUpti_ActivityAttribute attr,
                                      size_t *valueSize, void *value)
{
    (void)attr;
    (void)valueSize;
    (void)value;
    return CUPTI_SUCCESS;
}

CUptiResult cuptiGetLastError(void)
{
    return CUPTI_SUCCESS;
}
