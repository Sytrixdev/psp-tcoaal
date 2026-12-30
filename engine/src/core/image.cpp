#include "image.h"

#include <zlib.h>

#include <algorithm>
#include <cmath>
#include <cstring>
#include <list>
#include <unordered_map>

#include "../platform/platform.h"
#include "fs.h"
#include "sha256.h"

Image::~Image() {
    for (auto& c : chunks) gfx::texture_destroy(c.tex);
}

namespace images {

struct Entry {
    Image* img = nullptr;
    uint64_t last = 0;
    bool pinned = false;
    bool missing = false;
};

static std::unordered_map<std::string, Entry> g_cache;
static size_t g_used = 0;
static size_t g_budget = 20u << 20;
static uint64_t g_tick = 0;
static bool g_low_quality = true;
static uint32_t g_quality_gen = 0;

static uint16_t rd16(const uint8_t* p) { return (uint16_t)(p[0] | (p[1] << 8)); }
static uint32_t rd32(const uint8_t* p) { return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24); }

struct Decoded {
    struct Chunk {
        int x, y, w, h, stride, rows;
        void* pixels;
        uint32_t* palette;
    };
    int w = 0, h = 0, ow = 0, oh = 0, fmt = 0, flags = 0;
    std::vector<Chunk> chunks;
    bool ok = false;
};

static void free_decoded(Decoded& d) {
    for (auto& c : d.chunks) {
        gfx::release(c.pixels);
        gfx::release(c.palette);
    }
    d.chunks.clear();
}

static bool lz4_decompress(const uint8_t* src, size_t src_len, uint8_t* dst, size_t dst_len) {
    size_t ip = 0, op = 0;
    while (ip < src_len) {
        uint8_t tok = src[ip++];
        size_t lit = tok >> 4;
        if (lit == 15) {
            while (ip < src_len) {
                uint8_t b = src[ip++];
                lit += b;
                if (b != 255) break;
            }
        }
        if (ip + lit > src_len || op + lit > dst_len) return false;
        if (lit > 0) {
            std::memcpy(dst + op, src + ip, lit);
            ip += lit;
            op += lit;
        }
        if (ip >= src_len) break;
        if (ip + 2 > src_len) return false;
        size_t off = (size_t)src[ip] | ((size_t)src[ip + 1] << 8);
        ip += 2;
        if (off == 0 || off > op) return false;
        size_t mlen = (size_t)(tok & 15) + 4;
        if ((tok & 15) == 15) {
            while (ip < src_len) {
                uint8_t b = src[ip++];
                mlen += b;
                if (b != 255) break;
            }
        }
        if (op + mlen > dst_len) return false;
        size_t match = op - off;
        if (off >= 8) {
            while (mlen >= 8) {
                std::memcpy(dst + op, dst + match, 8);
                op += 8;
                match += 8;
                mlen -= 8;
            }
        }
        while (mlen--) dst[op++] = dst[match++];
    }
    return op == dst_len;
}

static inline uint32_t lerp_px(uint32_t a, uint32_t b, int t) {
    uint32_t it = (uint32_t)(256 - t), ut = (uint32_t)t;
    uint32_t rb = (((a & 0x00FF00FFu) * it + (b & 0x00FF00FFu) * ut + 0x00800080u) >> 8) & 0x00FF00FFu;
    uint32_t ga = (((((a >> 8) & 0x00FF00FFu) * it + ((b >> 8) & 0x00FF00FFu) * ut + 0x00800080u) >> 8) & 0x00FF00FFu) << 8;
    return rb | ga;
}

