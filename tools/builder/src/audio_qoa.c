#include "audio_qoa.h"

#include <stdlib.h>
#include <string.h>

#if defined(__GNUC__) || defined(__clang__)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-function"
#pragma GCC diagnostic ignored "-Wunused-parameter"
#pragma GCC diagnostic ignored "-Wshadow"
#if !defined(__clang__)
#pragma GCC diagnostic ignored "-Wmaybe-uninitialized"
#endif
#endif
#define STB_VORBIS_NO_STDIO
#include "../third_party/stb_vorbis.c"
#if defined(__GNUC__) || defined(__clang__)
#pragma GCC diagnostic pop
#endif

#define QOA_SLICE_LEN 20
#define QOA_SLICES_PER_FRAME 256
#define QOA_FRAME_LEN (QOA_SLICES_PER_FRAME * QOA_SLICE_LEN)

typedef struct {
    int32_t history[4];
    int32_t weights[4];
} QoaLms;

static const int qoa_quant_tab[17] = {7, 7, 7, 5, 5, 3, 3, 1, 0, 0, 2, 2, 4, 4, 6, 6, 6};
static const int qoa_recip_tab[16] = {65536, 9363, 3121, 1457, 781, 475, 311, 216, 156, 117, 90, 71, 57, 47, 39, 32};
static const int qoa_dequant_tab[16][8] = {
    {1, -1, 3, -3, 5, -5, 7, -7},
    {5, -5, 18, -18, 32, -32, 49, -49},
    {16, -16, 53, -53, 95, -95, 147, -147},
    {34, -34, 113, -113, 203, -203, 315, -315},
    {63, -63, 210, -210, 378, -378, 588, -588},
    {104, -104, 345, -345, 621, -621, 966, -966},
    {158, -158, 528, -528, 950, -950, 1477, -1477},
    {228, -228, 760, -760, 1368, -1368, 2128, -2128},
    {316, -316, 1053, -1053, 1895, -1895, 2947, -2947},
    {422, -422, 1405, -1405, 2529, -2529, 3934, -3934},
    {548, -548, 1828, -1828, 3290, -3290, 5117, -5117},
    {696, -696, 2320, -2320, 4176, -4176, 6496, -6496},
    {868, -868, 2893, -2893, 5207, -5207, 8099, -8099},
    {1064, -1064, 3548, -3548, 6386, -6386, 9933, -9933},
    {1286, -1286, 4288, -4288, 7718, -7718, 12005, -12005},
    {1536, -1536, 5120, -5120, 9216, -9216, 14336, -14336},
};

static inline int qoa_clamp(int v, int mn, int mx) { return v < mn ? mn : (v > mx ? mx : v); }

static inline int qoa_clamp_s16(int v) {
    if ((uint32_t)(v + 32768) > 65535u) return v < -32768 ? -32768 : 32767;
    return v;
}

static inline int qoa_div(int v, int sf) {
    int reciprocal = qoa_recip_tab[sf];
    int n = (v * reciprocal + (1 << 15)) >> 16;
    n = n + ((v > 0) - (v < 0)) - ((n > 0) - (n < 0));
    return n;
}

static inline int qoa_lms_predict(const QoaLms* lms) {
    int64_t p = 0;
    for (int i = 0; i < 4; i++) p += (int64_t)lms->weights[i] * lms->history[i];
    return (int)(p >> 13);
}

static inline void qoa_lms_update(QoaLms* lms, int sample, int residual) {
    int delta = residual >> 4;
    for (int i = 0; i < 4; i++) lms->weights[i] += lms->history[i] < 0 ? -delta : delta;
    for (int i = 0; i < 3; i++) lms->history[i] = lms->history[i + 1];
    lms->history[3] = sample;
}

static void put_u64(Buf* b, uint64_t v) {
    for (int i = 0; i < 8; i++) buf_u8(b, (uint8_t)(v >> (i * 8)));
}

static void put_i16(Buf* b, int16_t v) {
    uint16_t u = (uint16_t)v;
    buf_u8(b, (uint8_t)(u & 0xFF));
    buf_u8(b, (uint8_t)(u >> 8));
}

static int ci_prefix(const char* s, const char* key, size_t kl) {
    for (size_t i = 0; i < kl; i++) {
        char a = s[i], b = key[i];
        if (!a) return 0;
        if (a >= 'A' && a <= 'Z') a = (char)(a + 32);
        if (b >= 'A' && b <= 'Z') b = (char)(b + 32);
        if (a != b) return 0;
    }
    return s[kl] == '=';
}

static int64_t comment_int(stb_vorbis_comment vc, const char* key) {
    size_t kl = strlen(key);
    for (int i = 0; i < vc.comment_list_length; i++) {
        const char* c = vc.comment_list[i];
        if (c && ci_prefix(c, key, kl)) return strtoll(c + kl + 1, NULL, 10);
    }
    return -1;
}

