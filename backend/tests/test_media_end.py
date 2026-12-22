"""测试音 / 直链放完就收尾（真 ffmpeg，假音箱）：python tests/test_media_end.py

以前 play_media() 推完就不管了：会话一直开着、段文件一直能拉，
音箱开着循环播放时一遍遍重播（实测放完 40 分钟后音箱还是「正在播放」）。
覆盖：
  · 放完 + MEDIA_END_GRACE 后给音箱发 stop、会话关掉、段文件拉不到了
  · 暂停着的不收
  · 手动停掉之后不会再发第二次 stop
"""

import asyncio
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import session as session_mod  # noqa: E402
from app.core.fileserver import FileStreamServer  # noqa: E402
from app.core.session import StreamSession  # noqa: E402

OK = True


def check(name, cond, extra=""):
    global OK
    print(("  PASS  " if cond else "  FAIL  ") + name + (f"  [{extra}]" if extra else ""))
    OK = OK and bool(cond)


class FakeXiaomi:
    def __init__(self):
        self.plays: list[str] = []
        self.stops = 0

    async def play(self, device_id, url, api="music"):
        self.plays.append(url)
        return "fake-audio-id"

    async def stop(self, device_id):
        self.stops += 1


def make_tone(path: Path, seconds: float) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", f"sine=frequency=440:duration={seconds}:sample_rate=44100",
                    "-ac", "2", "-c:a", "libmp3lame", "-b:a", "128k", str(path)], check=True)


async def status_of(url: str) -> int:
    async with aiohttp.ClientSession() as http:
        async with http.get(url, timeout=aiohttp.ClientTimeout(total=4)) as r:
            await r.read()
            return r.status


async def main() -> int:
    session_mod.MEDIA_END_GRACE = 1.0  # 测试里少等一点
    tmp = Path("tests/.tmp-media-end")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    src = tmp / "tone.mp3"
    make_tone(src, 2)
    cfg = SimpleNamespace(data_dir=tmp, chunk_seconds=20, first_chunk_seconds=2, mp3_bitrate="128k",
                          pause_silence_sec=0.5, pause_rewind_sec=0.5, pause_native=False,
                          pause_idle_sec=0.8, pause_max_sec=0)
    server = FileStreamServer("127.0.0.1", 0)
    await server.start()
    server.port = server._runner.addresses[0][1]
    base = "http://127.0.0.1:%d" % server.port
    speaker = {"id": "sp1", "name": "测试音箱", "device_id": "dev1", "chunk_seconds": 20, "play_api": "music"}

    # 1. 放完就收
    fake = FakeXiaomi()
    sess = StreamSession(cfg, fake, speaker, server, base)
    info = await sess.play_media(str(src))
    await asyncio.sleep(1.0)  # 推送在后台跑
    check("推给了音箱", len(fake.plays) == 1, str(fake.plays))
    check("放的时候段文件拉得到", await status_of(info["url"]) == 200)
    check("还没放完不收", fake.stops == 0 and not sess._closed, f"stops={fake.stops}")
    await asyncio.sleep(info["duration"] + 2.5)
    check("放完后给音箱发了 stop", fake.stops == 1, f"stops={fake.stops}")
    check("会话关掉了", sess._closed)
    check("段文件拉不到了（音箱循环也重播不了）", await status_of(info["url"]) == 404)

    # 2. 暂停着的不收
    fake2 = FakeXiaomi()
    sess2 = StreamSession(cfg, fake2, speaker, server, base)
    info2 = await sess2.play_media(str(src))
    await asyncio.sleep(0.5)
    await sess2.pusher.pause()
    await asyncio.sleep(info2["duration"] + 2.5)
    check("暂停着不收", fake2.stops == 0 and not sess2._closed, f"stops={fake2.stops}")

    # 3. 手动停掉后，收尾任务不会再发一次 stop
    await sess2.stop(tell_speaker=True)
    await asyncio.sleep(1.5)
    check("手动停只发一次 stop", fake2.stops == 1, f"stops={fake2.stops}")
    check("收尾任务已清掉", sess2._media_task is None)

    await server.stop()
    shutil.rmtree(tmp, ignore_errors=True)
    print("\n" + ("全部通过" if OK else "有失败"))
    return 0 if OK else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
