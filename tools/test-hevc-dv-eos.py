#!/usr/bin/env python3
"""Exercise the HEVC EOS worker's layer ordering and eligibility with stub DPBs."""

import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
source = (ROOT / 'drivers/frame_provider/decoder/h265/vh265.c').read_text()
start = source.rindex('#ifdef CONFIG_AMLOGIC_MEDIA_ENHANCEMENT_DOLBYVISION', 0,
                      source.index('static struct hevc_state_s *hevc_eos_peer('))
end = source.index('static void vh265_work_implement(', start)
worker = source[end:]
assert 'hevc_flush_eos(hevc, vdec);' in worker[worker.index('hevc->dec_result == DEC_RESULT_EOS'):]

pts_start = source.index('static void stream_mode_fill_vf_pts(')
pts_end = source.index('\n}', pts_start) + 3

preamble = r"""
#include <stdbool.h>
typedef unsigned long long u64;
typedef unsigned int u32;
struct vframe_s {u32 pts; u64 pts_us64;};
#define PTS_TYPE_VIDEO 0
#include <assert.h>
#include <stddef.h>
#include <string.h>
enum {VDEC_STATUS_ACTIVE=1, VDEC_STATUS_CONNECTED, VDEC_STATUS_DISCONNECTED,
      VDEC_TYPE_STREAM_PARSER, VFORMAT_HEVC, INVALID_POC=-1};
struct PIC_s { int referenced, output_ready, vf_ref, pts_valid; u32 pts, stream_offset; u64 pts64; };
struct hevc_state_s {
    struct PIC_s *decoding_pic, pic;
    int decoded_poc, curr_POC, pic_decoded_lcu_idx, eos, is_used_v4l;
    int enable_fence, interlace_flag, wait_buf, vf_pre_count;
    char layer;
};
struct vdec_s {
    struct vdec_s *master, *slave;
    struct hevc_state_s *private;
    int status, next_status, type, format, sched;
    struct { int eos; } input;
    struct { int no_parser, use_ptsserv; } vbuf;
};
static int failed, miss, lookups;
static int first_lookup_pts_failed(int type) {assert(type==0); return failed;}
static int pts_lookup_offset_us64(int type, u32 offset, u32 *pts, u32 *size, u32 margin, u64 *us) {
    assert(!type && !offset && size && !margin);
    ++lookups;
    if (miss && failed) return -1;
    if (miss) failed=1;
    *pts=miss ? 1987499 : 3131250;
    *us=miss ? 22083333 : 34791667;
    return 0;
}
static char events[16];
static unsigned int n;
static void record(char c) { assert(n+1 < sizeof(events)); events[n++]=c; events[n]=0; }
#define hevc_print(...) ((void)0)
#define vdec_dual(v) ((v)->master || (v)->slave)
#define aux_data_is_avaible(h) 1
#define dolby_get_meta(h) record('M')
#define notify_v4l_eos(v) record('N')
static void check_pic_decoded_error(struct hevc_state_s *h, int lcu) {
    assert(h->eos && lcu==42);
    record('C');
}
static struct PIC_s *get_pic_by_POC(struct hevc_state_s *h, int poc) {
    return poc==21 ? &h->pic : NULL;
}
static void flush_output(struct hevc_state_s *h, struct PIC_s *p) {
    assert(h->eos);
    assert(!p || p==&h->pic);
    record(p ? h->layer : h->layer+('a'-'A'));
}
"""