int audio_ogg_to_qoa(const uint8_t* ogg_data, size_t ogg_len, Buf* out_qoa) {
    int err = 0;
    stb_vorbis* v = stb_vorbis_open_memory(ogg_data, (int)ogg_len, &err, NULL);
    if (!v) return 0;
    stb_vorbis_info info = stb_vorbis_get_info(v);
    stb_vorbis_comment vc = stb_vorbis_get_comment(v);
    int ch = info.channels > 1 ? 2 : 1;
    uint32_t rate = info.sample_rate;
    int64_t ls = comment_int(vc, "LOOPSTART");
    int64_t ll = comment_int(vc, "LOOPLENGTH");
    uint32_t loop_start = (ls >= 0 && ll > 0) ? (uint32_t)ls : 0;
    uint32_t loop_end = (ls >= 0 && ll > 0) ? (uint32_t)(ls + ll) : 0;

    unsigned int est_samples = stb_vorbis_stream_length_in_samples(v);
    size_t pcm_cap = est_samples > 0 ? (size_t)est_samples : 65536;
    size_t total_frames = 0;
    int16_t* pcm = xmalloc(pcm_cap * (size_t)info.channels * sizeof(int16_t));
    for (;;) {
        if (total_frames + 4096 > pcm_cap) {
            pcm_cap *= 2;
            pcm = xrealloc(pcm, pcm_cap * (size_t)info.channels * sizeof(int16_t));
        }
        int got = stb_vorbis_get_samples_short_interleaved(v, info.channels, pcm + total_frames * (size_t)info.channels, 4096 * info.channels);
        if (got <= 0) break;
        total_frames += (size_t)got;
    }
    int src_ch = info.channels;
    stb_vorbis_close(v);

    if (src_ch > 2) {
        for (size_t i = 0; i < total_frames; i++) {
            pcm[i * 2 + 0] = pcm[i * (size_t)src_ch + 0];
            pcm[i * 2 + 1] = pcm[i * (size_t)src_ch + 1];
        }
    }

    if (loop_end > total_frames) loop_end = (uint32_t)total_frames;
    if (loop_start >= total_frames) loop_start = loop_end = 0;

    buf_put(out_qoa, "TQOA", 4);
    buf_u32(out_qoa, rate);
    buf_u16(out_qoa, (uint16_t)ch);
    buf_u16(out_qoa, 0);
    buf_u32(out_qoa, (uint32_t)total_frames);
    buf_u32(out_qoa, loop_start);
    buf_u32(out_qoa, loop_end);

    QoaLms lms[2];
    int prev_sf[2] = {0, 0};
    for (int c = 0; c < ch; c++) {
        memset(&lms[c], 0, sizeof(QoaLms));
        lms[c].weights[2] = -(1 << 13);
        lms[c].weights[3] = (1 << 14);
    }

    for (size_t fstart = 0; fstart < total_frames; fstart += QOA_FRAME_LEN) {
        size_t flen = total_frames - fstart;
        if (flen > QOA_FRAME_LEN) flen = QOA_FRAME_LEN;
        for (int c = 0; c < ch; c++) {
            for (int i = 0; i < 4; i++) {
                lms[c].history[i] = qoa_clamp_s16(lms[c].history[i]);
                lms[c].weights[i] = qoa_clamp_s16(lms[c].weights[i]);
                put_i16(out_qoa, (int16_t)lms[c].history[i]);
            }
            for (int i = 0; i < 4; i++) put_i16(out_qoa, (int16_t)lms[c].weights[i]);
        }
        for (size_t off = 0; off < flen; off += QOA_SLICE_LEN) {
            size_t slen = flen - off;
            if (slen > QOA_SLICE_LEN) slen = QOA_SLICE_LEN;
            for (int c = 0; c < ch; c++) {
                uint64_t best_rank = UINT64_MAX;
                uint64_t best_slice = 0;
                QoaLms best_lms = lms[c];
                int best_sf = 0;
                for (int sfi = 0; sfi < 16; sfi++) {
                    int sf = (sfi + prev_sf[c]) & 15;
                    QoaLms cand = lms[c];
                    uint64_t slice = (uint64_t)sf;
                    uint64_t cur_rank = 0;
                    for (size_t i = 0; i < slen; i++) {
                        int sample = pcm[(fstart + off + i) * (size_t)ch + (size_t)c];
                        int predicted = qoa_lms_predict(&cand);
                        int residual = sample - predicted;
                        int scaled = qoa_div(residual, sf);
                        int clamped = qoa_clamp(scaled, -8, 8);
                        int quantized = qoa_quant_tab[clamped + 8];
                        int dequantized = qoa_dequant_tab[sf][quantized];
                        int reconstructed = qoa_clamp_s16(predicted + dequantized);
                        int64_t wsum = (int64_t)cand.weights[0] * cand.weights[0] + (int64_t)cand.weights[1] * cand.weights[1] +
                                       (int64_t)cand.weights[2] * cand.weights[2] + (int64_t)cand.weights[3] * cand.weights[3];
                        int64_t wpen = (wsum >> 18) - 0x8ff;
                        if (wpen < 0) wpen = 0;
                        int64_t e = (int64_t)sample - reconstructed;
                        cur_rank += (uint64_t)(e * e) + (uint64_t)(wpen * wpen);
                        if (cur_rank > best_rank) break;
                        qoa_lms_update(&cand, reconstructed, dequantized);
                        slice = (slice << 3) | (uint64_t)quantized;
                    }
                    if (cur_rank < best_rank) {
                        best_rank = cur_rank;
                        best_slice = slice;
                        best_lms = cand;
                        best_sf = sf;
                    }
                }
                prev_sf[c] = best_sf;
                lms[c] = best_lms;
                best_slice <<= (QOA_SLICE_LEN - slen) * 3;
                put_u64(out_qoa, best_slice);
            }
        }
    }
    free(pcm);
    return 1;
}
