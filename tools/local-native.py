"""叙影成章开发专用 MySQL / Redis。只在当前工作区安装，端口仅绑定 IPv4 回环地址。"""
from hashlib import sha256
import os
from pathlib import Path
import platform
import secrets
import shutil
import signal
import socket
import subprocess
import time

STATE = Path(__file__).resolve().parents[1] / 'data/local-dev'
MYSQL = STATE / 'mysql-8.0.46-macos15-arm64'
REDIS_SRC = STATE / 'redis-7.4.12'
SECRETS = STATE / 'secrets'
HOST = '127.0.0.1'
ENV = {'PATH': os.environ['PATH'], 'HOME': str(STATE), 'LANG': 'en_US.UTF-8'}


def archive(folder, url, sha):
    path = STATE / (folder.name + '.tar.gz')
    if not path.exists() or sha256(path.read_bytes()).hexdigest() != sha:
        subprocess.run(['curl', '--fail', '--silent', '--show-error', '--location', '--retry', '1',
                        '--max-time', '300', '-o', str(path), f'{url}/{path.name}'], check=True)
    if sha256(path.read_bytes()).hexdigest() != sha:
        raise SystemExit(f'下载的 {path.name} 校验不通过。')
    return path


def prepare():
    if (platform.system(), platform.machine()) != ('Darwin', 'arm64'):
        raise SystemExit('本机安装包适用于 Apple 芯片的 macOS。')
    if not (MYSQL / 'bin/mysqld').is_file():
        tar = archive(MYSQL, 'https://cdn.mysql.com/Downloads/MySQL-8.0',
                      '6ca4a361a45f5019fbf6d500997986b4aaf6f0e30ff9c41179d1e8ecd635f3db')
        subprocess.run(['tar', '-xzf', str(tar), '--exclude=*.a', '--exclude=*/lib/mecab',
                        *[f'{MYSQL.name}/{p}' for p in ['bin/mysql', 'bin/mysqld', 'bin/*.dylib', 'lib', 'share']]],
                       cwd=STATE, check=True)
        tar.unlink()
    if not (STATE / 'redis-server').is_file():
        tar = archive(REDIS_SRC, 'https://download.redis.io/releases',
                      '56588ee1648539556f2b6cf4e873e3734afbbe40fa952fec2fcd6b6d7dae2924')
        subprocess.run(['tar', '-xzf', str(tar)], cwd=STATE, check=True)
        with (STATE / 'build-redis.log').open('wb') as output:
            subprocess.run(['make', '-j4', 'redis-server', 'redis-cli', 'MALLOC=libc', 'BUILD_TLS=no'],
                           cwd=REDIS_SRC, check=True, stdout=output, stderr=subprocess.STDOUT)
        for name in ('redis-cli', 'redis-server'):
            shutil.copy2(REDIS_SRC / 'src' / name, STATE / name)
        tar.unlink()
        shutil.rmtree(REDIS_SRC)


def secret(name):
    return (SECRETS / name).read_text().strip()


def mysql_ready():
    result = subprocess.run([str(MYSQL / 'bin/mysql'), '--no-defaults', '-h', HOST, '-P', '43306',
                             '--connect-timeout=2', '-ujingmu_local', '-N', 'jingmu_local', '-e', 'SELECT 1'],
                            env={**ENV, 'MYSQL_PWD': secret('mysql-password')}, capture_output=True, timeout=4)
    return result.stdout.strip() == b'1' and result.returncode == 0


def redis_ready():
    result = subprocess.run([str(STATE / 'redis-cli'), '-h', HOST, '-p', '46379', 'PING'], capture_output=True,
                            env={**ENV, 'REDISCLI_AUTH': secret('redis.conf').split()[1]}, timeout=4)
    return result.stdout.strip() == b'PONG' and result.returncode == 0


