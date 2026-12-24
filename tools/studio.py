#!/usr/bin/env python3
"""管理当前工作区的本机应用。启动只使用已构建的文件。"""
import argparse
import fcntl
import http.client
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import time

TOOLS = Path(__file__).resolve().parent
LOCAL = runpy.run_path(str(TOOLS / 'local-dev.py'))
NATIVE = LOCAL['native']
STATE = LOCAL['STATE']
WEB = LOCAL['ROOT'] / 'ai-fusion-video-web'
NEXT = WEB / 'node_modules/next/dist/bin/next'
ENTRY = TOOLS / 'studio-web.cjs'
LOG = STATE / 'studio-web.log'
PID = STATE / 'studio-web.pid'
HOST, PORT = LOCAL['HOST'], 3300
URL = f'http://{HOST}:{PORT}'
MARKER = '--' + LOCAL['PROJECT']


def listeners(port):
    result = subprocess.run(['lsof', '-nP', f'-iTCP:{port}', '-sTCP:LISTEN', '-Fp'],
                            capture_output=True, text=True, timeout=5)
    if result.returncode not in (0, 1) or (result.returncode == 1 and result.stderr):
        raise SystemExit(f'无法核验本机端口 {port}。')
    return {int(line[1:]) for line in result.stdout.splitlines() if line.startswith('p')}


def web_pid():
    return NATIVE['pid']('studio-web', f'{ENTRY} {MARKER}')


def web_ready(pid):
    if not pid or pid not in listeners(PORT):
        return False
    conn = http.client.HTTPConnection(HOST, PORT, timeout=3)
    try:
        conn.request('GET', '/login')
        page = conn.getresponse()
        if page.status != 200 or b'<html' not in page.read():
            return False
        conn.request('GET', '/api/system/init/status')
        response = conn.getresponse()
        result = json.loads(response.read())
        return response.status == 200 and result['code'] == 0 and isinstance(result['data']['initialized'], bool)
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return False
    finally:
        conn.close()


def node_runtime():
    if not NEXT.is_file():
        raise SystemExit('请先在 ai-fusion-video-web/ 安装锁定的前端依赖，见 tools/local-dev.md。')
    bundled = Path.home() / '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node'
    node = Path(shutil.which('node') or bundled)
    if not node.is_file():
        raise SystemExit('未找到 Node.js，请安装 20.9 或更新版本。')
    env = {'PATH': f"{node.parent}:{os.environ['PATH']}", 'HOME': str(Path.home()),
           'LANG': 'en_US.UTF-8', 'STUDIO_LOCAL': '1', 'NODE_ENV': 'production',
           'NEXT_TELEMETRY_DISABLED': '1', 'OUTLINE_BACKEND_URL': f"http://{HOST}:{LOCAL['PORT']}"}
    return str(node), env


def web_start(node, env):
    if not LOCAL['backend_pid']() or not LOCAL['health']():
        raise SystemExit('本机后端未就绪，请执行 ./tools/studio.py start。')
    pid = web_pid()
    if pid:
        if not web_ready(pid):
            raise SystemExit(f'前端进程存在，但页面或接口未就绪，请查看 {LOG}。')
        return
    if listeners(PORT):
        raise SystemExit(f'端口 {PORT} 已被其他进程占用，拒绝接管。')
    with LOG.open('wb') as stream:
        proc = subprocess.Popen([node, str(ENTRY), MARKER], cwd=WEB, env=env,
                                stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                                start_new_session=True)
    try:
        PID.write_text(str(proc.pid))
        deadline = time.monotonic() + 60
        while proc.poll() is None and time.monotonic() < deadline:
            if web_ready(proc.pid) and web_pid() == proc.pid:
                return
            time.sleep(0.5)
        raise SystemExit(f'前端未能启动，请查看 {LOG}。')
    except BaseException:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
        PID.unlink(missing_ok=True)
        raise


def backend(command):
    subprocess.run([sys.executable, str(TOOLS / 'local-dev.py'), command], check=True)


def execute(action):
    if action == 'status':
        backend('status')
        pid = web_pid()
        if web_ready(pid):
            print(f'本机应用已就绪：{URL}')
        elif not pid and listeners(PORT):
            print(f'本机前端未启动，端口 {PORT} 已被其他进程占用。')
        else:
            print('本机前端：未就绪')
    elif action in ('stop', 'web-stop'):
        NATIVE['stop']('studio-web', f'{ENTRY} {MARKER}')
        if action == 'stop':
            if listeners(3301) or listeners(18081):
                backend('backend-stop')
                print('检测到验收端口正在使用，已保留共享的 MySQL 和 Redis。')
            else:
                backend('stop')
    elif action in ('build', 'web-build'):
        if web_pid() or listeners(PORT) or listeners(3301):
            raise SystemExit('请先停止使用此构建目录的前端（3300、3301），再重新构建。')
        node, env = node_runtime()
        if action == 'build':
            if LOCAL['backend_pid']() or listeners(LOCAL['PORT']):
                raise SystemExit('请先执行 ./tools/studio.py stop，再重新构建。')
            os.environ.setdefault('MAVEN_OPTS', '-Xms64m -Xmx512m')
            backend('build')
        subprocess.run([node, str(NEXT), 'build'], cwd=WEB, env=env, check=True)
    else:
        node, env = node_runtime()
        if not (WEB / '.next/BUILD_ID').is_file():
            raise SystemExit('前端尚未构建，请先执行 ./tools/studio.py web-build。')
        if action == 'start':
            # 前端依赖本机数据库和 Redis；只启动现有包，不触发重新构建。
            backend('middleware-start')
            backend('backend-start')
        web_start(node, env)
        print(f'本机应用已就绪：{URL}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['start', 'stop', 'status', 'build', 'web-start', 'web-stop', 'web-build'])
    action = parser.parse_args().action
    os.umask(0o077)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if STATE.resolve() != STATE:
        raise SystemExit('本机数据目录不能是软链接。')
    with (STATE / 'studio.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('另一条本机管理命令仍在执行，请稍后再试。')
        execute(action)


if __name__ == '__main__':
    try:
        main()
    except (OSError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
