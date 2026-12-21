/* SPDX-License-Identifier: MPL-2.0 */
/* Render on a single clock outside rbp. Check the returned mix against
 * the local decode before enabling subtraction on a live deck. */
#include "bank.h"
#include <stdio.h>
#include <string.h>
#include <math.h>
#include <zlib.h>
#ifdef _WIN32
#include <io.h>
#define sync_file _commit
#else
#include <unistd.h>
#define sync_file fsync
#endif
#include "../../mod/modules/stems/overcue/sha256.h"

enum { HALF = 32, INPUT = 320*32, OUTPUT = 147*32 };
struct timeline {
    unsigned frames96, frames44;
    /* Advance in 1/147 of an input sample. A prepared WAV is already aligned. */
    unsigned advance;
};
static int16_t coeff[147][HALF*2];
static int16_t in[INPUT+2*HALF][2], out[OUTPUT][2];

/* Centred polyphase low pass, 96 -> 44.1 kHz. Zero extension at both ends.
 * Apply identical 6 dB headroom to the mix and both subtraction signals. */
static void filters(void)
{
    const double pi = 3.141592653589793, cutoff = 2.0*19700/96000;
    for (int p = 0; p < 147; p++) {
        double taps[2*HALF], sum = 0;
        for (int j = 0; j < 2*HALF; j++) {
            double x = j - HALF + 1 - p / 147.0;
            double w = .42 + .5*cos(pi*x/HALF) + .08*cos(2*pi*x/HALF);
            taps[j] = w * (x == 0 ? cutoff : sin(pi*x*cutoff)/(pi*x));
            sum += taps[j];
        }
        for (int j = 0; j < 2*HALF; j++)
            coeff[p][j] = (int16_t)lround(taps[j]*16384.0/sum);
    }
}

static void le32(uint8_t *p, uint32_t v)
{
    for (int i=0; i<4; i++) p[i] = (uint8_t)(v >> (8*i));
}

static int put(FILE *f, const void *buf, unsigned n, struct oc_sha *hash, uint32_t *crc)
{
    if (fwrite(buf,1,n,f) != n) return 0;
    if (hash) oc_sha_add(hash,buf,n);
    if (crc) *crc = (uint32_t)crc32(*crc,buf,n);
    return 1;
}

static int convert(const char *path, struct timeline time, FILE *stream, struct oc_sha *hash, uint32_t *crc)
{
    FILE *src = fopen(path,"rb");
    if (!src) return 0;
    int ok = 0;
#ifdef OC_LIVE
    uint64_t energy=0, error=0, local_energy=0, local_error=0;
    unsigned local_count=0;
    static int16_t anchor[OUTPUT][2];
#endif
    unsigned skip = time.advance/147u, phase = time.advance%147u;
    unsigned cursor = skip > HALF ? skip-HALF : 0;
    if (fseek(src,0,SEEK_END) || ftell(src)!=(long)(time.frames96*4u) ||
        fseek(src,(long)(cursor*4u),SEEK_SET)) goto done;
    for (unsigned base=0; base<time.frames44; base+=OUTPUT) {
#ifdef OC_LIVE
        if (!(base % (OUTPUT*16u)) && !oc_live_current()) goto done;
#endif
        /* Each OUTPUT block advances exactly INPUT frames. Carry both FIR
         * wings, zero-extending any tail lost to the provider's delay. */
        unsigned kept = base ? 2*HALF : HALF+cursor-skip;
        if (base) memcpy(in,in+INPUT,2*HALF*sizeof(*in));
        else memset(in,0,kept*sizeof(*in));
        unsigned take = INPUT+2*HALF-kept;
        if (take > time.frames96-cursor) {
            take=time.frames96-cursor;
            memset(in+kept+take,0,(INPUT+2*HALF-kept-take)*sizeof(*in));
        }
        if (fread(in+kept,4,take,src)!=take) goto done;
        cursor+=take;
        unsigned n = time.frames44-base < OUTPUT ? time.frames44-base : OUTPUT;
        for (unsigned i=0; i<n; i++) {
            unsigned pos = (i*320+phase)/147+1;
            const int16_t *h = coeff[(i*320+phase)%147];
            int64_t left=0, right=0;
            for (int j=0; j<2*HALF; j++) {
                left += in[pos+j][0]*h[j];
                right += in[pos+j][1]*h[j];
            }
            left = (left+16384)>>15;
            right = (right+16384)>>15;
            if (left < -32768 || left > 32767 || right < -32768 || right > 32767) goto done;
            out[i][0]=(int16_t)left;
            out[i][1]=(int16_t)right;
        }
#ifdef OC_LIVE
        if (hash) {
            if (fread(anchor,4,n,stream)!=n) goto done;
            if (!time.advance) oc_sha_add(hash,anchor,n*4u);
            for (unsigned i=0; i<n; i++) {
                /* The last 30 output frames plus filter lookahead can be
                 * absent when AAC ends exactly on a packet boundary. */
                if (time.advance && base+i+46 >= time.frames44) break;
                for (unsigned c=0; c<2; c++) {
                    int32_t sample=anchor[i][c], diff=out[i][c]*(time.advance ? 2 : 1)-sample;
                    local_energy += (uint64_t)(sample*sample);
                    local_error += (uint64_t)((int64_t)diff*diff);
                }
                local_count++;
            }
            if (local_count >= 44100 || base+n==time.frames44) {
                /* Check active windows separately so an aligned loud intro
                 * cannot hide a shifted or mismatched later section. */
                if (time.advance && local_energy > (uint64_t)local_count*2*128*128 &&
                    local_error > local_energy/10u) {
                    fputs("Live full-mix alignment failed in local window\n",stderr);
                    goto done;
                }
                energy+=local_energy;
                error+=local_error;
                local_count=0;
                local_energy=local_error=0;
            }
            continue;
        }
#endif
        if (!put(stream,out,n*4u,hash,crc)) goto done;
    }
#ifdef OC_LIVE
    if (hash) {
        if (fgetc(stream)!=EOF || ferror(stream)) goto done;
        printf("Live anchor energy=%llu squared-error=%llu\n",
               (unsigned long long)energy,(unsigned long long)error);
        /* Direct references precede the lossy AAC encode. Allow 4% error
         * energy there, retaining the tighter 0.5% for prepared WAVs. */
        if (!energy || error > energy/(time.advance ? 25u : 200u)) {
            fputs("Live full-mix alignment failed\n",stderr);
            goto done;
        }
    }
#endif
    ok = 1;
done:
    return fclose(src)==0 && ok;
}

