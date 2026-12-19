/*
 * gpuverify: self-checking load for the Intel iGPU, to find undervolt artifacts.
 *
 * vkmark and glmark2 only notice a GPU hang. An undervolted GPU usually computes
 * wrong values (artifacts) before it hangs. This program repeats the same work
 * and compares every result bit for bit:
 *
 *   compute  GLES 3.1 compute shader: integer hash chains through shared memory,
 *            plus a float/transcendental chain (sin, fract). The integer results
 *            are checked against the same calculation done on the CPU.
 *   render   1024x1024 RGBA8 off-screen: an opaque pass, then 48 rotated quads,
 *            alpha-blended, each pixel taking 16 dependent trilinear texture
 *            samples. Exercises the rasterizer, sampler, ROP and blending units.
 *
 * The first iteration is the "golden" result: its integer part must match the
 * CPU, and with --ref FILE its hashes must match FILE (made by an earlier run at
 * a safe offset; written if FILE does not exist). Every later iteration must be
 * identical to the golden one. Runs headless on the EGL device platform, so it
 * works while X runs on the NVIDIA GPU (PRIME "nvidia" mode).
 *
 * Output: "MISMATCH ..." lines on a wrong result, "GPU RESET ..." on a context
 * loss, progress every 10 s, and a summary line at the end.
 * Exit: 0 all good, 1 mismatch, 2 setup error, 3 GPU reset / context lost.
 *
 * Build: gcc -O2 -Wall -o gpuverify gpuverify.c -lEGL -lGLESv2
 * Usage: gpuverify [--seconds N] [--ref FILE] [--iters N] [--layers N]
 *                  [--gap-ms MIN:MAX] [--match STR] [--keep-going] [--list]
 *
 * Light mode, for undervolt failures at low GPU clocks and on idle <-> busy
 * transitions: little work per round (e.g. --iters 256 --layers 6) and a random
 * pause between rounds (--gap-ms 20:500), so the GPU drops into its idle state
 * (RC6) and wakes up again every round. The reference id includes iters and
 * layers, so light mode needs its own --ref file.
 */
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES3/gl31.h>
#include <ctype.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define N_INV   (1u << 18)      /* compute invocations */
#define LOCAL   256u            /* work group size (shared array size) */
#define WORDS   3u              /* output words per invocation */
#define FB      1024            /* render target size */
#define TEXSZ   512
#define LAYERS  48              /* default; --layers */

#ifndef GL_CONTEXT_LOST
#define GL_CONTEXT_LOST 0x0507
#endif

static volatile sig_atomic_t stop_flag;
static void on_signal(int s) { (void)s; stop_flag = 1; }

static double now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec * 1e-9;
}

static int icontains(const char *hay, const char *needle)
{
    size_t n = strlen(needle);
    for (; hay && *hay; hay++) {
        size_t i = 0;
        while (i < n && hay[i] && tolower((unsigned char)hay[i]) == tolower((unsigned char)needle[i]))
            i++;
        if (i == n)
            return 1;
    }
    return 0;
}

static uint64_t fnv1a(const void *p, size_t n)
{
    const unsigned char *b = p;
    uint64_t h = 0xcbf29ce484222325ull;
    while (n--) {
        h ^= *b++;
        h *= 0x100000001b3ull;
    }
    return h;
}

/* ------------------------------------------------------------------ shaders */

