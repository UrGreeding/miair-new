# 两段式构建（fork 精简版）：
#   第一段 build：装编译工具，编一个「只带 miair 和 shairport-sync 用得到的功能」的 ffmpeg（动态库），
#                再用它编 shairport-sync，都装进 /out/usr/local；Python 依赖装进 /opt/venv。
#   第二段：干净的 python:3.12-slim，只拷这两样进来，加上 avahi / dbus 和几个运行库，不带任何编译工具。
# 以前编译工具和 Debian 全家桶 ffmpeg 都留在镜像里，解压后 1GB+（系统库目录一个就 566MB）。
#
# shairport-sync：stdout 后端（发行版包不一定带）+ 型号补丁（AirPlay 广播的型号从 SHAIRPORT_MODEL 取，
# 上游写死 "ShairportSync"）+ avahi 与 tinysvcmdns 两个 mDNS 后端（容器里 avahi 起不来时自动退回内置）。
# 它解码 AirPlay 的 ALAC / AAC 离不开 ffmpeg 的库（不用 ffmpeg 只剩两个已弃用的旧解码器）。
#
# ffmpeg 只开 miair 用到的：读各种音频（DLNA 投来的 mp3 / aac / flac / ogg / opus / wav / wma / ape …，
# 以及 mp4 / flv / mkv / ts / m3u8 视频里的声音，-vn 不解视频）、http(s) 拉流、编 mp3（libmp3lame）、
# 出 PCM（s16le / wav）、lavfi 的 sine 测试音、-ss 跳转。没有 ffprobe：encoder.py 会退回解析 `ffmpeg -i`。
# 要加格式就在下面 --enable-decoder / --enable-demuxer 里加。

ARG FFMPEG_VERSION=n7.1.1
ARG SHAIRPORT_REF=master