def pid(name, marker):
    path = STATE / f'{name}.pid'
    if not path.exists():
        return None
    pid_text = path.read_text().strip()
    if not pid_text.isdecimal() or int(pid_text) <= 1:
        raise SystemExit(f'{name} PID 文件无效。')
    ps = subprocess.run(['ps', '-ww', '-p', pid_text, '-o', 'stat=,command='], text=True, capture_output=True)
    # A terminated child may briefly still be listed as a zombie, without its original arguments.
    if ps.returncode or not ps.stdout.strip() or ps.stdout.lstrip().startswith('Z'):
        return None
    if marker not in ps.stdout:
        raise SystemExit(f'{name} PID 已被其他程序使用，拒绝接管。')
    return int(pid_text)


def stop(name, marker):
    current = pid(name, marker)
    if current:
        os.kill(current, signal.SIGTERM)
        for _ in range(30):
            # macOS can drop argv before a terminating process actually disappears.
            time.sleep(1)
            if not pid(name, marker):
                break
        else:
            raise SystemExit(f'{name} 尚未正常退出。')
    (STATE / f'{name}.pid').unlink(missing_ok=True)


SERVICES = {'mysql': (MYSQL / 'bin/mysqld', 43306, mysql_ready),
            'redis': (STATE / 'redis-server', 46379, redis_ready)}


def start(name):
    exe, port, check = SERVICES[name]
    if not exe.is_file():
        raise SystemExit(f'缺少 {name}，请先运行 ./tools/local-dev.sh prepare。')
    if pid(name, str(exe)):
        if not check():
            raise SystemExit(f'本机 {name} 尚未就绪。')
        return
    with socket.socket() as sock:
        sock.bind((HOST, port))
    SECRETS.mkdir(mode=0o700, exist_ok=True)
    db = STATE / name
    log = STATE / f'{name}.log'
    with log.open('ab') as stream:
        if name == 'mysql':
            args = [str(exe), '--no-defaults', f'--basedir={MYSQL}', f'--datadir={db}',
                    f'--bind-address={HOST}', f'--port={port}', f'--socket={STATE}/mysql.sock',
                    '--mysqlx=OFF', '--skip-log-bin', '--secure-file-priv=NULL', '--skip-name-resolve',
                    '--innodb-buffer-pool-size=64M', '--innodb-redo-log-capacity=32M',
                    '--default-time-zone=+08:00', '--character-set-server=utf8mb4',
                    '--collation-server=utf8mb4_unicode_ci']
            if not db.exists():
                for filename in ('mysql-root', 'mysql-password'):
                    if not (SECRETS / filename).exists():
                        (SECRETS / filename).write_text(secrets.token_hex(24))
                sql = SECRETS / 'bootstrap.sql'
                sql.write_text(
                    f"ALTER USER 'root'@'localhost' IDENTIFIED BY '{secret('mysql-root')}';\n"
                    "CREATE DATABASE jingmu_local CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n"
                    f"CREATE USER 'jingmu_local'@'127.0.0.1' IDENTIFIED BY '{secret('mysql-password')}';\n"
                    "GRANT ALL PRIVILEGES ON jingmu_local.* TO 'jingmu_local'@'127.0.0.1';\n")
                try:
                    subprocess.run(args + ['--initialize-insecure', f'--init-file={sql}'], cwd=STATE, env=ENV,
                                   stdout=stream, stderr=subprocess.STDOUT, check=True)
                finally:
                    sql.unlink(missing_ok=True)
        else:
            db.mkdir(exist_ok=True)
            conf = SECRETS / 'redis.conf'
            if not conf.exists():
                conf.write_text('requirepass ' + secrets.token_hex(24) + '\n')
            args = [str(exe), str(conf), '--bind', HOST, '--port', str(port), '--dir', str(db),
                    '--set-proc-title', 'no', '--daemonize', 'no']
        proc = subprocess.Popen(args, cwd=STATE, env=ENV, stdin=subprocess.DEVNULL, stdout=stream,
                                stderr=subprocess.STDOUT, start_new_session=True)
    (STATE / f'{name}.pid').write_text(str(proc.pid))
    for _ in range(60):
        if proc.poll() is not None:
            break
        if check():
            print(f'{name}: {HOST}:{port} 已就绪')
            return
        time.sleep(1)
    if proc.poll() is None:
        proc.terminate()
    raise SystemExit(f'{name} 启动失败，日志：{log}')
