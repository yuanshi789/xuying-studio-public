"""将「叙影成章」的胶片书页标志制成网页、书签和应用图标。"""
from io import BytesIO
from pathlib import Path
import subprocess
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / 'ai-fusion-video-web'
BRAND = WEB / 'public' / 'brand'


def main():
    script = '''const { createRequire } = require('node:module');
    const sharp = createRequire(require.resolve('next/package.json'))('sharp');
    sharp('public/brand/xuying.svg', {density: 768}).resize(1024, 1024).png().toBuffer()
      .then(bytes => process.stdout.write(bytes));'''
    raw = subprocess.check_output(['node', '-e', script], cwd=WEB)
    master = Image.open(BytesIO(raw)).convert('RGBA')
    for path, size in [(ROOT / 'assets/logo.png', 512), (BRAND / 'xuying.png', 192),
                       (WEB / 'public/logo.png', 192), (WEB / 'public/aifusionvideo.png', 192)]:
        master.resize((size, size), Image.Resampling.LANCZOS).save(path, optimize=True)
    for dest in [BRAND / 'xuying.ico', WEB / 'public/favicon.ico']:
        master.save(dest, format='ICO', bitmap_format='bmp', sizes=[(16,16), (32,32), (48,48)])
    apple = Image.new('RGB', master.size, '#CB3424')
    apple.paste(master, mask=master.getchannel('A'))
    apple.resize((180, 180), Image.Resampling.LANCZOS).save(WEB / 'app/apple-icon.png')


if __name__ == '__main__':
    main()
