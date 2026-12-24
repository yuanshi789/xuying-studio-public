"""叙影成章本机开发环境。prepare 才下载依赖；start 只使用本机缓存。"""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import runpy
import shutil
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'ai-fusion-video'
STATE = ROOT / 'data/local-dev'
BUILD = STATE / 'build'
PID = STATE / 'backend.pid'
LOG = STATE / 'backend.log'
PROJECT = 'jingmu-local-' + hashlib.sha256(os.fsencode(ROOT)).hexdigest()[:10]
HOST, PORT = '127.0.0.1', 18080
native = runpy.run_path(str(ROOT / 'tools/local-native.py'))
# 两部剧可同时改写；不改变视频提取、集内审校或模型请求的限制。
LOCAL_WORKFLOW_OPTIONS = ['-Doutline.workflow.replacement-concurrency=2']


def middleware_start():
    for name in native['SERVICES']:
        native['start'](name)


def build(online):
    # Maven 在独立的 target 目录编译，源码始终指向本次工作区。
    BUILD.mkdir(exist_ok=True)
    if not (BUILD / 'src').exists():
        (BUILD / 'src').symlink_to(SOURCE / 'src', target_is_directory=True)
    shutil.copyfile(SOURCE / 'pom.xml', BUILD / 'pom.xml')
    mvn = sorted((Path.home() / '.m2/wrapper/dists/apache-maven-3.9.12').glob('*/bin/mvn'))
    if not online and not mvn:
        raise SystemExit('未缓存 Maven Wrapper，请先运行 ./tools/local-dev.sh prepare。')
    cmd = ['bash', './mvnw'] if online else [str(mvn[0]), '-o']
    subprocess.run(cmd + ['-B', '-ntp', '-f', str(BUILD / 'pom.xml'), '-Dmaven.test.skip=true',
                          '-Dmaven.repo.local=' + str(STATE / 'm2'), 'package'], cwd=SOURCE, check=True)


def backend_pid():
    return native['pid']('backend', f'-Djingmu.local={PROJECT} ')


def health():
    connection = http.client.HTTPConnection(HOST, PORT, timeout=2)
    try:
        connection.request('GET', '/api/system/init/status')
        response = connection.getresponse()
        result = json.loads(response.read())
        return response.status == 200 and result['code'] == 0 and isinstance(result['data']['initialized'], bool)
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return False
    finally:
        connection.close()


def backend_stop():
    native['stop']('backend', f'-Djingmu.local={PROJECT} ')


def backend_start():
    if backend_pid():
        if not health():
            raise SystemExit(f'Java 进程存在，但未通过健康检查，请查看 {LOG}。')
        return
    with socket.socket() as sock:
        sock.bind((HOST, PORT))
    jars = sorted((BUILD / 'target').glob('ai-fusion-video-*.jar'))
    if len(jars) != 1:
        raise SystemExit('找不到唯一的本机开发 JAR，请运行 ./tools/local-dev.sh build。')
    folder = STATE / 'secrets'
    # 白名单构造进程环境，不加载仓库 .env、宿主机模型密钥或数据库地址。
    env = {
        'PATH': os.environ['PATH'], 'HOME': str(STATE), 'LANG': 'en_US.UTF-8',
        'SPRING_PROFILES_ACTIVE': 'docker', 'SERVER_ADDRESS': HOST, 'SERVER_PORT': str(PORT),
        'MYSQL_HOST': HOST, 'MYSQL_PORT': '43306', 'MYSQL_DATABASE': 'jingmu_local',
        'MYSQL_USERNAME': 'jingmu_local', 'MYSQL_PASSWORD': (folder / 'mysql-password').read_text().strip(),
        'REDIS_HOST': HOST, 'REDIS_PORT': '46379',
        'REDIS_PASSWORD': (folder / 'redis.conf').read_text().split()[1],
        'CORS_ALLOWED_ORIGIN_PATTERNS': 'http://127.0.0.1:[*],http://localhost:[*]',
        'OUTLINE_MANUAL_REPLACEMENT_ENGINE': 'project-model',
        'OUTLINE_EXTRACTION_ENGINE': 'project-video',
        **runpy.run_path(str(ROOT / 'tools/studio-media.py'))['tools'](),
        'OUTLINE_CODEX_RUNNER_URL': 'http://127.0.0.1:18093',
        'OUTLINE_CODEX_NATIVE_RUNNER_URL': 'http://127.0.0.1:18094',
        'OUTLINE_CODEX_REPLACEMENT_NATIVE_RUNNER_URL': 'http://127.0.0.1:18095',
        'OUTLINE_CODEX_AUTH_TOKEN_FILE': str(folder / 'runner-token'),
        'OUTLINE_ASR_URL': 'http://127.0.0.1:18000', 'OUTLINE_OCR_URL': 'http://127.0.0.1:18000',
    }
    with LOG.open('wb') as output:
        proc = subprocess.Popen(['java', f'-Djingmu.local={PROJECT}', f'-Duser.home={STATE}', *LOCAL_WORKFLOW_OPTIONS,
                                 '-Xmx1024m', '-jar', str(jars[0])], cwd=STATE, env=env,
                                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                start_new_session=True)
    PID.write_text(str(proc.pid))
    for _ in range(100):
        if proc.poll() is not None:
            PID.unlink(missing_ok=True)
            raise SystemExit(f'Java 启动失败，日志：{LOG}')
        if health():
            print(f'叙影成章后端已就绪：http://{HOST}:{PORT}')
            return
        time.sleep(1)
    proc.terminate()
    raise SystemExit(f'本机接口健康检查超时，日志：{LOG}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['prepare', 'build', 'middleware-start', 'start',
                                            'backend-start', 'backend-stop', 'stop', 'status'])
    action = parser.parse_args().command
    os.umask(0o077)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if STATE.resolve() != STATE:
        raise SystemExit('本机数据目录不能是软链接。')
    if action == 'build':
        return build(False)
    if action == 'backend-stop':
        return backend_stop()
    if action == 'prepare':
        runpy.run_path(str(ROOT / 'tools/studio-media.py'))['prepare']()
        native['prepare']()
        build(True)
    elif action in ('start', 'backend-start', 'middleware-start'):
        if action == 'start' and not backend_pid():
            build(False)
        middleware_start()
        if action != 'middleware-start':
            backend_start()
    elif action == 'stop':
        backend_stop()
        for name, (exe, _, _) in native['SERVICES'].items():
            native['stop'](name, str(exe))
    elif action == 'status':
        for name, (exe, _, check) in native['SERVICES'].items():
            print(name, '就绪' if native['pid'](name, str(exe)) and check() else '未就绪')
        print('叙影成章后端:', '就绪' if backend_pid() and health() else '未就绪')


if __name__ == '__main__':
    try:
        main()
    except (OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
