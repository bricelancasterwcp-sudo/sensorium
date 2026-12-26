/* CUPTI injection library for the Sensorium GPU witness.
 *
 * CUDA loads this shared object when CUDA_INJECTION64_PATH names it, then
 * calls InitializeInjection. The library writes one gpu.<pid>.bin per
 * process (FORMAT.md). Inactive unless SENSORIUM_GPU_WITNESS_DIR is set.
 *
 * Activity records stay in CUPTI buffers until a flush. atexit writes a
 * final footer; SIGUSR1 writes a snapshot footer and the process keeps
 * recording. A missing footer is distinguishable from zero kernels.
 */
#define _GNU_SOURCE

#include <cupti.h>

#ifndef CUPTIAPI
#define CUPTIAPI
#endif

#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define MAGIC "SGWU"
#define FORMAT_VERSION 1u
#define DEFAULT_BUFFER_BYTES (8u * 1024u * 1024u)
#define MIN_BUFFER_BYTES (64u * 1024u)
#define MAX_BUFFER_BYTES (64u * 1024u * 1024u)
#define DEFAULT_MAX_FILE_BYTES (1ull * 1024ull * 1024ull * 1024ull)
#define ANCHOR_PERIOD_NS 10000000000ull
#define NAME_CAP 4096
#define EXE_CAP 256

#define REC_NAME 2
#define REC_KERNEL 3
#define REC_MEMCPY 4
#define REC_MEMSET 5
#define REC_SYNC 6
#define REC_API 7
#define REC_OVERHEAD 8
#define REC_ANCHOR 9
#define REC_FOOTER 10

#define FOOTER_SNAPSHOT 0
#define FOOTER_FINAL 1

#define DOMAIN_RUNTIME 1
#define DOMAIN_DRIVER 2

/* Kernel / memcpy / memset / sync aliases: the installed cupti.h points
 * these at the current numbered structs (Kernel11 / Memcpy6 on CUDA 13.1,
 * newer numbers on a later toolkit). Numbered versions are recorded in
 * the file header so the reader can refuse a layout it does not know. */
typedef CUpti_ActivityKernel SensoriumKernel;
typedef CUpti_ActivityMemcpy SensoriumMemcpy;
typedef CUpti_ActivityMemset SensoriumMemset;
typedef CUpti_ActivitySynchronization SensoriumSync;

#ifndef SENSORIUM_KERNEL_LAYOUT
#define SENSORIUM_KERNEL_LAYOUT 0
#endif
#ifndef SENSORIUM_MEMCPY_LAYOUT
#define SENSORIUM_MEMCPY_LAYOUT 0
#endif
#ifndef SENSORIUM_MEMSET_LAYOUT
#define SENSORIUM_MEMSET_LAYOUT 0
#endif
#ifndef SENSORIUM_SYNC_LAYOUT
#define SENSORIUM_SYNC_LAYOUT 0
#endif
#ifndef SENSORIUM_LAYOUT_ID
#define SENSORIUM_LAYOUT_ID 1
#endif

struct name_ent {
    char *text;
    uint32_t index;
};

static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static atomic_int g_started = 0;
static int g_fd = -1;
static int g_maps_written = 0;
static char g_dir[4096];
static char g_exe[EXE_CAP];
static uint32_t g_pid;
static uint32_t g_ppid;
static uint32_t g_buffer_bytes = DEFAULT_BUFFER_BYTES;
static uint64_t g_max_file_bytes = DEFAULT_MAX_FILE_BYTES;
static uint64_t g_bytes_written = 0;
static uint64_t g_records = 0;
static uint64_t g_flushes = 0;
static uint64_t g_last_anchor_mono = 0;
static int g_capped = 0;
static int g_finalized = 0;
static int g_want_api = 0;
static struct name_ent g_names[NAME_CAP];
static uint32_t g_name_count = 0;
static uint32_t g_next_name = 1;

static int g_flush_pipe[2] = {-1, -1};
static pthread_t g_flush_thread;
static int g_flush_thread_started = 0;
static struct sigaction g_prev_sigusr1;
static int g_have_prev_sigusr1 = 0;