static bool downsample_psp_rgba8888(Decoded::Chunk& c, int orig_w, int orig_h, int tw, int th, bool swizzled) {
    int nx0 = (int)std::lround((double)c.x * tw / orig_w);
    int ny0 = (int)std::lround((double)c.y * th / orig_h);
    int nx1 = (int)std::lround((double)(c.x + c.w) * tw / orig_w);
    int ny1 = (int)std::lround((double)(c.y + c.h) * th / orig_h);
    int nw = std::max(1, nx1 - nx0);
    int nh = std::max(1, ny1 - ny0);
    int nstride = (nw + 15) & ~15;
    int nrows = (nh + 7) & ~7;
    size_t bytes = (size_t)nstride * nrows * 4;
    uint32_t* dst = (uint32_t*)gfx::alloc(bytes);
    if (!dst) return false;
    std::memset(dst, 0, bytes);
    const uint32_t* src = (const uint32_t*)c.pixels;
    struct SampleTap {
        int a, b, w;
    };
    std::vector<SampleTap> xmap((size_t)nw);
    for (int dx = 0; dx < nw; dx++) {
        double gs = ((nx0 + dx + 0.5) * orig_w) / tw - 0.5 - c.x;
        double fl = std::floor(gs);
        int x0 = std::clamp((int)fl, 0, c.w - 1);
        int x1 = std::min(x0 + 1, c.w - 1);
        int wx = (x0 == x1) ? 0 : std::clamp((int)std::lround((gs - fl) * 256.0), 0, 256);
        xmap[(size_t)dx] = {x0, x1, wx};
    }
    if (swizzled) {
        int tx_src = c.stride >> 2;
        int tx_dst = nstride >> 2;
        for (int dy = 0; dy < nh; dy++) {
            double gs = ((ny0 + dy + 0.5) * orig_h) / th - 0.5 - c.y;
            double fl = std::floor(gs);
            int y0 = std::clamp((int)fl, 0, c.h - 1);
            int y1 = std::min(y0 + 1, c.h - 1);
            int wy = (y0 == y1) ? 0 : std::clamp((int)std::lround((gs - fl) * 256.0), 0, 256);
            const size_t r0t = (size_t)(y0 >> 3) * tx_src;
            const int r0y = (y0 & 7) << 2;
            const size_t r1t = (size_t)(y1 >> 3) * tx_src;
            const int r1y = (y1 & 7) << 2;
            const size_t dst_row_tile = (size_t)(dy >> 3) * tx_dst;
            const int dst_ry = (dy & 7) << 2;
            for (int dx = 0; dx < nw; dx++) {
                const SampleTap& xt = xmap[(size_t)dx];
                uint32_t c00 = src[(r0t + (xt.a >> 2)) * 32 + r0y + (xt.a & 3)];
                uint32_t c10 = (xt.b == xt.a) ? c00 : src[(r0t + (xt.b >> 2)) * 32 + r0y + (xt.b & 3)];
                uint32_t top = xt.w ? lerp_px(c00, c10, xt.w) : c00;
                uint32_t px = top;
                if (wy) {
                    uint32_t c01 = src[(r1t + (xt.a >> 2)) * 32 + r1y + (xt.a & 3)];
                    uint32_t c11 = (xt.b == xt.a) ? c01 : src[(r1t + (xt.b >> 2)) * 32 + r1y + (xt.b & 3)];
                    uint32_t bot = xt.w ? lerp_px(c01, c11, xt.w) : c01;
                    px = lerp_px(top, bot, wy);
                }
                dst[(dst_row_tile + (dx >> 2)) * 32 + dst_ry + (dx & 3)] = px;
            }
        }
    } else {
        for (int dy = 0; dy < nh; dy++) {
            double gs = ((ny0 + dy + 0.5) * orig_h) / th - 0.5 - c.y;
            double fl = std::floor(gs);
            int y0 = std::clamp((int)fl, 0, c.h - 1);
            int y1 = std::min(y0 + 1, c.h - 1);
            int wy = (y0 == y1) ? 0 : std::clamp((int)std::lround((gs - fl) * 256.0), 0, 256);
            const uint32_t* s0 = src + (size_t)y0 * c.stride;
            const uint32_t* s1 = src + (size_t)y1 * c.stride;
            uint32_t* drow = dst + (size_t)dy * nstride;
            for (int dx = 0; dx < nw; dx++) {
                const SampleTap& xt = xmap[(size_t)dx];
                uint32_t top = xt.w ? lerp_px(s0[xt.a], s0[xt.b], xt.w) : s0[xt.a];
                uint32_t px = top;
                if (wy) {
                    uint32_t bot = xt.w ? lerp_px(s1[xt.a], s1[xt.b], xt.w) : s1[xt.a];
                    px = lerp_px(top, bot, wy);
                }
                drow[dx] = px;
            }
        }
    }
    gfx::release(c.pixels);
    c.x = nx0;
    c.y = ny0;
    c.w = nw;
    c.h = nh;
    c.stride = nstride;
    c.rows = nrows;
    c.pixels = dst;
    return true;
}