tests = r"""
int main(void) {
    // A first miss reports success and the seek point. It is only
    // invalid for an already-playing dual-layer tail. The sticky flag
    // must not suppress a subsequent real timestamp.
    for (int test=0; test<7; ++test) {
        struct hevc_state_s h={.eos=1, .vf_pre_count=288};
        struct vdec_s el={0}, b={.slave=&el};
        struct vframe_s vf={0};
        u32 size=0;
        failed=lookups=0;
        miss=1;
        switch (test) {
        case 0: break;
        case 1: h.vf_pre_count=0; break;
        case 2: b.slave=NULL; break;
        case 3: h.eos=0; break;
        case 4: failed=1; miss=0; break;
        case 5: miss=0; break;
        case 6: h.pic.pts_valid=1; h.pic.pts=3127500; h.pic.pts64=34750000; break;
        }
        stream_mode_fill_vf_pts(&h,&b,&h.pic,&vf,&size);
        assert(lookups==(test==6 ? 0 : 1));
        if (!test) assert(!h.pic.pts_valid && !vf.pts && !vf.pts_us64);
        else if (test<4) assert(h.pic.pts_valid && vf.pts==1987499);
        else if (test<6) assert(h.pic.pts_valid && vf.pts==3131250);
        else assert(vf.pts==3127500 && vf.pts_us64==34750000);
    }
    for (int test=0; test<19; ++test) {
        struct hevc_state_s bl = {.layer='B', .decoded_poc=21, .curr_POC=21,
            .pic_decoded_lcu_idx=42, .pic={.referenced=1}};
        struct hevc_state_s el=bl;
        el.layer='E';
        struct vdec_s b={.private=&bl, .status=VDEC_STATUS_ACTIVE,
            .type=VDEC_TYPE_STREAM_PARSER, .format=VFORMAT_HEVC, .input={.eos=1}};
        struct vdec_s e=b;
        b.slave=&e; e.master=&b; e.private=&el; e.status=VDEC_STATUS_CONNECTED;
        struct vdec_s *active=&b;
        const char *want="CBN";
        n=0;
        switch (test) {
        case 0: want="ECB"; break;
        case 1:
            active=&e; e.status=VDEC_STATUS_ACTIVE; b.status=VDEC_STATUS_CONNECTED;
            el.decoding_pic=&el.pic; el.decoded_poc=INVALID_POC; want="MCEB"; break;
        case 2: bl.decoding_pic=&bl.pic; want="MECB"; break;
        case 3: el.decoded_poc=INVALID_POC; want="eCB"; break;
        case 4: el.pic.output_ready=1; want="eCB"; break;
        case 5: el.pic.vf_ref=1; want="eCB"; break;
        case 6: bl.pic.referenced=0; want="ECb"; break;
        case 7: b.slave=NULL; break;
        case 8: e.master=NULL; break;
        case 9: e.input.eos=0; break;
        case 10: b.input.eos=0; break;
        case 11: e.next_status=VDEC_STATUS_DISCONNECTED; break;
        case 12: e.type=0; break;
        case 13: e.sched=1; break;
        case 14: el.eos=1; break;
        case 15: el.decoding_pic=&el.pic; break;
        case 16: bl.is_used_v4l=1; break;
        case 17: el.enable_fence=1; break;
        case 18: el.wait_buf=1; break;
        }
        active->private->eos=1;
        hevc_flush_eos(active->private, active);
        assert(!strcmp(events,want));
        if (test<7) {
            assert(bl.eos && el.eos && !bl.decoding_pic && !el.decoding_pic);
            assert(bl.decoded_poc==INVALID_POC && el.decoded_poc==INVALID_POC);
            assert(bl.curr_POC==INVALID_POC && el.curr_POC==INVALID_POC);
            assert(!hevc_eos_peer(active));
        } else {
            assert(el.decoded_poc==21 && el.curr_POC==21);
        }
    }
}
"""

with tempfile.TemporaryDirectory() as tmp:
    exe = Path(tmp) / 'hevc-eos'
    subprocess.run([os.environ.get('HOSTCC', 'cc'), '-std=c11', '-Wall', '-Wextra', '-Werror',
                    '-DCONFIG_AMLOGIC_MEDIA_ENHANCEMENT_DOLBYVISION', '-x', 'c', '-', '-o', exe],
                   input=preamble + source[pts_start:pts_end] + source[start:end] + tests, text=True, check=True)
    subprocess.run([exe], check=True)
print('PASS: HEVC EOS ordering, pending pictures, timestamp and fallback paths')