static const char *CS =
    "#version 310 es\n"
    "layout(local_size_x = 256) in;\n"
    "layout(std430, binding = 0) writeonly buffer Out { uint o[]; };\n"
    "uniform uint iters;\n"
    "shared uint sh[256];\n"
    "uint h(uint x) { x ^= x >> 16; x *= 0x7feb352du; x ^= x >> 15; x *= 0x846ca68bu;\n"
    "                 x ^= x >> 16; return x; }\n"
    "void main() {\n"
    "  uint gid = gl_GlobalInvocationID.x, lid = gl_LocalInvocationID.x;\n"
    "  uint x = h(gid + 0x9e3779b9u);\n"
    "  sh[lid] = x;\n"
    "  barrier();\n"
    "  uint y = x ^ 0xa5a5a5a5u;\n"
    "  float f = float(x & 0xffffu) * (1.0 / 65536.0);\n"
    "  vec4 v = vec4(f, f * 0.5, f * 0.25, 1.0 - f);\n"
    "  for (uint i = 0u; i < iters; i++) {\n"
    "    uint s = sh[(lid + i * 7u + 1u) & 255u];\n"
    "    x = x * 1664525u + (s ^ i);\n"
    "    x ^= x >> 13;\n"
    "    y = ((y << 5) | (y >> 27)) + x * 0x9e3779b9u;\n"
    "    y ^= s;\n"
    "    v = fract(v * vec4(1.37, 1.91, 2.53, 3.11) + vec4(float(x >> 24) * (1.0 / 256.0))\n"
    "              + sin(v.wxyz) * 0.5);\n"
    "  }\n"
    "  o[gid * 3u] = x;\n"
    "  o[gid * 3u + 1u] = y;\n"
    "  o[gid * 3u + 2u] = floatBitsToUint(dot(v, vec4(1.0, 2.0, 3.0, 4.0)));\n"
    "}\n";

static const char *VS =
    "#version 310 es\n"
    "precision highp float;\n"
    "precision highp int;\n"
    "uniform int mode;\n"
    "out vec2 uv;\n"
    "flat out int inst;\n"
    "void main() {\n"
    "  int v = gl_VertexID, i = gl_InstanceID;\n"
    "  vec2 c = vec2((v == 1 || v == 2 || v == 4) ? 1.0 : 0.0,\n"
    "                (v == 2 || v == 4 || v == 5) ? 1.0 : 0.0);\n"
    "  vec2 p = c * 2.0 - 1.0;\n"
    "  if (mode != 0) {\n"
    "    float a = float(i) * 0.37;\n"
    "    p = mat2(cos(a), sin(a), -sin(a), cos(a)) * p * (0.6 + 0.4 * fract(float(i) * 0.618));\n"
    "  }\n"
    "  gl_Position = vec4(p, 0.0, 1.0);\n"
    "  uv = c * (1.0 + float(i & 3)) + vec2(float(i) * 0.13);\n"
    "  inst = i;\n"
    "}\n";

static const char *FS =
    "#version 310 es\n"
    "precision highp float;\n"
    "precision highp int;\n"
    "uniform sampler2D tex;\n"
    "uniform int mode;\n"
    "in vec2 uv;\n"
    "flat in int inst;\n"
    "out vec4 col;\n"
    "void main() {\n"
    "  vec2 q = uv;\n"
    "  vec4 acc = vec4(0.0);\n"
    "  for (int k = 0; k < 16; k++) {\n"
    "    vec4 t = texture(tex, q);\n"
    "    acc += t;\n"
    "    q = q * 1.07 + t.yx * 0.11 + vec2(0.013 * float(k));\n"
    "  }\n"
    "  acc *= 1.0 / 16.0;\n"
    "  col = mode == 0 ? vec4(acc.rgb, 1.0) : vec4(acc.rgb, 0.12 + 0.1 * float(inst & 3));\n"
    "}\n";

static GLuint shader(GLenum type, const char *src)
{
    GLuint s = glCreateShader(type);
    GLint ok;
    glShaderSource(s, 1, &src, NULL);
    glCompileShader(s);
    glGetShaderiv(s, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[4096];
        glGetShaderInfoLog(s, sizeof log, NULL, log);
        fprintf(stderr, "shader compile failed:\n%s\n", log);
        exit(2);
    }
    return s;
}

static GLuint program(GLuint a, GLuint b)
{
    GLuint p = glCreateProgram();
    GLint ok;
    glAttachShader(p, a);
    if (b)
        glAttachShader(p, b);
    glLinkProgram(p);
    glGetProgramiv(p, GL_LINK_STATUS, &ok);
    if (!ok) {
        char log[4096];
        glGetProgramInfoLog(p, sizeof log, NULL, log);
        fprintf(stderr, "program link failed:\n%s\n", log);
        exit(2);
    }
    return p;
}