static void entry(uint8_t *e, unsigned kind, unsigned role, unsigned at,
                  unsigned length, uint32_t crc, const char *name)
{
    le32(e,kind); le32(e+4,role); le32(e+8,at); le32(e+16,length);
    le32(e+24,crc); memcpy(e+32,name,strlen(name));
}

static int finish(FILE *file, int ok)
{
    if (ok && (fflush(file) || sync_file(fileno(file)))) ok=0;
    return fclose(file)==0 && ok;
}

#ifdef OC_LIVE
static int direct_timeline(FILE *reference, struct timeline *time)
{
    if (fseek(reference,0,SEEK_END)) return 0;
    long bytes=ftell(reference);
    if (bytes<4410*4 || bytes%4 || bytes>(long)(OC_MAX_SECONDS*44100u*4u) ||
        fseek(reference,0,SEEK_SET)) return 0;
    unsigned n=(unsigned)bytes/4u;
    /* FFmpeg's AAC encoder prepends one packet, the final partial packet
     * is padded, and OverCue rounds the coded timeline to 588-frame units. */
    unsigned packets=1u+(n+1023u)/1024u;
    if ((packets*1024u+587u)/588u*1280u != time->frames96) return 0;
    time->frames44=n;
    /* Remove only our new encode's priming and the provider's 29.5-sample
     * FIR delay. The original source's decoder padding belongs to the deck. */
    time->advance=(1024u*2u+59u)*160u;
    return 1;
}
#endif