static Decoded decode_data(const std::string& rel, bool allow_half) {
    Decoded out;
    std::vector<uint8_t> d;
    if (!fs::read_data(rel, d) || d.size() < 20 || std::memcmp(d.data(), "TTEX", 4) != 0) return out;
    out.fmt = d[5];
    out.flags = d[6];
    out.w = rd16(&d[8]);
    out.h = rd16(&d[10]);
    out.ow = rd16(&d[12]);
    out.oh = rd16(&d[14]);
    int count = rd16(&d[16]);
    int orig_w = out.w, orig_h = out.h;
    double built_scale = out.ow > 0 ? (double)orig_w / out.ow : 1.0;
    bool low_res = allow_half && out.fmt == (int)gfx::Format::RGBA8888 && out.ow > 0 && (int64_t)orig_w * orig_h >= 65536 && built_scale > 0.50;
    int tw = orig_w, th = orig_h;
    if (low_res) {
        const double target_scale = 0.375;
        if (target_scale >= built_scale) {
            low_res = false;
        } else {
            tw = std::max(1, (int)std::lround(out.ow * target_scale));
            th = std::max(1, (int)std::lround(out.oh * target_scale));
        }
    }
    (void)rel;
    size_t pos = 20;
    const uint8_t* pal = nullptr;
    if (out.flags & 2) {
        pal = &d[pos];
        pos += 1024;
    }
    for (int k = 0; k < count; k++) {
        const uint8_t* e = &d[pos + (size_t)k * 24];
        Decoded::Chunk c{};
        c.x = rd16(e);
        c.y = rd16(e + 2);
        c.w = rd16(e + 4);
        c.h = rd16(e + 6);
        c.stride = rd16(e + 8);
        c.rows = rd16(e + 10);
        uint32_t off = rd32(e + 12), csize = rd32(e + 16), rsize = rd32(e + 20);
        c.pixels = gfx::alloc(rsize);
        if (!c.pixels || off + csize > d.size()) {
            gfx::release(c.pixels);
            free_decoded(out);
            return out;
        }
        if (out.flags & 8) {
            if (!lz4_decompress(&d[off], csize, (uint8_t*)c.pixels, rsize)) {
                gfx::release(c.pixels);
                free_decoded(out);
                return out;
            }
        } else if (out.flags & 4) {
            if (csize != rsize) {
                gfx::release(c.pixels);
                free_decoded(out);
                return out;
            }
            std::memcpy(c.pixels, &d[off], rsize);
        } else {
            uLongf out_len = rsize;
            if (uncompress((Bytef*)c.pixels, &out_len, &d[off], csize) != Z_OK || out_len != rsize) {
                gfx::release(c.pixels);
                free_decoded(out);
                return out;
            }
        }
        if (low_res && !downsample_psp_rgba8888(c, orig_w, orig_h, tw, th, (out.flags & 1) != 0)) {
            gfx::release(c.pixels);
            free_decoded(out);
            return out;
        }
        c.palette = nullptr;
        if (pal) {
            c.palette = (uint32_t*)gfx::alloc(1024);
            std::memcpy(c.palette, pal, 1024);
        }
        out.chunks.push_back(c);
    }
    if (low_res) {
        out.w = tw;
        out.h = th;
    }
    out.ok = true;
    return out;
}

static Image* finish(Decoded& d) {
    if (!d.ok) return nullptr;
    Image* img = new Image();
    img->w = d.w;
    img->h = d.h;
    img->ow = d.ow;
    img->oh = d.oh;
    img->fx = img->ow ? (float)img->w / img->ow : 1.0f;
    img->fy = img->oh ? (float)img->h / img->oh : 1.0f;
    for (auto& c : d.chunks) {
        ImageChunk ic{};
        ic.x = c.x;
        ic.y = c.y;
        ic.w = c.w;
        ic.h = c.h;
        ic.tex = gfx::texture_create(c.w, c.h, c.stride, c.rows, (gfx::Format)d.fmt, (d.flags & 1) != 0, c.pixels, c.palette);
        img->bytes += gfx::texture_bytes(ic.tex);
        img->chunks.push_back(ic);
    }
    d.chunks.clear();
    return img;
}

Image* load_data(const std::string& rel, bool allow_half) {
    Decoded d = decode_data(rel, allow_half);
    return finish(d);
}