/* ------------------------------------------------------------------ CPU reference */

static uint32_t h32(uint32_t x)
{
    x ^= x >> 16; x *= 0x7feb352du; x ^= x >> 15; x *= 0x846ca68bu; x ^= x >> 16;
    return x;
}

/* integer words (x, y) of every invocation, as the compute shader makes them */
static void cpu_reference(uint32_t *ref, uint32_t iters)
{
    uint32_t sh[LOCAL];
    for (uint32_t g = 0; g < N_INV / LOCAL; g++) {
        for (uint32_t l = 0; l < LOCAL; l++)
            sh[l] = h32(g * LOCAL + l + 0x9e3779b9u);
        for (uint32_t l = 0; l < LOCAL; l++) {
            uint32_t x = sh[l], y = x ^ 0xa5a5a5a5u;
            for (uint32_t i = 0; i < iters; i++) {
                uint32_t s = sh[(l + i * 7u + 1u) & 255u];
                x = x * 1664525u + (s ^ i);
                x ^= x >> 13;
                y = ((y << 5) | (y >> 27)) + x * 0x9e3779b9u;
                y ^= s;
            }
            ref[(g * LOCAL + l) * 2] = x;
            ref[(g * LOCAL + l) * 2 + 1] = y;
        }
    }
}

/* ------------------------------------------------------------------ EGL */

static PFNEGLQUERYDEVICESEXTPROC pQueryDevices;
static PFNEGLQUERYDEVICESTRINGEXTPROC pQueryDeviceString;
static PFNEGLGETPLATFORMDISPLAYEXTPROC pGetPlatformDisplay;
static GLenum (*pResetStatus)(void);

/* PCI vendor of a DRM device node, or -1 */
static long drm_vendor(const char *node)
{
    char path[256];
    const char *base = node ? strrchr(node, '/') : NULL;
    long v = -1;
    if (!base)
        return -1;
    snprintf(path, sizeof path, "/sys/class/drm/%s/device/vendor", base + 1);
    FILE *f = fopen(path, "r");
    if (f) {
        if (fscanf(f, "%li", &v) != 1)
            v = -1;
        fclose(f);
    }
    return v;
}

static EGLContext make_context(EGLDisplay d, int *robust)
{
    EGLConfig cfg = 0;
    EGLint n = 0;
    const EGLint cattr[] = {EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT, EGL_SURFACE_TYPE, 0, EGL_NONE};
    const char *ext = eglQueryString(d, EGL_EXTENSIONS);
    if (!eglChooseConfig(d, cattr, &cfg, 1, &n) || n < 1) {
        if (!icontains(ext, "EGL_KHR_no_config_context"))
            return EGL_NO_CONTEXT;
        cfg = (EGLConfig)0;     /* EGL_NO_CONFIG_KHR */
    }
    if (!icontains(ext, "EGL_KHR_surfaceless_context"))
        return EGL_NO_CONTEXT;
    eglBindAPI(EGL_OPENGL_ES_API);
    EGLContext c = EGL_NO_CONTEXT;
    if (icontains(ext, "EGL_EXT_create_context_robustness")) {
        const EGLint a[] = {EGL_CONTEXT_MAJOR_VERSION, 3, EGL_CONTEXT_MINOR_VERSION, 1,
                            EGL_CONTEXT_OPENGL_RESET_NOTIFICATION_STRATEGY_EXT,
                            EGL_LOSE_CONTEXT_ON_RESET_EXT, EGL_NONE};
        c = eglCreateContext(d, cfg, EGL_NO_CONTEXT, a);
    }
    *robust = c != EGL_NO_CONTEXT;
    if (c == EGL_NO_CONTEXT) {
        const EGLint a[] = {EGL_CONTEXT_MAJOR_VERSION, 3, EGL_CONTEXT_MINOR_VERSION, 1, EGL_NONE};
        c = eglCreateContext(d, cfg, EGL_NO_CONTEXT, a);
    }
    if (c != EGL_NO_CONTEXT && !eglMakeCurrent(d, EGL_NO_SURFACE, EGL_NO_SURFACE, c)) {
        eglDestroyContext(d, c);
        c = EGL_NO_CONTEXT;
    }
    return c;
}