static uint64_t clock_ns(clockid_t clk)
{
    struct timespec ts;
    if (clock_gettime(clk, &ts) != 0) {
        return 0;
    }
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static int write_all(int fd, const void *buf, size_t n)
{
    const uint8_t *p = buf;
    while (n > 0) {
        ssize_t w = write(fd, p, n);
        if (w < 0) {
            if (errno == EINTR) {
                continue;
            }
            return -1;
        }
        if (w == 0) {
            return -1;
        }
        p += (size_t)w;
        n -= (size_t)w;
    }
    return 0;
}

static void put_u8(uint8_t **p, uint8_t v) { *(*p)++ = v; }

static void put_u16(uint8_t **p, uint16_t v)
{
    (*p)[0] = (uint8_t)(v);
    (*p)[1] = (uint8_t)(v >> 8);
    *p += 2;
}

static void put_u32(uint8_t **p, uint32_t v)
{
    (*p)[0] = (uint8_t)(v);
    (*p)[1] = (uint8_t)(v >> 8);
    (*p)[2] = (uint8_t)(v >> 16);
    (*p)[3] = (uint8_t)(v >> 24);
    *p += 4;
}

static void put_i32(uint8_t **p, int32_t v) { put_u32(p, (uint32_t)v); }

static void put_u64(uint8_t **p, uint64_t v)
{
    put_u32(p, (uint32_t)v);
    put_u32(p, (uint32_t)(v >> 32));
}

static int emit_locked(const uint8_t *rec, uint16_t size, int force)
{
    if (g_fd < 0) {
        return -1;
    }
    if (!force && g_capped) {
        return 0;
    }
    if (!force && g_bytes_written + size > g_max_file_bytes) {
        g_capped = 1;
        return 0;
    }
    if (write_all(g_fd, rec, size) != 0) {
        return -1;
    }
    g_bytes_written += size;
    return 0;
}

static uint32_t intern_name_locked(const char *name)
{
    uint32_t i;
    size_t len;
    uint8_t buf[4 + 4 + 2 + 65535];
    uint8_t *p;
    uint16_t rec_size;

    if (name == NULL) {
        name = "";
    }
    for (i = 0; i < g_name_count; i++) {
        if (strcmp(g_names[i].text, name) == 0) {
            return g_names[i].index;
        }
    }
    if (g_name_count >= NAME_CAP) {
        return 0;
    }
    len = strlen(name);
    if (len > 65535) {
        len = 65535;
    }
    rec_size = (uint16_t)(4 + 4 + 2 + len);
    p = buf;
    put_u8(&p, REC_NAME);
    put_u8(&p, 0);
    put_u16(&p, rec_size);
    put_u32(&p, g_next_name);
    put_u16(&p, (uint16_t)len);
    memcpy(p, name, len);
    if (emit_locked(buf, rec_size, 0) != 0) {
        return 0;
    }
    g_names[g_name_count].text = strndup(name, len);
    if (g_names[g_name_count].text == NULL) {
        return 0;
    }
    g_names[g_name_count].index = g_next_name;
    g_name_count++;
    return g_next_name++;
}

static void write_anchor_locked(void)
{
    uint8_t buf[4 + 32];
    uint8_t *p = buf;
    uint64_t mono_before, cupti_ns = 0, realtime, mono_after;

    mono_before = clock_ns(CLOCK_MONOTONIC);
    if (cuptiGetTimestamp(&cupti_ns) != CUPTI_SUCCESS) {
        cupti_ns = 0;
    }
    realtime = clock_ns(CLOCK_REALTIME);
    mono_after = clock_ns(CLOCK_MONOTONIC);

    put_u8(&p, REC_ANCHOR);
    put_u8(&p, 0);
    put_u16(&p, (uint16_t)sizeof buf);
    put_u64(&p, mono_before);
    put_u64(&p, cupti_ns);
    put_u64(&p, realtime);
    put_u64(&p, mono_after);
    emit_locked(buf, (uint16_t)sizeof buf, 1);
    g_last_anchor_mono = mono_after;
}

static void maybe_anchor_locked(void)
{
    uint64_t now = clock_ns(CLOCK_MONOTONIC);
    if (g_last_anchor_mono == 0 || now - g_last_anchor_mono >= ANCHOR_PERIOD_NS) {
        write_anchor_locked();
    }
}

static void write_maps(void)
{
    char path[4200];
    FILE *fp;
    uint64_t start;

    if (g_maps_written) {
        return;
    }
    snprintf(path, sizeof path, "%s/gpu.%u.maps", g_dir, g_pid);
    fp = fopen(path, "w");
    if (fp == NULL) {
        return;
    }
    start = clock_ns(CLOCK_MONOTONIC);
    fprintf(fp, "pid=%u\nppid=%u\nstart_mono_ns=%llu\nexe=%s\n",
            g_pid, g_ppid, (unsigned long long)start, g_exe);
    fclose(fp);
    g_maps_written = 1;
}

static void capture_exe(void)
{
    char link[64];
    char buf[4096];
    ssize_t n;
    const char *base;

    g_exe[0] = '\0';
    snprintf(link, sizeof link, "/proc/%u/exe", g_pid);
    n = readlink(link, buf, sizeof buf - 1);
    if (n < 0) {
        return;
    }
    buf[n] = '\0';
    base = strrchr(buf, '/');
    base = base ? base + 1 : buf;
    strncpy(g_exe, base, EXE_CAP - 1);
    g_exe[EXE_CAP - 1] = '\0';
}

static int open_pid_file(void)
{
    char path[4200];
    uint8_t hdr[38 + EXE_CAP];
    uint8_t *p = hdr;
    uint16_t exe_len = (uint16_t)strlen(g_exe);
    size_t hdr_size;

    snprintf(path, sizeof path, "%s/gpu.%u.bin", g_dir, g_pid);
    g_fd = open(path, O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0600);
    if (g_fd < 0) {
        return -1;
    }
    memcpy(p, MAGIC, 4);
    p += 4;
    put_u32(&p, FORMAT_VERSION);
    put_u32(&p, g_pid);
    put_u32(&p, g_ppid);
    put_u32(&p, SENSORIUM_LAYOUT_ID);
    put_u32(&p, (uint32_t)CUPTI_API_VERSION);
    put_u32(&p, g_buffer_bytes);
    put_u16(&p, (uint16_t)SENSORIUM_KERNEL_LAYOUT);
    put_u16(&p, (uint16_t)SENSORIUM_MEMCPY_LAYOUT);
    put_u16(&p, (uint16_t)SENSORIUM_MEMSET_LAYOUT);
    put_u16(&p, (uint16_t)SENSORIUM_SYNC_LAYOUT);
    put_u16(&p, exe_len);
    memcpy(p, g_exe, exe_len);
    hdr_size = (size_t)(38 + exe_len);
    if (write_all(g_fd, hdr, hdr_size) != 0) {
        close(g_fd);
        g_fd = -1;
        return -1;
    }
    g_bytes_written = hdr_size;
    return 0;
}

static uint64_t dropped_count(void)
{
    size_t dropped = 0;
    if (cuptiActivityGetNumDroppedRecords(NULL, 0, &dropped) != CUPTI_SUCCESS) {
        dropped = 0;
        cuptiGetLastError();
    }
    return (uint64_t)dropped;
}

static void write_footer_locked(uint8_t kind)
{
    uint8_t buf[4 + 8 + 24];
    uint8_t *p = buf;

    put_u8(&p, REC_FOOTER);
    put_u8(&p, 0);
    put_u16(&p, (uint16_t)sizeof buf);
    put_u8(&p, kind);
    put_u8(&p, 0);
    put_u8(&p, 0);
    put_u8(&p, 0);
    put_u8(&p, 0);
    put_u8(&p, 0);
    put_u8(&p, 0);
    put_u8(&p, 0);
    put_u64(&p, g_records);
    put_u64(&p, dropped_count());
    put_u64(&p, g_flushes);
    emit_locked(buf, (uint16_t)sizeof buf, 1);
    if (g_fd >= 0) {
        fsync(g_fd);
    }
}

static void flush_and_footer(uint8_t kind)
{
    pthread_mutex_lock(&g_mu);
    if (g_fd < 0 || g_finalized) {
        pthread_mutex_unlock(&g_mu);
        return;
    }
    pthread_mutex_unlock(&g_mu);

    cuptiActivityFlushAll(CUPTI_ACTIVITY_FLAG_FLUSH_FORCED);

    pthread_mutex_lock(&g_mu);
    if (g_fd < 0 || g_finalized) {
        pthread_mutex_unlock(&g_mu);
        return;
    }
    g_flushes++;
    write_anchor_locked();
    write_footer_locked(kind);
    if (kind == FOOTER_FINAL) {
        g_finalized = 1;
    }
    pthread_mutex_unlock(&g_mu);
}

static void on_atexit(void)
{
    flush_and_footer(FOOTER_FINAL);
}

static void *flush_thread_main(void *arg)
{
    uint8_t byte;
    (void)arg;
    for (;;) {
        ssize_t n = read(g_flush_pipe[0], &byte, 1);
        if (n < 0 && errno == EINTR) {
            continue;
        }
        if (n <= 0) {
            break;
        }
        flush_and_footer(FOOTER_SNAPSHOT);
    }
    return NULL;
}

static void on_sigusr1(int sig)
{
    uint8_t byte = 1;
    int saved = errno;
    if (g_flush_pipe[1] >= 0) {
        if (write(g_flush_pipe[1], &byte, 1) < 0) {
            /* The flush thread is gone; nothing else is async-signal-safe. */
        }
    }
    errno = saved;
    if (g_have_prev_sigusr1) {
        if (g_prev_sigusr1.sa_flags & SA_SIGINFO) {
            /* Chaining a SA_SIGINFO handler without the original siginfo
             * is not honest; call the simple handler if one was set. */
            if (g_prev_sigusr1.sa_handler != SIG_DFL
                && g_prev_sigusr1.sa_handler != SIG_IGN
                && g_prev_sigusr1.sa_handler != on_sigusr1) {
                g_prev_sigusr1.sa_handler(sig);
            }
        } else if (g_prev_sigusr1.sa_handler != SIG_DFL
                   && g_prev_sigusr1.sa_handler != SIG_IGN
                   && g_prev_sigusr1.sa_handler != on_sigusr1) {
            g_prev_sigusr1.sa_handler(sig);
        }
    }
}

static void emit_kernel(const SensoriumKernel *k)
{
    uint8_t buf[4 + 80];
    uint8_t *p = buf;
    uint32_t name_index;

    pthread_mutex_lock(&g_mu);
    maybe_anchor_locked();
    name_index = intern_name_locked(k->name);
    put_u8(&p, REC_KERNEL);
    put_u8(&p, 0);
    put_u16(&p, (uint16_t)sizeof buf);
    put_u32(&p, k->deviceId);
    put_u32(&p, k->streamId);
    put_u32(&p, k->correlationId);
    put_u32(&p, k->graphId);
    put_u64(&p, k->graphNodeId);
    put_u64(&p, k->start);
    put_u64(&p, k->end);
    put_u32(&p, name_index);
    put_i32(&p, k->gridX);
    put_i32(&p, k->gridY);
    put_i32(&p, k->gridZ);
    put_i32(&p, k->blockX);
    put_i32(&p, k->blockY);
    put_i32(&p, k->blockZ);
    put_u16(&p, k->registersPerThread);
    put_u16(&p, 0);
    put_u32(&p, (uint32_t)k->staticSharedMemory);
    put_u32(&p, (uint32_t)k->dynamicSharedMemory);
    if (emit_locked(buf, (uint16_t)sizeof buf, 0) == 0) {
        g_records++;
    }
    pthread_mutex_unlock(&g_mu);
}

static void emit_memcpy(const SensoriumMemcpy *m)
{
    uint8_t buf[4 + 41];
    uint8_t *p = buf;

    pthread_mutex_lock(&g_mu);
    maybe_anchor_locked();
    put_u8(&p, REC_MEMCPY);
    put_u8(&p, 0);
    put_u16(&p, (uint16_t)sizeof buf);
    put_u32(&p, m->deviceId);
    put_u32(&p, m->streamId);
    put_u32(&p, m->correlationId);
    put_u32(&p, m->graphId);
    put_u64(&p, m->start);
    put_u64(&p, m->end);
    put_u64(&p, m->bytes);
    put_u8(&p, m->copyKind);
    if (emit_locked(buf, (uint16_t)sizeof buf, 0) == 0) {
        g_records++;
    }
    pthread_mutex_unlock(&g_mu);
}

static void emit_memset(const SensoriumMemset *m)
{
    uint8_t buf[4 + 40];
    uint8_t *p = buf;

    pthread_mutex_lock(&g_mu);
    maybe_anchor_locked();
    put_u8(&p, REC_MEMSET);
    put_u8(&p, 0);
    put_u16(&p, (uint16_t)sizeof buf);
    put_u32(&p, m->deviceId);
    put_u32(&p, m->streamId);
    put_u32(&p, m->correlationId);
    put_u32(&p, m->graphId);
    put_u64(&p, m->start);
    put_u64(&p, m->end);
    put_u64(&p, m->bytes);
    if (emit_locked(buf, (uint16_t)sizeof buf, 0) == 0) {
        g_records++;
    }
    pthread_mutex_unlock(&g_mu);
}

static void emit_sync(const SensoriumSync *s)
{
    uint8_t buf[4 + 28];
    uint8_t *p = buf;

    pthread_mutex_lock(&g_mu);
    maybe_anchor_locked();
    put_u8(&p, REC_SYNC);
    put_u8(&p, 0);
    put_u16(&p, (uint16_t)sizeof buf);
    put_u32(&p, (uint32_t)s->type);
    put_u32(&p, s->streamId);
    put_u32(&p, s->correlationId);
    put_u64(&p, s->start);
    put_u64(&p, s->end);
    if (emit_locked(buf, (uint16_t)sizeof buf, 0) == 0) {
        g_records++;
    }
    pthread_mutex_unlock(&g_mu);
}

static void emit_api(const CUpti_ActivityAPI *a, uint8_t domain)
{
    uint8_t buf[4 + 32];
    uint8_t *p = buf;

    pthread_mutex_lock(&g_mu);
    maybe_anchor_locked();
    put_u8(&p, REC_API);
    put_u8(&p, 0);
    put_u16(&p, (uint16_t)sizeof buf);
    put_u8(&p, domain);
    put_u8(&p, 0);
    put_u16(&p, 0);
    put_u32(&p, (uint32_t)a->cbid);
    put_u32(&p, a->correlationId);
    put_u32(&p, a->threadId);
    put_u64(&p, a->start);
    put_u64(&p, a->end);
    if (emit_locked(buf, (uint16_t)sizeof buf, 0) == 0) {
        g_records++;
    }
    pthread_mutex_unlock(&g_mu);
}

static void emit_overhead(const CUpti_ActivityOverhead *o)
{
    uint8_t buf[4 + 20];
    uint8_t *p = buf;

    pthread_mutex_lock(&g_mu);
    maybe_anchor_locked();
    put_u8(&p, REC_OVERHEAD);
    put_u8(&p, 0);
    put_u16(&p, (uint16_t)sizeof buf);
    put_u32(&p, (uint32_t)o->overheadKind);
    put_u64(&p, o->start);
    put_u64(&p, o->end);
    if (emit_locked(buf, (uint16_t)sizeof buf, 0) == 0) {
        g_records++;
    }
    pthread_mutex_unlock(&g_mu);
}

static void CUPTIAPI buffer_requested(uint8_t **buffer, size_t *size,
                                      size_t *maxNumRecords)
{
    uint8_t *raw = NULL;
    if (posix_memalign((void **)&raw, 8, g_buffer_bytes) != 0) {
        *buffer = NULL;
        *size = 0;
        *maxNumRecords = 0;
        return;
    }
    *buffer = raw;
    *size = g_buffer_bytes;
    *maxNumRecords = 0;
}

static void CUPTIAPI buffer_completed(CUcontext ctx, uint32_t streamId,
                                      uint8_t *buffer, size_t size,
                                      size_t validSize)
{
    CUpti_Activity *record = NULL;
    (void)ctx;
    (void)streamId;
    (void)size;

    if (validSize > 0) {
        for (;;) {
            CUptiResult st = cuptiActivityGetNextRecord(buffer, validSize, &record);
            if (st == CUPTI_ERROR_MAX_LIMIT_REACHED) {
                break;
            }
            if (st != CUPTI_SUCCESS) {
                break;
            }
            switch (record->kind) {
            case CUPTI_ACTIVITY_KIND_KERNEL:
            case CUPTI_ACTIVITY_KIND_CONCURRENT_KERNEL:
                emit_kernel((const SensoriumKernel *)record);
                break;
            case CUPTI_ACTIVITY_KIND_MEMCPY:
                emit_memcpy((const SensoriumMemcpy *)record);
                break;
            case CUPTI_ACTIVITY_KIND_MEMSET:
                emit_memset((const SensoriumMemset *)record);
                break;
            case CUPTI_ACTIVITY_KIND_SYNCHRONIZATION:
                emit_sync((const SensoriumSync *)record);
                break;
            case CUPTI_ACTIVITY_KIND_RUNTIME:
                emit_api((const CUpti_ActivityAPI *)record, DOMAIN_RUNTIME);
                break;
            case CUPTI_ACTIVITY_KIND_DRIVER:
                emit_api((const CUpti_ActivityAPI *)record, DOMAIN_DRIVER);
                break;
            case CUPTI_ACTIVITY_KIND_OVERHEAD:
                emit_overhead((const CUpti_ActivityOverhead *)record);
                break;
            default:
                break;
            }
        }
    }
    free(buffer);
}

static void enable_kind(CUpti_ActivityKind kind)
{
    CUptiResult st = cuptiActivityEnable(kind);
    if (st != CUPTI_SUCCESS) {
        cuptiGetLastError();
    }
}

static uint32_t parse_u32_env(const char *name, uint32_t fallback,
                              uint32_t lo, uint32_t hi)
{
    const char *v = getenv(name);
    char *end = NULL;
    unsigned long n;
    if (v == NULL || v[0] == '\0') {
        return fallback;
    }
    n = strtoul(v, &end, 10);
    if (end == v || n < lo) {
        return fallback;
    }
    if (n > hi) {
        return hi;
    }
    return (uint32_t)n;
}

static uint64_t parse_u64_env(const char *name, uint64_t fallback)
{
    const char *v = getenv(name);
    char *end = NULL;
    unsigned long long n;
    if (v == NULL || v[0] == '\0') {
        return fallback;
    }
    n = strtoull(v, &end, 10);
    if (end == v || n == 0) {
        return fallback;
    }
    return (uint64_t)n;
}

static int env_flag(const char *name)
{
    const char *v = getenv(name);
    if (v == NULL || v[0] == '\0' || strcmp(v, "0") == 0) {
        return 0;
    }
    return 1;
}

static void reset_after_fork_child(void)
{
    uint32_t i;
    /* The child must not append to the parent's file. CUPTI itself is
     * not fork-safe; we still open a fresh per-PID file so a later
     * exec or a child that re-inits CUDA does not collide. */
    if (g_fd >= 0) {
        close(g_fd);
        g_fd = -1;
    }
    for (i = 0; i < g_name_count; i++) {
        free(g_names[i].text);
        g_names[i].text = NULL;
    }
    g_name_count = 0;
    g_next_name = 1;
    g_bytes_written = 0;
    g_records = 0;
    g_flushes = 0;
    g_capped = 0;
    g_finalized = 0;
    g_maps_written = 0;
    g_pid = (uint32_t)getpid();
    g_ppid = (uint32_t)getppid();
    capture_exe();
    pthread_mutex_unlock(&g_mu);
    if (g_dir[0] != '\0') {
        pthread_mutex_lock(&g_mu);
        if (open_pid_file() == 0) {
            write_anchor_locked();
        }
        pthread_mutex_unlock(&g_mu);
        write_maps();
    }
}

static void atfork_prepare(void) { pthread_mutex_lock(&g_mu); }
static void atfork_parent(void) { pthread_mutex_unlock(&g_mu); }
static void atfork_child(void) { reset_after_fork_child(); }

static int start_flush_thread(void)
{
    if (pipe(g_flush_pipe) != 0) {
        return -1;
    }
    fcntl(g_flush_pipe[0], F_SETFD, FD_CLOEXEC);
    fcntl(g_flush_pipe[1], F_SETFD, FD_CLOEXEC);
    if (pthread_create(&g_flush_thread, NULL, flush_thread_main, NULL) != 0) {
        close(g_flush_pipe[0]);
        close(g_flush_pipe[1]);
        g_flush_pipe[0] = g_flush_pipe[1] = -1;
        return -1;
    }
    pthread_detach(g_flush_thread);
    g_flush_thread_started = 1;
    return 0;
}

static void install_sigusr1(void)
{
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_sigusr1;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = SA_RESTART;
    if (sigaction(SIGUSR1, &sa, &g_prev_sigusr1) == 0) {
        g_have_prev_sigusr1 = 1;
    }
}

static int setup_locked_paths(void)
{
    const char *dir = getenv("SENSORIUM_GPU_WITNESS_DIR");
    size_t n;
    if (dir == NULL || dir[0] == '\0') {
        return -1;
    }
    n = strlen(dir);
    if (n >= sizeof g_dir) {
        return -1;
    }
    memcpy(g_dir, dir, n + 1);
    g_pid = (uint32_t)getpid();
    g_ppid = (uint32_t)getppid();
    capture_exe();
    g_buffer_bytes = parse_u32_env("SENSORIUM_GPU_WITNESS_BUFFER_BYTES",
                                   DEFAULT_BUFFER_BYTES,
                                   MIN_BUFFER_BYTES, MAX_BUFFER_BYTES);
    g_max_file_bytes = parse_u64_env("SENSORIUM_GPU_WITNESS_MAX_FILE_BYTES",
                                     DEFAULT_MAX_FILE_BYTES);
    g_want_api = env_flag("SENSORIUM_GPU_WITNESS_API");
    return 0;
}

static int start_injection(void)
{
    size_t attr_size;
    size_t attr_bytes;
    int expected = 0;

    if (!atomic_compare_exchange_strong(&g_started, &expected, 1)) {
        return 1;
    }
    if (setup_locked_paths() != 0) {
        return 1;
    }

    pthread_mutex_lock(&g_mu);
    if (open_pid_file() != 0) {
        pthread_mutex_unlock(&g_mu);
        return 1;
    }
    write_anchor_locked();
    pthread_mutex_unlock(&g_mu);
    write_maps();

    attr_bytes = (size_t)g_buffer_bytes;
    attr_size = sizeof(attr_bytes);
    cuptiActivitySetAttribute(CUPTI_ACTIVITY_ATTR_DEVICE_BUFFER_SIZE,
                              &attr_size, &attr_bytes);

    if (cuptiActivityRegisterCallbacks(buffer_requested, buffer_completed)
        != CUPTI_SUCCESS) {
        cuptiGetLastError();
    }

    enable_kind(CUPTI_ACTIVITY_KIND_CONCURRENT_KERNEL);
    enable_kind(CUPTI_ACTIVITY_KIND_MEMCPY);
    enable_kind(CUPTI_ACTIVITY_KIND_MEMSET);
    enable_kind(CUPTI_ACTIVITY_KIND_SYNCHRONIZATION);
    if (g_want_api) {
        enable_kind(CUPTI_ACTIVITY_KIND_RUNTIME);
        enable_kind(CUPTI_ACTIVITY_KIND_DRIVER);
        enable_kind(CUPTI_ACTIVITY_KIND_OVERHEAD);
    }

    pthread_mutex_lock(&g_mu);
    write_anchor_locked();
    pthread_mutex_unlock(&g_mu);

    start_flush_thread();
    install_sigusr1();
    pthread_atfork(atfork_prepare, atfork_parent, atfork_child);
    atexit(on_atexit);
    return 1;
}

__attribute__((visibility("default")))
int InitializeInjection(void)
{
    return start_injection();
}

__attribute__((constructor))
static void sensorium_gpu_witness_ctor(void)
{
    /* CUDA calls InitializeInjection. The constructor covers a loader
     * that maps the library without that call, and is a no-op when
     * SENSORIUM_GPU_WITNESS_DIR is unset. */
    if (getenv("SENSORIUM_GPU_WITNESS_DIR") != NULL) {
        start_injection();
    }
}