static bool is_hashed(const std::string& name) {
    std::string n = name;
    if (!n.empty() && n[0] == '!') n = n.substr(1);
    size_t b = n.find("[BUST]");
    if (b != std::string::npos) n = n.substr(0, b);
    if (n.size() != 16) return false;
    for (char c : n) {
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
    }
    return true;
}

std::string resolve(const std::string& folder, const std::string& name, const char* ext) {
    if (is_hashed(name)) return folder + "/" + name;
    return hash_path(folder + "/" + name + ext);
}

static void evict(size_t need) {
    while (g_used + need > g_budget) {
        auto victim = g_cache.end();
        for (auto it = g_cache.begin(); it != g_cache.end(); ++it) {
            if (!it->second.img || it->second.pinned || it->second.last + 2 > g_tick) continue;
            if (victim == g_cache.end() || it->second.last < victim->second.last) victim = it;
        }
        if (victim == g_cache.end()) return;
        g_used -= victim->second.img->bytes;
        delete victim->second.img;
        g_cache.erase(victim);
    }
}

struct ReadyItem {
    std::string path;
    uint32_t gen = 0;
    Decoded dec;
};

static plat::Mutex* g_mutex = nullptr;
static plat::Signal* g_signal = nullptr;
static std::vector<std::string> g_queue;
static std::string g_working;
static std::vector<ReadyItem> g_ready;
static bool g_worker = false;

static void worker() {
    for (;;) {
        std::string job;
        bool low = false;
        uint32_t gen = 0;
        plat::mutex_lock(g_mutex);
        if (!g_queue.empty()) {
            job = g_queue.front();
            g_queue.erase(g_queue.begin());
            g_working = job;
            low = g_low_quality;
            gen = g_quality_gen;
        }
        plat::mutex_unlock(g_mutex);
        if (job.empty()) {
            plat::signal_wait(g_signal);
            continue;
        }
        Decoded d = decode_data(job + ".tex", low);
        plat::mutex_lock(g_mutex);
        g_ready.push_back({job, gen, std::move(d)});
        g_working.clear();
        plat::mutex_unlock(g_mutex);
    }
}

static void ensure_worker() {
    if (g_worker) return;
    g_worker = true;
    g_mutex = plat::mutex_create();
    g_signal = plat::signal_create();
    plat::start_thread(worker);
}

static void insert(const std::string& rel, Image* img) {
    Entry e;
    e.img = img;
    e.last = g_tick;
    e.missing = img == nullptr;
    if (img) {
        evict(img->bytes);
        g_used += img->bytes;
    } else {
        plat::log("missing image %s", rel.c_str());
    }
    g_cache[rel] = e;
}

static void collect_ready(const std::string* want) {
    if (!g_worker) return;
    std::vector<ReadyItem> ready;
    uint32_t cur_gen = 0;
    plat::mutex_lock(g_mutex);
    ready.swap(g_ready);
    cur_gen = g_quality_gen;
    plat::mutex_unlock(g_mutex);
    for (auto& r : ready) {
        if (r.gen != cur_gen || g_cache.count(r.path)) {
            free_decoded(r.dec);
            continue;
        }
        insert(r.path, finish(r.dec));
    }
    (void)want;
}

void prefetch_path(const std::string& rel) {
    if (g_cache.count(rel)) return;
    ensure_worker();
    plat::mutex_lock(g_mutex);
    bool queued = g_working == rel;
    for (auto& q : g_queue) {
        if (q == rel) queued = true;
    }
    for (auto& r : g_ready) {
        if (r.path == rel && r.gen == g_quality_gen) queued = true;
    }
    bool notify = !queued && g_queue.size() < 16;
    if (notify) g_queue.push_back(rel);
    plat::mutex_unlock(g_mutex);
    if (notify) plat::signal_post(g_signal);
}

void prefetch(const std::string& folder, const std::string& name) {
    if (name.empty()) return;
    prefetch_path(resolve(folder, name, ".png"));
}

static bool wait_pending(const std::string& rel) {
    if (!g_worker) return false;
    for (;;) {
        bool pending = false;
        plat::mutex_lock(g_mutex);
        if (g_working == rel) pending = true;
        for (auto it = g_queue.begin(); it != g_queue.end(); ++it) {
            if (*it == rel) {
                g_queue.erase(it);
                break;
            }
        }
        bool ready = false;
        for (auto& r : g_ready) {
            if (r.path == rel) ready = true;
        }
        plat::mutex_unlock(g_mutex);
        if (ready) {
            collect_ready(&rel);
            return true;
        }
        if (!pending) return false;
        plat::sleep_ms(1);
    }
}