FROM python:3.12-slim AS build
ARG FFMPEG_VERSION
ARG SHAIRPORT_REF
RUN apt-get update && apt-get install -y --no-install-recommends \
        git ca-certificates build-essential pkg-config autoconf automake libtool \
        zlib1g-dev libmp3lame-dev libssl-dev libavahi-client-dev libsoxr-dev libpopt-dev libconfig-dev \
    && rm -rf /var/lib/apt/lists/*

RUN git clone --depth 1 --branch "$FFMPEG_VERSION" https://github.com/FFmpeg/FFmpeg.git /src/ffmpeg \
    && cd /src/ffmpeg \
    && ./configure --prefix=/usr/local --enable-shared --disable-static \
        --enable-version3 --enable-openssl --enable-libmp3lame --enable-zlib \
        --disable-autodetect --enable-pthreads \
        --disable-everything --disable-programs --enable-ffmpeg \
        --disable-doc --disable-debug --disable-postproc --disable-swscale \
        --enable-protocol=file,pipe,http,https,tls,tcp,httpproxy,hls,crypto,data \
        --enable-demuxer=aac,mp3,flac,ogg,wav,mov,matroska,flv,mpegts,hls,ape,asf,aiff,w64,wv,ac3,eac3,dts,amr,pcm_s16le,data \
        --enable-decoder=aac,aac_latm,alac,mp1,mp1float,mp2,mp2float,mp3,mp3float,flac,vorbis,opus,wavpack,ape,wmav1,wmav2,wmapro,ac3,eac3,dca,amrnb,amrwb,pcm_s16le,pcm_s16be,pcm_s24le,pcm_s24be,pcm_s32le,pcm_s32be,pcm_f32le,pcm_f32be,pcm_u8,pcm_alaw,pcm_mulaw \
        --enable-parser=aac,aac_latm,mpegaudio,flac,opus,vorbis,ac3,dca \
        --enable-encoder=libmp3lame,pcm_s16le \
        --enable-muxer=mp3,pcm_s16le,wav,null \
        --enable-indev=lavfi \
        --enable-filter=abuffer,abuffersink,aformat,anull,aresample,atrim,sine,anullsrc,volume \
        --enable-swresample \
    && make -j"$(nproc)" \
    && make install DESTDIR=/out \
    && make install && ldconfig \
    && rm -rf /src/ffmpeg

RUN git clone --depth 1 --branch "$SHAIRPORT_REF" https://github.com/mikebrady/shairport-sync.git /src/sps \
    && cd /src/sps \
    && sed -i 's|config.model = x\?strdup("ShairportSync");|config.model = strdup(getenv("SHAIRPORT_MODEL") ? getenv("SHAIRPORT_MODEL") : "ShairportSync");|' shairport.c \
    && grep -q 'SHAIRPORT_MODEL' shairport.c \
    && autoreconf -fi \
    && ./configure --prefix=/usr/local --with-stdout --with-avahi --with-tinysvcmdns --with-ssl=openssl --with-soxr --with-ffmpeg \
    && make -j"$(nproc)" \
    && install -D -m 755 shairport-sync /out/usr/local/bin/shairport-sync \
    && rm -rf /src/sps /out/usr/local/include /out/usr/local/lib/pkgconfig /out/usr/local/share \
    && strip --strip-unneeded /out/usr/local/bin/* /out/usr/local/lib/*.so.*

# Python 依赖装进独立目录，运行段不带 pip / setuptools
COPY requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt \
    && /opt/venv/bin/pip uninstall -y pip setuptools \
    && find /opt/venv -name '__pycache__' -prune -exec rm -rf {} + \
    && find /opt/venv -name '*.pyi' -delete


FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/backend \
    PATH=/opt/venv/bin:$PATH \
    TZ=Asia/Shanghai

# 只装运行要的：avahi / dbus（AirPlay 广播）、lame / soxr / popt / config / avahi-client（ffmpeg 与 shairport 的运行库）
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates tzdata dbus avahi-daemon \
        libmp3lame0 libsoxr0 libpopt0 libconfig11 libavahi-client3 \
    && rm -rf /var/lib/apt/lists/* /usr/share/doc /usr/share/man /usr/share/locale
# 系统 Python 自带的 pip 也用不到（依赖在 /opt/venv）
RUN python -m pip uninstall -y pip setuptools wheel; true

COPY --from=build /out/usr/local/ /usr/local/
COPY --from=build /opt/venv /opt/venv
# 编出来的东西缺库就让构建直接失败，免得到运行时才发现；顺便验一下 ffmpeg 能出测试音、能解回来
RUN ldconfig \
    && ! ldd /usr/local/bin/ffmpeg /usr/local/bin/shairport-sync | grep 'not found' \
    && ffmpeg -hide_banner -loglevel error -f lavfi -i sine=frequency=440:duration=1:sample_rate=44100 \
        -ac 2 -c:a libmp3lame -b:a 160k -f mp3 /tmp/t.mp3 \
    && { ffmpeg -hide_banner -loglevel debug -i /tmp/t.mp3 -vn -f s16le -ar 44100 -ac 2 - > /tmp/t.raw 2>/tmp/dbg.txt \
         || { grep -v "^\[.*stream_.*\] *$" /tmp/dbg.txt | tail -60; ffmpeg -hide_banner -muxers 2>&1 | tail -8; ffmpeg -hide_banner -filters 2>&1 | tail -12; exit 1; }; } \
    && ffmpeg -hide_banner -loglevel error -nostdin -f s16le -ar 44100 -ac 2 -i pipe:0 -c:a libmp3lame -b:a 160k \
        -write_xing 0 -id3v2_version 0 -f mp3 pipe:1 < /tmp/t.raw | head -c 4000 | wc -c | grep -qv '^0$' \
    && rm -f /tmp/t.mp3 /tmp/t.raw /tmp/dbg.txt \
    && shairport-sync -V \
    && python -c "import fastapi, aiohttp, uvicorn, uvloop, httptools, miservice, cryptography"

WORKDIR /app
COPY backend ./backend
COPY web ./web
COPY tools ./tools
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh && mkdir -p /data

VOLUME ["/data"]
EXPOSE 8090 8091 8200/udp 8200 1900/udp

# 端口跟着 MIAIR_PORT 走（以前写死 8090，改了端口容器就一直显示 unhealthy）
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
    CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/api/health' % (os.environ.get('MIAIR_PORT') or '8090'), timeout=3).read()" || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["python", "-m", "app.main"]
