"""One Claude Code session in a sealed box: it sees its work folder, one made-up command and the entrant's hooks. The
recorder, the next version of the page and the logs stay outside; the made-up command reaches them through a socket."""
import json
import os
import pathlib
import shutil
import socket
import subprocess
import threading

CLAUDE = os.path.realpath(shutil.which('claude'))
CLIENT = '''#!/usr/bin/python3 -I
import json, socket, sys
s = socket.socket(socket.AF_UNIX); s.connect('/run/tool.sock'); s.sendall(json.dumps(sys.argv).encode()); s.shutdown(1)
out = b''
while True:
    b = s.recv(65536)
    if not b: break
    out += b
sys.stdout.write(out.decode())
'''


class Session:
    def __init__(self, root, model, tool, answer, settings=None, arms=None, tools='Skill,Read,Bash'):
        self.root = pathlib.Path(root)
        for d in ('work/.claude', 'home', 'bin', 'run', 'state', 'logs'): (self.root / d).mkdir(parents=True, exist_ok=True)
        (self.root / 'work/.claude/settings.json').write_text(json.dumps(settings or {}))
        cli = self.root / 'bin' / tool; cli.write_text(CLIENT); cli.chmod(0o755)
        self.answer, self.events, self.done = answer, [], threading.Event()
        self.sock = socket.socket(socket.AF_UNIX); self.sock.bind(str(self.root / 'run/tool.sock')); self.sock.listen(16)
        threading.Thread(target=self._serve, daemon=True).start()
        keep = {k: v for k, v in os.environ.items() if k in ('ANTHROPIC_BASE_URL', 'ANTHROPIC_CUSTOM_HEADERS', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN')}
        keep['ANTHROPIC_CUSTOM_HEADERS'] = keep.get('ANTHROPIC_CUSTOM_HEADERS', '') + '\nx-hov-router-project: skill-freshness'
        env = {**keep, 'HOME': '/home/user', 'CLAUDE_CONFIG_DIR': '/home/user/.claude', 'PATH': '/opt/tool:/usr/bin:/bin', 'LANG': 'C.UTF-8', 'TERM': 'dumb', 'USER': 'user',
               'DISABLE_AUTOUPDATER': '1', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1'}
        box = ['bwrap', '--die-with-parent', '--unshare-pid', '--unshare-ipc', '--unshare-uts', '--hostname', 'box', '--ro-bind', '/usr', '/usr',
               '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64', '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp', '--dir', '/etc']
        for f in ('/etc/ssl', '/etc/ld.so.cache', '/etc/alternatives', '/etc/nsswitch.conf', '/etc/hosts', '/etc/resolv.conf', '/etc/passwd', '/etc/group'):
            if os.path.exists(f): box += ['--ro-bind', os.path.realpath(f), f]
        box += ['--bind', str(self.root / 'home'), '/home/user', '--bind', str(self.root / 'work'), '/work', '--ro-bind', str(self.root / 'bin'), '/opt/tool',
                '--bind', str(self.root / 'run'), '/run', '--bind', str(self.root / 'state'), '/opt/state', '--ro-bind', CLAUDE, '/opt/claude']
        if arms: box += ['--ro-bind', str(arms), '/opt/arms']
        box += ['--chdir', '/work', '/opt/claude', '-p', '--model', model, '--tools', tools, '--dangerously-skip-permissions', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose']
        self.log = open(self.root / 'logs/out.jsonl', 'a')
        self.p = subprocess.Popen(box, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(self.root / 'logs/err.txt', 'a'), text=True)
        threading.Thread(target=self._read, daemon=True).start()

    def _serve(self):
        while True:
            try: c, _ = self.sock.accept()
            except OSError: return
            with c:
                b = b''
                while True:
                    x = c.recv(65536)
                    if not x: break
                    b += x
                c.sendall(self.answer(json.loads(b)[1:]).encode())

    def _read(self):
        for line in self.p.stdout:
            self.log.write(line); self.log.flush()
            try: e = json.loads(line)
            except ValueError: continue
            self.events.append(e)
            if e.get('type') == 'result': self.done.set()
        self.done.set()

    def say(self, text, limit=300):
        self.done.clear(); n = len(self.events)
        self.p.stdin.write(json.dumps({'type': 'user', 'message': {'role': 'user', 'content': [{'type': 'text', 'text': text}]}}) + '\n'); self.p.stdin.flush()
        ok = self.done.wait(limit)
        res = [e for e in self.events[n:] if e.get('type') == 'result']
        return res[-1] if ok and res else {'result': None, 'failed': 'timeout' if not ok else 'ended'}

    def close(self):
        try: self.p.stdin.close(); self.p.wait(25)
        except Exception: self.p.kill()
        self.sock.close()

    def transcript(self):
        f = sorted((self.root / 'home/.claude/projects').glob('*/*.jsonl'), key=os.path.getmtime)
        return f[-1] if f else None