Image* get_path(const std::string& rel) {
    auto it = g_cache.find(rel);
    if (it != g_cache.end()) {
        it->second.last = g_tick;
        return it->second.img;
    }
    if (wait_pending(rel)) {
        it = g_cache.find(rel);
        if (it != g_cache.end()) {
            it->second.last = g_tick;
            return it->second.img;
        }
    }
    Image* img = load_data(rel + ".tex", g_low_quality);
    insert(rel, img);
    return img;
}

Image* get(const std::string& folder, const std::string& name) {
    if (name.empty()) return nullptr;
    return get_path(resolve(folder, name, ".png"));
}

void preload(const std::string& folder, const std::string& name) { get(folder, name); }

void pin(const std::string& folder, const std::string& name, bool pinned) {
    if (name.empty()) return;
    std::string key = resolve(folder, name, ".png");
    get_path(key);
    auto it = g_cache.find(key);
    if (it != g_cache.end()) it->second.pinned = pinned;
}

void set_budget(size_t bytes) { g_budget = bytes; }
void trim() { evict(0); }
void tick() {
    g_tick++;
    collect_ready(nullptr);
}

void clear() {
    if (g_worker) {
        std::vector<ReadyItem> stale;
        plat::mutex_lock(g_mutex);
        g_quality_gen++;
        g_queue.clear();
        stale.swap(g_ready);
        plat::mutex_unlock(g_mutex);
        for (auto& r : stale) free_decoded(r.dec);
    }
    for (auto& kv : g_cache) {
        if (!kv.second.pinned) delete kv.second.img;
    }
    for (auto it = g_cache.begin(); it != g_cache.end();) {
        if (!it->second.pinned) it = g_cache.erase(it);
        else ++it;
    }
    g_used = 0;
    for (auto& kv : g_cache) {
        if (kv.second.img) g_used += kv.second.img->bytes;
    }
}

void set_low_quality(bool enabled) {
    bool changed = false;
    if (g_worker) {
        plat::mutex_lock(g_mutex);
        changed = (g_low_quality != enabled);
        g_low_quality = enabled;
        plat::mutex_unlock(g_mutex);
    } else {
        changed = (g_low_quality != enabled);
        g_low_quality = enabled;
    }
    if (changed) clear();
}

bool low_quality() { return g_low_quality; }

size_t used_bytes() { return g_used; }

}