/* list devices, or open the first one whose renderer contains `match` */
static int open_gpu(const char *match, int list, int *robust)
{
    const char *cext = eglQueryString(EGL_NO_DISPLAY, EGL_EXTENSIONS);
    if (!icontains(cext, "EGL_EXT_platform_device")) {
        fprintf(stderr, "EGL_EXT_platform_device not supported\n");
        return 0;
    }
    pQueryDevices = (void *)eglGetProcAddress("eglQueryDevicesEXT");
    pQueryDeviceString = (void *)eglGetProcAddress("eglQueryDeviceStringEXT");
    pGetPlatformDisplay = (void *)eglGetProcAddress("eglGetPlatformDisplayEXT");
    if (!pQueryDevices || !pGetPlatformDisplay)
        return 0;
    EGLDeviceEXT devs[16];
    EGLint n = 0;
    if (!pQueryDevices(16, devs, &n))
        return 0;
    for (int i = 0; i < n; i++) {
        const char *node = pQueryDeviceString ?
            pQueryDeviceString(devs[i], EGL_DRM_DEVICE_FILE_EXT) : NULL;
        long vendor = drm_vendor(node);
        if (!list && vendor >= 0 && vendor != 0x8086 && !strcmp(match, "Intel"))
            continue;           /* don't wake other GPUs' drivers when looking for Intel */
        EGLDisplay d = pGetPlatformDisplay(EGL_PLATFORM_DEVICE_EXT, devs[i], NULL);
        EGLint maj, min;
        if (d == EGL_NO_DISPLAY || !eglInitialize(d, &maj, &min))
            continue;
        EGLContext c = make_context(d, robust);
        if (c == EGL_NO_CONTEXT) {
            if (list)
                printf("device %d: %s: no GLES 3.1 surfaceless context\n", i,
                       node ? node : "(no DRM node)");
            eglTerminate(d);
            continue;
        }
        const char *r = (const char *)glGetString(GL_RENDERER);
        const char *v = (const char *)glGetString(GL_VERSION);
        if (list)
            printf("device %d: %s: %s | %s\n", i, node ? node : "(no DRM node)", r, v);
        if (!list && icontains(r, match)) {
            if (*robust) {
                pResetStatus = (void *)eglGetProcAddress("glGetGraphicsResetStatus");
                if (!pResetStatus)
                    pResetStatus = (void *)eglGetProcAddress("glGetGraphicsResetStatusKHR");
                if (!pResetStatus)
                    pResetStatus = (void *)eglGetProcAddress("glGetGraphicsResetStatusEXT");
            }
            return 1;
        }
        eglMakeCurrent(d, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
        eglDestroyContext(d, c);
        eglTerminate(d);
    }
    return 0;
}

/* ------------------------------------------------------------------ main */

static void check_reset(const char *where)
{
    GLenum e = glGetError();
    GLenum r = pResetStatus ? pResetStatus() : 0;
    if (r || e == GL_CONTEXT_LOST) {
        printf("GPU RESET during %s (reset status 0x%x, GL error 0x%x)\n", where, r, e);
        exit(3);
    }
    if (e) {
        printf("GL error 0x%x during %s\n", e, where);
        exit(2);
    }
}

static void usage(void)
{
    fputs("usage: gpuverify [--seconds N] [--ref FILE] [--iters N] [--layers N]\n"
          "                 [--gap-ms MIN:MAX] [--match STR] [--keep-going] [--list]\n", stderr);
    exit(2);
}

int main(int argc, char **argv)
{
    double seconds = 0;
    const char *ref_path = NULL, *match = "Intel";
    uint32_t iters = 2048;
    int keep_going = 0, list = 0, robust = 0;
    int layers = LAYERS, gap_min = 0, gap_max = 0;
    unsigned int seed = (unsigned int)time(NULL);

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--seconds") && i + 1 < argc)
            seconds = atof(argv[++i]);
        else if (!strcmp(argv[i], "--ref") && i + 1 < argc)
            ref_path = argv[++i];
        else if (!strcmp(argv[i], "--iters") && i + 1 < argc)
            iters = (uint32_t)strtoul(argv[++i], NULL, 0);
        else if (!strcmp(argv[i], "--match") && i + 1 < argc)
            match = argv[++i];
        else if (!strcmp(argv[i], "--layers") && i + 1 < argc)
            layers = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--gap-ms") && i + 1 < argc) {
            if (sscanf(argv[++i], "%d:%d", &gap_min, &gap_max) != 2 || gap_min < 0
                || gap_max < gap_min)
                usage();
        } else if (!strcmp(argv[i], "--keep-going"))
            keep_going = 1;
        else if (!strcmp(argv[i], "--list"))
            list = 1;
        else
            usage();
    }
    if (layers < 1)
        usage();
    setvbuf(stdout, NULL, _IOLBF, 0);
    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);

    if (list) {
        open_gpu(match, 1, &robust);
        return 0;
    }
    if (!open_gpu(match, 0, &robust)) {
        fprintf(stderr, "no GPU with \"%s\" in its GLES 3.1 renderer name (try --list)\n", match);
        return 2;
    }
    const char *renderer = (const char *)glGetString(GL_RENDERER);
    const char *version = (const char *)glGetString(GL_VERSION);
    printf("gpuverify: %s | %s | reset detection %s\n", renderer, version,
           pResetStatus ? "on" : "off");

    /* compute setup */
    GLuint cprog = program(shader(GL_COMPUTE_SHADER, CS), 0);
    size_t cbytes = (size_t)N_INV * WORDS * 4;
    GLuint ssbo;
    glGenBuffers(1, &ssbo);
    glBindBuffer(GL_SHADER_STORAGE_BUFFER, ssbo);
    glBufferData(GL_SHADER_STORAGE_BUFFER, cbytes, NULL, GL_DYNAMIC_READ);
    glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 0, ssbo);
    glUseProgram(cprog);
    glUniform1ui(glGetUniformLocation(cprog, "iters"), iters);

    /* render setup */
    GLuint rprog = program(shader(GL_VERTEX_SHADER, VS), shader(GL_FRAGMENT_SHADER, FS));
    GLint mode_loc = glGetUniformLocation(rprog, "mode");
    uint32_t *texels = malloc(TEXSZ * TEXSZ * 4);
    for (uint32_t i = 0; i < TEXSZ * TEXSZ; i++)
        texels[i] = h32(i * 2654435761u + 12345u);
    GLuint tex, fbo, rbo, vao;
    glGenTextures(1, &tex);
    glBindTexture(GL_TEXTURE_2D, tex);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, TEXSZ, TEXSZ, 0, GL_RGBA, GL_UNSIGNED_BYTE, texels);
    glGenerateMipmap(GL_TEXTURE_2D);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR_MIPMAP_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_REPEAT);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_REPEAT);
    free(texels);
    glGenRenderbuffers(1, &rbo);
    glBindRenderbuffer(GL_RENDERBUFFER, rbo);
    glRenderbufferStorage(GL_RENDERBUFFER, GL_RGBA8, FB, FB);
    glGenFramebuffers(1, &fbo);
    glBindFramebuffer(GL_FRAMEBUFFER, fbo);
    glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_RENDERBUFFER, rbo);
    if (glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) {
        fprintf(stderr, "framebuffer incomplete\n");
        return 2;
    }
    glGenVertexArrays(1, &vao);
    glBindVertexArray(vao);
    glViewport(0, 0, FB, FB);
    glUseProgram(rprog);
    glUniform1i(glGetUniformLocation(rprog, "tex"), 0);
    glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA);
    check_reset("setup");

    size_t rbytes = (size_t)FB * FB * 4;
    uint32_t *zero = calloc(1, cbytes), *cbuf = malloc(cbytes), *cgold = malloc(cbytes);
    uint32_t *ref = malloc((size_t)N_INV * 2 * 4);
    unsigned char *rbuf = malloc(rbytes), *rgold = malloc(rbytes);
    if (!zero || !cbuf || !cgold || !ref || !rbuf || !rgold) {
        fprintf(stderr, "out of memory\n");
        return 2;
    }
    double t = now();
    cpu_reference(ref, iters);
    printf("CPU reference: %.1f s; %u invocations x %u iterations, %d layers at %dx%d\n",
           now() - t, N_INV, iters, layers, FB, FB);
    if (gap_max > 0)
        printf("light mode: random %d-%d ms pause between rounds\n", gap_min, gap_max);

    double t0 = now(), next_report = t0 + 10, tc = 0, tr = 0;
    unsigned long it = 0, errors = 0;
    while (!stop_flag && (seconds <= 0 || now() - t0 < seconds)) {
        /* ---- compute */
        double a = now();
        glBindBuffer(GL_SHADER_STORAGE_BUFFER, ssbo);
        glBufferSubData(GL_SHADER_STORAGE_BUFFER, 0, cbytes, zero);   /* no stale results */
        glUseProgram(cprog);
        glDispatchCompute(N_INV / LOCAL, 1, 1);
        glMemoryBarrier(GL_BUFFER_UPDATE_BARRIER_BIT);
        void *m = glMapBufferRange(GL_SHADER_STORAGE_BUFFER, 0, cbytes, GL_MAP_READ_BIT);
        if (!m) {
            check_reset("compute readback");
            printf("glMapBufferRange failed\n");
            return 2;
        }
        memcpy(cbuf, m, cbytes);
        glUnmapBuffer(GL_SHADER_STORAGE_BUFFER);
        check_reset("compute");
        tc += now() - a;

        /* ---- render */
        a = now();
        glUseProgram(rprog);
        glClearColor(1, 0, 1, 1);                       /* poison: a skipped draw shows */
        glClear(GL_COLOR_BUFFER_BIT);
        glDisable(GL_BLEND);
        glUniform1i(mode_loc, 0);
        glDrawArrays(GL_TRIANGLES, 0, 6);
        glEnable(GL_BLEND);
        glUniform1i(mode_loc, 1);
        glDrawArraysInstanced(GL_TRIANGLES, 0, 6, layers);
        memset(rbuf, 0, rbytes);
        glReadPixels(0, 0, FB, FB, GL_RGBA, GL_UNSIGNED_BYTE, rbuf);
        check_reset("render");
        tr += now() - a;

        /* ---- check */
        unsigned long bad = 0;
        if (it == 0) {
            long first = -1;
            for (uint32_t i = 0; i < N_INV; i++)
                for (int w = 0; w < 2; w++)
                    if (cbuf[i * WORDS + w] != ref[i * 2 + w]) {
                        if (first < 0)
                            first = i * WORDS + w;
                        bad++;
                    }
            if (bad) {
                printf("MISMATCH compute iteration 0 vs CPU reference: %lu words differ "
                       "(first word %ld: got 0x%08x want 0x%08x)\n", bad, first,
                       cbuf[first], ref[first / WORDS * 2 + first % WORDS]);
                errors++;
                if (!keep_going)
                    break;
            }
            memcpy(cgold, cbuf, cbytes);
            memcpy(rgold, rbuf, rbytes);
            uint64_t hc = fnv1a(cgold, cbytes), hr = fnv1a(rgold, rbytes);
            printf("golden: compute %016llx render %016llx\n",
                   (unsigned long long)hc, (unsigned long long)hr);
            if (ref_path && !bad) {
                char id[1024], line[1024], fid[1024] = "";
                unsigned long long fc = 0, fr = 0;
                snprintf(id, sizeof id, "%s | %s | n=%u iters=%u layers=%d fb=%d",
                         renderer, version, N_INV, iters, layers, FB);
                FILE *f = fopen(ref_path, "r");
                if (f) {
                    while (fgets(line, sizeof line, f)) {
                        line[strcspn(line, "\n")] = 0;
                        if (!strncmp(line, "id=", 3))
                            snprintf(fid, sizeof fid, "%s", line + 3);
                        sscanf(line, "compute=%llx", &fc);
                        sscanf(line, "render=%llx", &fr);
                    }
                    fclose(f);
                    if (strcmp(fid, id)) {
                        printf("note: %s was made with another driver or other parameters; "
                               "not compared (delete it to make a new one at a safe offset)\n",
                               ref_path);
                    } else if (fc != hc || fr != hr) {
                        printf("MISMATCH iteration 0 vs reference %s: compute %s, render %s\n",
                               ref_path, fc == hc ? "same" : "DIFFERENT",
                               fr == hr ? "same" : "DIFFERENT");
                        errors++;
                        if (!keep_going)
                            break;
                    } else {
                        printf("golden matches the reference %s\n", ref_path);
                    }
                } else if ((f = fopen(ref_path, "w"))) {
                    fprintf(f, "# gpuverify reference, made at a safe offset; delete to remake\n"
                               "id=%s\ncompute=%016llx\nrender=%016llx\n",
                            id, (unsigned long long)hc, (unsigned long long)hr);
                    fclose(f);
                    printf("reference written to %s\n", ref_path);
                } else {
                    printf("cannot write %s\n", ref_path);
                }
            }
        } else {
            if (memcmp(cbuf, cgold, cbytes)) {
                long first = -1;
                for (size_t i = 0; i < cbytes / 4; i++)
                    if (cbuf[i] != cgold[i]) {
                        if (first < 0)
                            first = i;
                        bad++;
                    }
                printf("MISMATCH compute iteration %lu: %lu of %zu words differ "
                       "(first word %ld = invocation %ld %s: got 0x%08x want 0x%08x)\n",
                       it, bad, cbytes / 4, first, first / WORDS,
                       first % WORDS == 2 ? "float" : "int", cbuf[first], cgold[first]);
                errors++;
            }
            if (memcmp(rbuf, rgold, rbytes)) {
                unsigned long px = 0;
                long first = -1;
                int maxd = 0;
                for (size_t i = 0; i < (size_t)FB * FB; i++) {
                    int d = 0;
                    for (int c = 0; c < 4; c++) {
                        int dd = abs(rbuf[i * 4 + c] - rgold[i * 4 + c]);
                        d = dd > d ? dd : d;
                    }
                    if (d) {
                        if (first < 0)
                            first = i;
                        px++;
                        maxd = d > maxd ? d : maxd;
                    }
                }
                printf("MISMATCH render iteration %lu: %lu pixels differ, max channel "
                       "difference %d (first at x=%ld y=%ld)\n",
                       it, px, maxd, first % FB, first / FB);
                errors++;
            }
            if (errors && !keep_going)
                break;
        }
        it++;
        if (gap_max > 0 && !stop_flag) {        /* idle: let the GPU enter RC6 */
            int ms = gap_min + (gap_max > gap_min ? rand_r(&seed) % (gap_max - gap_min + 1) : 0);
            struct timespec ts = {ms / 1000, (ms % 1000) * 1000000L};
            nanosleep(&ts, NULL);
        }
        if (now() >= next_report) {
            printf("t=%.0fs iterations=%lu (compute %.0f ms, render %.0f ms each) errors=%lu\n",
                   now() - t0, it, tc / it * 1000, tr / it * 1000, errors);
            next_report += 10;
        }
    }
    printf("gpuverify: %lu iterations in %.0f s, %lu errors\n", it, now() - t0, errors);
    return errors ? 1 : 0;
}
