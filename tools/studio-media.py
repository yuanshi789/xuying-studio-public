"""本机媒体依赖。只在 prepare 安装固定校验值的 ffprobe；运行时禁止下载。"""
import base64
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import urllib.request

TOOLS = Path(__file__).resolve().parent
BIN = TOOLS.parent / 'data/local-dev/bin'
PROBE = BIN / 'ffprobe'
PROBE_URL = 'https://registry.npmjs.org/@ffprobe-installer/darwin-arm64/-/darwin-arm64-5.0.1.tgz'
PROBE_SHA512 = 'vwNCNjokH8hfkbl6m95zICHwkSzhEvDC3GVBcUp5HX8+4wsX10SP3B+bGur7XUzTIZ4cQpgJmEIAx6TUwRepMg=='


def prepare():
    BIN.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not PROBE.exists() and not shutil.which('ffprobe'):
        with urllib.request.urlopen(PROBE_URL, timeout=40) as response:
            data = response.read(32 * 1024 * 1024)
        if hashlib.sha512(data).digest() != base64.b64decode(PROBE_SHA512):
            raise SystemExit('ffprobe 安装包校验失败。')
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
            source = archive.extractfile('package/ffprobe')
            tmp = PROBE.with_suffix('.part')
            tmp.write_bytes(source.read()); tmp.chmod(0o700); tmp.replace(PROBE)
    for binary in (tools()['VIDEO_COMPOSE_FFMPEG_PATH'], tools()['VIDEO_COMPOSE_FFPROBE_PATH']):
        line = subprocess.check_output([binary, '-version'], text=True, timeout=8).splitlines()[0]
        print(line.split(' Copyright')[0])


def tools():
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        from imageio_ffmpeg import get_ffmpeg_exe
        ffmpeg = get_ffmpeg_exe()
    ffprobe = str(PROBE) if PROBE.is_file() else shutil.which('ffprobe')
    if not ffprobe:
        raise SystemExit('请先运行 python3 tools/studio-media.py prepare。')
    return {'VIDEO_COMPOSE_FFMPEG_PATH':ffmpeg, 'VIDEO_COMPOSE_FFPROBE_PATH':ffprobe,
            'STUDIO_TRANSCRIBE':str(TOOLS/'studio-transcribe.py'), 'STUDIO_PYTHON':sys.executable,
            'STUDIO_MEDIA_HOME':str(Path.home()), 'STUDIO_PYTHON_PATH':os.pathsep.join(p for p in sys.path if p.endswith('site-packages'))}


if __name__ == '__main__' and sys.argv[1:] == ['prepare']:
    prepare()