int oc_render_pair(uint32_t frames)
{
    if (!frames || frames%1280 || frames > OC_MAX_SECONDS*96000u) return -1;
    filters();
    struct timeline time = {frames,frames/320u*147u,0};
    unsigned bytes=time.frames44*4u;
    uint8_t wav[44] = "RIFF";
    le32(wav+4,bytes+36); memcpy(wav+8,"WAVEfmt ",8); le32(wav+16,16);
    wav[20]=1; wav[22]=2; le32(wav+24,44100); le32(wav+28,176400);
    wav[32]=4; wav[34]=16; memcpy(wav+36,"data",4); le32(wav+40,bytes);
    struct oc_sha sha;
    oc_sha_init(&sha);
#ifdef OC_LIVE
    uint8_t header[44];
    const char *mode=getenv("OC_DIRECT");
    int direct=mode && !strcmp(mode,"1");
    const char *path=getenv("OC_ANCHOR");
    FILE *mix = fopen(direct ? "reference.pcm" : path ? path : "anchor.wav","rb");
    if (!mix) return -1;
    int ok;
    if (direct) {
        ok=direct_timeline(mix,&time);
        if (!ok) fputs("Live original and AAC durations disagree\n",stderr);
    } else {
        ok=fread(header,1,44,mix)==44 && !memcmp(header,wav,44);
        if (!ok) fputs("Live anchor WAV header mismatch\n",stderr);
        oc_sha_add(&sha,wav,44);
    }
    ok=ok && convert("capture/full-mix.pcm",time,mix,&sha,NULL);
    if (fclose(mix) || !ok) return -1;
#else
    FILE *mix = fopen("mix.part","wbx");
    if (!mix) return -1;
    int ok=put(mix,wav,44,&sha,NULL) && convert("capture/full-mix.pcm",time,mix,&sha,NULL);
    if (!finish(mix,ok)) return -1;
#endif
    uint8_t digest[32];
    char hex[65], manifest[384];
    oc_sha_end(&sha,digest);
    for (int i=0; i<32; i++) snprintf(hex+2*i,3,"%02x",digest[i]);
#ifdef OC_LIVE
    char expected[65];
    FILE *ref=fopen("anchor.sha","rb");
    if (!ref) return -1;
    ok=fread(expected,1,sizeof(expected),ref)==64 && !ferror(ref);
    expected[64]=0;
    if (direct) {
        /* Bound to the original file by the input worker and verified
         * again by the deck loader, independently of the temporary PCM. */
        ok=ok && strspn(expected,"0123456789abcdef")==64;
        if (ok) memcpy(hex,expected,sizeof(expected));
    } else ok=ok && !memcmp(hex,expected,64);
    if (fclose(ref) || !ok) {
        fputs("Live anchor SHA-256 mismatch\n",stderr);
        return -1;
    }
    puts(direct ? "Live full-mix aligned to original" : "Live full-mix and WAV identity verified");
#endif
    unsigned n=time.frames44;
    bytes=n*4u;
    int len=snprintf(manifest,sizeof(manifest),
        "{\"version\":3,\"roles\":[\"vocals\",\"drums\"],\"frames\":%u,"
        "\"sample_rate\":44100,\"channels\":2,\"source_sha256\":\"%s\",\"waveform\":null}\n",n,hex);
    if (len<=0 || (unsigned)len>=sizeof(manifest)) return -1;

    uint8_t pkg[320]="RX3PKG2", pcm[64]="RX3STM1";
    le32(pkg+8,3); le32(pkg+12,64); le32(pkg+16,4); le32(pkg+20,64); le32(pkg+32,n);
    le32(pcm+8,44100); le32(pcm+12,2); le32(pcm+16,2); le32(pcm+20,64); le32(pcm+24,n);
    if (time.advance) {
        le32(pcm+16,3); /* FORMAT_S16_GAIN, undo 6 dB headroom at playback. */
        le32(pcm+32,0x40000000u); /* IEEE 754 2.0f */
    }
    FILE *f=fopen("stems.part","wbx");
    if (!f) return -1;
    unsigned offset=sizeof(pkg);
    ok=put(f,pkg,sizeof(pkg),NULL,NULL);
    for (unsigned r=0; r<2 && ok; r++) {
        uint32_t crc=0;
        ok=put(f,pcm,64,NULL,&crc) &&
            convert(r ? "capture/drums.pcm" : "capture/vocal.pcm",time,f,NULL,&crc);
        entry(pkg+64+r*64,1,2u<<r,offset,bytes+64,crc,r ? "drums" : "vocals");
        offset+=bytes+64;
    }
    entry(pkg+192,2,0,offset,0,0,"waveform");
    uint32_t crc=0;
    ok=ok && put(f,manifest,(unsigned)len,NULL,&crc);
    entry(pkg+256,3,0,offset,(unsigned)len,crc,"manifest");
    le32(pkg+24,offset+(unsigned)len);
    ok=ok && !fseek(f,0,SEEK_SET) && put(f,pkg,sizeof(pkg),NULL,NULL);
    if (!finish(f,ok)) return -1;
#ifdef OC_LIVE
    if (!oc_live_current()) return -1;
    printf("Live package ready: %u frames at 44.1 kHz\n",n);
#else
    printf("Pair ready: %u frames at 44.1 kHz\n",n);
#endif
    return 0;
}