namespace render {

static inline bool near_int(float v) { return std::fabs(v - std::round(v)) < 0.01f; }

void blit_screen(const Image* img, float srcx, float srcy, float srcw, float srch, float x0, float y0, float x1, float y1, uint32_t color,
                 gfx::Blend blend, bool smooth) {
    if (!img || srcw <= 0 || srch <= 0) return;
    float tx0 = srcx * img->fx, ty0 = srcy * img->fy;
    float tx1 = (srcx + srcw) * img->fx, ty1 = (srcy + srch) * img->fy;
    float kx = (x1 - x0) / (tx1 - tx0), ky = (y1 - y0) / (ty1 - ty0);
    for (const ImageChunk& c : img->chunks) {
        float cx0 = std::max(tx0, (float)c.x), cy0 = std::max(ty0, (float)c.y);
        float cx1 = std::min(tx1, (float)(c.x + c.w)), cy1 = std::min(ty1, (float)(c.y + c.h));
        if (cx1 <= cx0 || cy1 <= cy0) continue;
        float dx0 = x0 + (cx0 - tx0) * kx, dx1 = x0 + (cx1 - tx0) * kx;
        float dy0 = y0 + (cy0 - ty0) * ky, dy1 = y0 + (cy1 - ty0) * ky;
        gfx::sprite(c.tex, cx0 - c.x, cy0 - c.y, cx1 - c.x, cy1 - c.y, dx0, dy0, dx1, dy1, color, blend, smooth);
    }
}

void blit(const Image* img, float srcx, float srcy, float srcw, float srch, float dx, float dy, float scalex, float scaley, uint32_t color,
          gfx::Blend blend) {
    if (!img) return;
    float x0 = sx(dx), y0 = sy(dy);
    float x1 = sx(dx + srcw * scalex), y1 = sy(dy + srch * scaley);
    float pw = std::fabs(x1 - x0), ph = std::fabs(y1 - y0);
    float tw = srcw * img->fx, th = srch * img->fy;
    bool unscaled = std::fabs(pw - tw) < 0.05f && std::fabs(ph - th) < 0.05f;
    bool smooth = true;
    if (unscaled) {
        float rx = std::round(x0), ry = std::round(y0);
        x1 += rx - x0;
        y1 += ry - y0;
        x0 = rx;
        y0 = ry;
        if (images::low_quality()) smooth = !(near_int(srcx * img->fx) && near_int(srcy * img->fy));
    }
    blit_screen(img, srcx, srcy, srcw, srch, x0, y0, x1, y1, color, blend, smooth);
}

void blit_rotated(const Image* img, float srcx, float srcy, float srcw, float srch, float dx, float dy, float ox, float oy, float scalex,
                  float scaley, float angle, uint32_t color, gfx::Blend blend) {
    if (!img) return;
    if (std::fabs(angle) < 1e-4f) {
        blit(img, srcx, srcy, srcw, srch, dx - ox * scalex, dy - oy * scaley, scalex, scaley, color, blend);
        return;
    }
    float c = std::cos(angle), s = std::sin(angle);
    float tx0 = srcx * img->fx, ty0 = srcy * img->fy;
    float tx1 = (srcx + srcw) * img->fx, ty1 = (srcy + srch) * img->fy;
    for (const ImageChunk& ch : img->chunks) {
        float cx0 = std::max(tx0, (float)ch.x), cy0 = std::max(ty0, (float)ch.y);
        float cx1 = std::min(tx1, (float)(ch.x + ch.w)), cy1 = std::min(ty1, (float)(ch.y + ch.h));
        if (cx1 <= cx0 || cy1 <= cy0) continue;
        float lx[4] = {cx0, cx1, cx1, cx0}, ly[4] = {cy0, cy0, cy1, cy1};
        float xy[8], uv[8];
        for (int k = 0; k < 4; k++) {
            float ox_l = (lx[k] - tx0) / img->fx - ox, oy_l = (ly[k] - ty0) / img->fy - oy;
            float px = ox_l * scalex, py = oy_l * scaley;
            float rx = px * c - py * s, ry = px * s + py * c;
            xy[k * 2] = sx(dx + rx);
            xy[k * 2 + 1] = sy(dy + ry);
            uv[k * 2] = lx[k] - ch.x;
            uv[k * 2 + 1] = ly[k] - ch.y;
        }
        gfx::draw_quad(ch.tex, uv, xy, color, blend, true);
    }
}

void fill(float x, float y, float w, float h, uint32_t color, gfx::Blend blend) {
    gfx::fill(std::round(sx(x)), std::round(sy(y)), std::round(sx(x + w)), std::round(sy(y + h)), color, blend);
}

void fill_screen(uint32_t color, gfx::Blend blend) { gfx::fill(0, 0, gfx::SCREEN_W, gfx::SCREEN_H, color, blend); }

void tone(int r, int g, int b, int gray) {
    if (gray > 0) gfx::desaturate(gray / 255.0f);
    int ar = std::max(0, r), ag = std::max(0, g), ab = std::max(0, b);
    int sr = std::max(0, -r), sg = std::max(0, -g), sb = std::max(0, -b);
    if (ar || ag || ab) gfx::fill(0, 0, gfx::SCREEN_W, gfx::SCREEN_H, gfx::rgba(ar, ag, ab, 255), gfx::Blend::Add);
    if (sr || sg || sb) gfx::fill(0, 0, gfx::SCREEN_W, gfx::SCREEN_H, gfx::rgba(sr, sg, sb, 255), gfx::Blend::Subtract);
}

uint32_t color(int alpha) {
    alpha = std::clamp(alpha, 0, 255);
    return gfx::rgba(alpha, alpha, alpha, alpha);
}

uint32_t color_rgba(int r, int g, int b, int a) {
    a = std::clamp(a, 0, 255);
    return gfx::premul(std::clamp(r, 0, 255), std::clamp(g, 0, 255), std::clamp(b, 0, 255), a);
}

}
