/* SPDX-License-Identifier: MPL-2.0 */
#ifndef OC_DIRECT_H
#define OC_DIRECT_H
#ifdef _WIN32
#include <process.h>
#else
#include <sys/wait.h>
#include <sys/resource.h>
#endif

/* Only parse the single-track file that our own ipod muxer just produced.
 * Do not infer the number of coded packets from presentation duration. */
static int oc_packet_table(FILE *f, unsigned start, unsigned end, unsigned depth, unsigned *count)
{
    static const char boxes[][5] = {"moov", "trak", "mdia", "minf", "stbl", "stsz"};
    uint8_t h[20];
    while (start < end) {
        if (end-start < 8 || fseek(f,(long)start,SEEK_SET) || fread(h,1,8,f)!=8) return 0;
        unsigned n=oc_be32(h);
        if (n<8 || n>end-start) return 0;
        if (!memcmp(h+4,boxes[depth],4)) {
            if (depth<5) {
                if (!oc_packet_table(f,start+8,start+n,depth+1,count)) return 0;
            } else {
                if (*count || n<20 || fread(h+8,1,12,f)!=12 || oc_be32(h+8)) return 0;
                *count=oc_be32(h+16);
                if (!*count || *count>65536u ||
                    n!=20u+(oc_be32(h+12) ? 0u : 4u*(*count))) return 0;
            }
        }
        start+=n;
    }
    return 1;
}

static int oc_direct_digest(const char *path, uint8_t out[32])
{
    FILE *f=fopen(path,"rb");
    if (!f) return 0;
    struct oc_sha s;
    oc_sha_init(&s);
    static uint8_t buf[65536];
    size_t n;
    while ((n=fread(buf,1,sizeof(buf),f))) {
        oc_sha_add(&s,buf,(unsigned)n);
        if (s.bytes>512u*1024u*1024u || (!(s.bytes%1048576u) && !oc_live_current())) {
            fclose(f);
            return 0;
        }
    }
    int ok=s.bytes && !ferror(f);
    oc_sha_end(&s,out);
    return !fclose(f) && ok;
}

static int oc_direct_meta(void)
{
    struct stat raw, encoded;
    if (stat("reference.pcm",&raw) || raw.st_size<4410*4 || raw.st_size%4 ||
        (uint64_t)raw.st_size>OC_MAX_SECONDS*44100u*4u ||
        stat("source.m4a",&encoded) || encoded.st_size<=0 || (uint64_t)encoded.st_size>MAX_SOURCE)
        return input_failure("duration or encoded file size outside limits");
    FILE *f=fopen("source.m4a","rb");
    if (!f) return 0;
    unsigned packets=0, frames=(unsigned)raw.st_size/4u;
    int ok=oc_packet_table(f,0,(unsigned)encoded.st_size,0,&packets);
    if (fclose(f) || !ok || packets!=1u+(frames+1023u)/1024u ||
        ((packets*1024u+587u)/588u)*1280u>OC_MAX_SECONDS*96000u)
        return input_failure("unexpected AAC priming, packet table or duration");
    uint8_t meta[36];
    put32(meta,packets);
    if (!oc_direct_digest("source.m4a",meta+4)) return 0;
    f=fopen("source.info","wbx");
    if (!f) return 0;
    ok=fwrite(meta,1,sizeof(meta),f)==sizeof(meta);
    if (fclose(f) || !ok) return 0;
    printf("USB conversion complete: %u original frames, %u AAC packets\n",frames,packets);
    return 1;
}

/* Decode once. Keep the deck's untrimmed clock, reset container timestamps
 * and make both outputs from the same first audio stream. 721 s is a guard
 * against runaway input: anything over the actual limit is rejected in full. */
static int oc_encode_file(const char *codec, const char *path)
{
    const char *args[]={codec,"-nostdin","-hide_banner","-loglevel","error","-xerror","-n",
        "-protocol_whitelist","file","-format_whitelist","mp3,wav,aiff,flac,mov,mp4,m4a,3gp,3g2,mj2,aac",
        "-filter_threads","1","-threads","1","-flags2","+skip_manual","-i",path,
        "-map","0:a:0","-map_metadata","-1","-map_chapters","-1","-t","721",
        "-af","aresample=44100,asetpts=N/SR/TB","-ac","2","-ar","44100",
        "-threads","1","-c:a","aac","-aac_coder","fast","-b:a","224k","-f","ipod","source.m4a",
        "-map","0:a:0","-map_metadata","-1","-map_chapters","-1","-t","721",
        "-af","aresample=44100,asetpts=N/SR/TB","-ac","2","-ar","44100",
        "-threads","1","-c:a","pcm_s16le","-f","s16le","reference.pcm",NULL};
#ifdef _WIN32
    /* MinGW _spawnv builds a single command line without quoting argv. */
    char filename[2048];
    if (strchr(path,'"') || strlen(path)+3>sizeof(filename)) return 0;
    snprintf(filename,sizeof(filename),"\"%s\"",path);
    for (unsigned i=0;args[i];i++) if (args[i]==path) args[i]=filename;
    args[0]="ffmpeg";
    return _spawnv(_P_WAIT,codec,args)==0;
#else
    pid_t pid=fork();
    if (pid<0) return 0;
    if (!pid) {
        setpriority(PRIO_PROCESS,0,10);
        struct rlimit limit={192u*1024u*1024u,192u*1024u*1024u};
        if (setrlimit(RLIMIT_AS,&limit)) _exit(126);
        execv(codec,(char *const *)args);
        _exit(127);
    }
    int64_t until=millis()+480000;
    int status=0;
    for (;;) {
        pid_t rc=waitpid(pid,&status,WNOHANG);
        if (rc==pid) {
            if (WIFEXITED(status) && !WEXITSTATUS(status)) return 1;
            fprintf(stderr,"USB encoder exit status %d\n",status);
            return 0;
        }
        if (rc<0 && errno!=EINTR) return 0;
        if (millis()>=until || !oc_live_current()) {
            kill(pid,SIGKILL);
            while (waitpid(pid,&status,0)<0 && errno==EINTR) {}
            return 0;
        }
        struct timespec delay={0,150000000};
        nanosleep(&delay,NULL);
    }
#endif
}

static int oc_prepare_direct(void)
{
    const char *codec=getenv("OC_CODEC"), *path=getenv("OC_ORIGINAL");
    if (!codec || !path || !oc_live_current()) return 0;
#ifndef _WIN32
    char *resolved=realpath(path,NULL);
    int valid=resolved && !strcmp(path,resolved) &&
        (!strncmp(path,"/media/usb1/",12) || !strncmp(path,"/media/usb2/",12));
    free(resolved);
    if (!valid) return input_failure("not a local USB track");
#endif
    if (!capacity(192u*1024u*1024u)) return 0;
    uint8_t digest[32];
    char expected[65], actual[65];
    FILE *f=fopen("anchor.sha","rb");
    if (!f) return 0;
    int ok=fread(expected,1,65,f)==64 && !ferror(f);
    if (fclose(f) || !ok || !oc_direct_digest(path,digest)) return 0;
    for (unsigned i=0;i<32;i++) snprintf(actual+2*i,3,"%02x",digest[i]);
    if (memcmp(expected,actual,64)) return input_failure("selected source changed");
    puts("Converting loaded USB track");
    if (!oc_live_current() || !oc_encode_file(codec,path) || !oc_live_current())
        return input_failure("USB conversion failed or superseded");
    return oc_direct_meta();
}
#endif
