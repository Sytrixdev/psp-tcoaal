#ifndef TB_AUDIO_QOA_H
#define TB_AUDIO_QOA_H

#include "util.h"

int audio_ogg_to_qoa(const uint8_t* ogg_data, size_t ogg_len, Buf* out_qoa);

#endif
