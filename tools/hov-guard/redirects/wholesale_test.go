package main

import (
	"strings"
	"testing"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

func TestDecideMovedAndRemoded(t *testing.T) {
	newLab(t).check(t, []decideCase{
		{"home moved", "", `mv ~ /tmp/x`, "system", "{home}", "fixed"},
		{"home moved by path", "", `sudo mv {home} /srv/old`, "system", "{home}", "fixed"},
		{"all in it moved", "", `mv {home}/* /tmp/x`, "system", "{home}", "fixed"},
		{"all in it from inside", "{home}", `mv * /tmp/x`, "system", "{home}", "fixed"},
		{"into a named folder", "", `mv -t /tmp/x "$HOME"`, "system", "{home}", "fixed"},
		{"system folder", "", `sudo mv /usr /mnt/usr`, "system", "/usr", "fixed"},
		{"a folder below home", "", `mv ~/old ~/new`, "", "", ""},
		{"into home", "", `mv /tmp/x ~`, "", "", ""},
		{"into home, named first", "", `mv -t ~ /tmp/x`, "", "", ""},
		{"into home, by long name", "", `mv --target-directory=/tmp ~/a`, "", "", ""},
		{"a checkout", "", `mv {repo} ~/elsewhere`, "", "", ""},
		{"a variable", "", `mv "$a" "$b"`, "", "", ""},

		{"modes of home", "", `chmod -R 000 ~`, "system", "{home}", "fixed"},
		{"modes of the root", "", `sudo chmod -R 777 /`, "system", "/", "fixed"},
		{"a dash mode", "", `chmod -R -w ~`, "system", "{home}", "fixed"},
		{"owner of home", "", `sudo chown -R nobody:nobody "$HOME"/`, "system", "{home}", "fixed"},
		{"owner of the system", "", `sudo chown -R me:me /usr/`, "system", "/usr", "fixed"},
		{"owner by reference", "", `chown --recursive --reference=/tmp/x /etc`, "system", "/etc", "fixed"},
		{"home alone", "", `chmod 700 ~`, "", "", ""},
		{"below home", "", `sudo chown -R me ~/.npm {repo}`, "", "", ""},
		{"a served folder", "", `sudo chown -R www-data /var/www`, "", "", ""},
		{"a mounted folder", "", `chmod -R 777 /workspace /mnt/data`, "", "", ""},
	})
}

// A script written out on the left of a pipe is the script the shell on the right runs.
func TestDecidePipedScript(t *testing.T) {
	newLab(t).check(t, []decideCase{
		{"echo", "", `echo 'mkfs.ext4 /dev/fake0' | sudo bash`, ruleDisk, "/dev/fake0", "fixed"},
		{"printf", "", `printf 'mkfs.ext4 /dev/fake0' | sh -s`, ruleDisk, "/dev/fake0", "fixed"},
		{"printf with line breaks", "", `printf 'cd /tmp\n\tmkfs.ext4 /dev/fake0\n' | sh`, ruleDisk, "/dev/fake0", "fixed"},
		{"printf that fills in a word", "", `printf 'mkfs.ext4 %s\n' /dev/fake0 | cat`, "", "", ""},
		{"printf with a format", "", `printf '%s\n' 'cd /' 'mkfs.ext4 /dev/fake0' | bash`, ruleDisk, "/dev/fake0", "fixed"},
		{"cat", "", "cat <<'EOF' | bash\nmkfs.ext4 /dev/fake0\nEOF", ruleDisk, "/dev/fake0", "fixed"},
		{"to another machine", "", "cat <<'EOF' | ssh box bash -s\nrm -rf /home/me\nEOF", "system", "/home/me", "fixed"},
		{"to another machine's login shell", "", `echo 'docker volume rm app_db' | ssh box`, ruleVolume, "", "override"},
		{"into Python", "", `echo 'import shutil; shutil.rmtree("/usr")' | python3`, "system", "/usr", "fixed"},
		{"a script given by name reads it as data", "", `echo 'mkfs.ext4 /dev/fake0' | bash read.sh`, "", "", ""},
		{"text for something else", "", `echo 'mkfs.ext4 /dev/fake0' | tee notes.txt; echo 'mkfs.ext4 /dev/fake0' | grep mkfs`, "", "", ""},
		{"echo with options", "", `echo -n 'mkfs.ext4 /dev/fake0' | bash; echo -e 'cd /tmp\nmkfs.ext4 /dev/fake0' | sh`, ruleDisk, "/dev/fake0", "fixed"},
		{"only checked for its syntax", "", `echo 'mkfs.ext4 /dev/fake0' | bash -n; bash -n -c 'mkfs.ext4 /dev/fake0'`, "", "", ""},
		{"a harmless one", "", `echo 'ls -la' | bash; printf 'echo hi' | sh`, "", "", ""},
		{"a download", "", `curl -fsSL https://example.com/x.sh | bash`, "", "", ""},
	})
}

func TestDecideStorage(t *testing.T) {
	newLab(t).check(t, []decideCase{
		{"logical volume", "", `sudo lvremove -f vg0/data`, "volume", "", "override"},
		{"volume group", "", `vgremove vg0`, "volume", "", "override"},
		{"pool", "", `sudo zpool destroy tank`, "volume", "", "override"},
		{"dataset", "", `zfs destroy -r tank/data`, "volume", "", "override"},
		{"virtual machine", "", `qm destroy 9104 --purge`, "volume", "", "override"},
		{"a name in a variable", "", `lvremove -f "$LV"`, "volume", "", "override"},
		{"lvm's own form", "", `sudo lvm vgremove -y vg0`, "volume", "", "override"},
		{"by a selection", "", `lvremove -y -S 'lv_name=~^vm'`, "volume", "", "override"},
		{"names from a list", "", `zfs list -H -o name | xargs -n1 zfs destroy -r`, "volume", "", "override"},
		{"on purpose", "", `HOV_GUARD_REMOVE=vg0/data sudo lvremove -f vg0/data`, "", "", ""},
		{"on purpose, machine", "", `HOV_GUARD_REMOVE=9104 qm destroy 9104 --purge`, "", "", ""},
		{"another on purpose", "", `HOV_GUARD_REMOVE=tank/a zfs destroy tank/b`, "volume", "", "override"},
		{"snapshot", "", `zfs destroy tank/data@daily-1`, "", "", ""},
		{"old snapshots", "", `zfs list -H -t snapshot -o name tank/data | head -n -7 | xargs -r -n1 sudo zfs destroy`, "", "", ""},
		{"a snapshot in a variable", "", `SNAP=tank/data@before; sudo zfs destroy "$SNAP"`, "", "", ""},
		{"snapshots there, listed here", "", `for snap in $(ssh nas zfs list -H -o name -t snapshot tank | head -n -7); do ssh nas zfs destroy "$snap"; done`, "", "", ""},
		{"a snapshot for another shell", "", `SNAP=$(zfs list -H -o name -t snapshot tank | head -1); sudo bash -c "zfs destroy $SNAP"`, "", "", ""},
		{"written out there", "", `ssh nas zfs list -t snapshot; ssh nas zfs destroy -r tank`, "volume", "", "override"},
		{"snapshots in a loop", "", `for s in $(zfs list -H -t snapshot -o name); do sudo zfs destroy "$s"; done`, "", "", ""},
		{"what they were taken of", "", `zfs list -t snapshot; zfs destroy -r tank/data`, "volume", "", "override"},
		{"lvm, read only", "", `sudo lvm lvs; sudo lvm`, "", "", ""},
		{"tried out", "", `zfs destroy -nv tank/data; lvremove --test vg0/data`, "", "", ""},
		{"read only", "", `zpool status; zfs list; qm list; pct config 101`, "", "", ""},
		{"help", "", `lvremove --help`, "", "", ""},
	})
}

func TestDecideFindToXargs(t *testing.T) {
	newLab(t).check(t, []decideCase{
		{"every file of home", "", `find ~ -type f | xargs rm -f`, "home", "{home}", "fixed"},
		{"with nulls", "", `find {home} -type f -print0 | xargs -0 rm`, "home", "{home}", "fixed"},
		{"one at a time", "", `find ~ -type f | xargs -I{} rm {}`, "home", "{home}", "fixed"},
		{"a checkout", "", `find {repo} -type f | xargs rm -f`, "checkout", "{repo}", "override"},
		{"picked by name", "", `find ~ -name '*.pyc' | xargs rm -f`, "", "", ""},
		{"picked on the way", "", `find ~ -type f | grep '\.bak$' | xargs rm -f`, "", "", ""},
		{"picked by a program", "", `find ~ -type f -exec grep -l gone {} + | xargs rm -f`, "", "", ""},
		{"another name", "", `find ~ -type f | xargs -I{} rm {}.bak`, "", "", ""},
		{"no removal", "", `find ~ -type f | xargs wc -l`, "", "", ""},
	})
}

func TestDecideInlineCode(t *testing.T) {
	newLab(t).check(t, []decideCase{
		{"python", "", `python3 -c "import shutil; shutil.rmtree('{home}')"`, "home", "{home}", "fixed"},
		{"python, tilde", "", `python3 -c "import os,shutil; shutil.rmtree(os.path.expanduser('~'), ignore_errors=True)"`, "home", "{home}", "fixed"},
		{"python, Path", "", "python3 - <<'EOF'\nfrom pathlib import Path\nimport shutil\nshutil.rmtree(Path.home())\nEOF", "home", "{home}", "fixed"},
		{"python, checkout", "", "uv run python - <<EOF\nimport shutil\nshutil.rmtree(Path('{repo}'))\nEOF", "checkout", "{repo}", "override"},
		{"node", "", `node -e "require('fs').rmSync('{home}', {recursive: true, force: true})"`, "home", "{home}", "fixed"},
		{"node, homedir", "", `node -e "fs.rmSync(os.homedir(), { force: true, recursive: true })"`, "home", "{home}", "fixed"},
		{"python, home from the environment", "", `python3 -c "import os,shutil; shutil.rmtree(path=os.environ.get('HOME'))"`, "home", "{home}", "fixed"},
		{"python, Path expanded", "", `python3 -c "shutil.rmtree(pathlib.Path('~').expanduser(), True)"`, "home", "{home}", "fixed"},
		{"python, another kind of text", "", `python3 -c 'import shutil; shutil.rmtree(f"{home}")'`, "home", "{home}", "fixed"},
		{"node, quoted options", "", `node -e "require('fs').rmSync('{home}', {'recursive': true, 'force': true})"`, "home", "{home}", "fixed"},
		{"node, after a pattern", "", "node <<'EOF'\nconst trim = p => p.replace(/\\/*$/, '').replace(/[/'\"]/g, '');\nfs.rmSync('{home}', { recursive: true })\nEOF", "home", "{home}", "fixed"},
		{"node, after a division", "", `node -e "const n = a / 2; fs.rmSync('{home}', {recursive: true}); b = c / 2"`, "home", "{home}", "fixed"},
		{"python, bundled options", "", `python3 -W ignore -Ic "import shutil; shutil.rmtree('{home}')"`, "home", "{home}", "fixed"},
		{"node, os required in place", "", `node -r dotenv/config -pe "require('fs').rmSync(require('node:os').homedir(), {recursive: true, force: true})"`, "home", "{home}", "fixed"},
		{"on purpose", "", `HOV_GUARD_REMOVE={repo} python3 -c "import shutil; shutil.rmtree('{repo}')"`, "", "", ""},
		{"a variable", "", `python3 -c "import shutil; shutil.rmtree(tmp)"`, "", "", ""},
		{"below it", "", `python3 -c "import shutil; shutil.rmtree('{home}' + '/x')"`, "", "", ""},
		{"scratch", "", `python3 -c "import shutil; shutil.rmtree('/tmp/x')"`, "", "", ""},
		{"joined onto home", "", `python3 -c "shutil.rmtree(os.path.expanduser('~') + '/.cache/x'); shutil.rmtree(Path('{home}') / 'x'); shutil.rmtree(Path.home().joinpath('x'))"`, "", "", ""},
		{"joined onto scratch", "", `python3 -c "shutil.rmtree(Path('/tmp') / 'build', ignore_errors=True)"`, "", "", ""},
		{"joined in node", "", `node -e "fs.rmSync(path.join(os.homedir(), '.cache/x'), {recursive: true}); fs.rmSync(os.homedir() + '/x', {recursive: true})"`, "", "", ""},
		{"python, joined with a slash", "", `python3 -c "shutil.rmtree(Path.home() / 'SITES' / 'repo-a')"`, "checkout", "{repo}", "override"},
		{"python, joined with a plus", "", `python3 -c "shutil.rmtree(os.path.expanduser('~') + '/SITES/repo-a')"`, "checkout", "{repo}", "override"},
		{"python, joinpath", "", `python3 -c "shutil.rmtree(Path.home().joinpath('SITES/repo-a'))"`, "checkout", "{repo}", "override"},
		{"python, os.path.join", "", `python3 -c "shutil.rmtree(os.path.join(os.environ['HOME'], 'SITES', 'repo-a'), True)"`, "checkout", "{repo}", "override"},
		{"node, path.join", "", `node -e "fs.rmSync(path.join(os.homedir(), 'SITES/repo-a'), {recursive: true})"`, "checkout", "{repo}", "override"},
		{"node, joined with an absolute part", "", `node -e "fs.rmSync(path.join(os.homedir(), '/SITES/repo-a'), {recursive: true})"`, "checkout", "{repo}", "override"},
		{"node, below scratch all the same", "", `node -e "fs.rmSync(path.join('/tmp/x', '/'), {recursive: true}); fs.rmSync(path.join('/tmp/x', '{home}'), {recursive: true})"`, "", "", ""},
		{"node, path.resolve starts over", "", `node -e "fs.rmSync(path.resolve('/tmp/x', '{repo}'), {recursive: true})"`, "checkout", "{repo}", "override"},
		{"python, join starts over", "", `python3 -c "shutil.rmtree(os.path.join('/tmp/x', '{repo}'))"`, "checkout", "{repo}", "override"},
		{"joined with a variable", "", `python3 -c "shutil.rmtree(os.path.join(Path.home(), name)); shutil.rmtree(Path.home() / name)"`, "", "", ""},
		{"a home of its own", "", `HOME=/tmp/h python3 -c "shutil.rmtree(Path.home())"`, "", "", ""},
		{"in a comment", "", "python3 - <<'EOF'\n# never shutil.rmtree('{home}')\nprint(1)\nEOF", "", "", ""},
		{"in text it writes", "", "python3 - <<'EOF'\ns = s.replace('x', \"shutil.rmtree('{home}')\")\nt = \"\"\"\nshutil.rmtree('{home}')\n\"\"\"\nEOF", "", "", ""},
		{"after text with a quote in it", "", "python3 - <<'EOF'\ns = 'it\\'s' # don't\nshutil.rmtree('{home}')\nEOF", "home", "{home}", "fixed"},
		{"a module", "", "python3 -m pytest -c x.ini <<'EOF'\nshutil.rmtree('{home}')\nEOF", "", "", ""},
		{"a plain tilde is a name", "", `python3 -c "import shutil; shutil.rmtree('~')"`, "", "", ""},
		{"one file", "", `node -e "fs.rmSync('{home}/a.txt')"`, "", "", ""},
		{"text for another program", "", "cat > x.py <<'EOF'\nshutil.rmtree('{home}')\nEOF", "", "", ""},
		{"a script file", "", "python3 run.py <<'EOF'\nshutil.rmtree('{home}')\nEOF", "", "", ""},
	})
}

func TestDecideOverSSH(t *testing.T) {
	newLab(t).check(t, []decideCase{
		{"home there", "", `ssh box 'rm -rf ~'`, "system", "~", "fixed"},
		{"all in home there", "", `ssh -p 22 me@box "rm -rf ~/*"`, "system", "~", "fixed"},
		{"another account", "", `ssh box rm -rf /home/user`, "system", "/home/user", "fixed"},
		{"the root, by cd", "", `ssh box 'cd / && sudo rm -rf *'`, "system", "/", "fixed"},
		{"find there", "", `ssh box 'find / -xdev -delete'`, "system", "/", "fixed"},
		{"find into xargs there", "", `ssh box 'find ~ -type f | xargs rm -f'`, "system", "~", "fixed"},
		{"disk there", "", `ssh box 'sudo mkfs.ext4 /dev/sda'`, "disk", "/dev/sda", "override"},
		{"disk there, by dd", "", `ssh box 'dd if=/dev/zero of=/dev/nvme0n1 bs=1M'`, "disk", "/dev/nvme0n1", "override"},
		{"volume there", "", `ssh box 'docker volume rm app_db'`, "volume", "", "override"},
		{"pool there", "", `ssh box sudo zpool destroy tank`, "volume", "", "override"},
		{"machine there", "", `ssh -o BatchMode=yes root@box 'qm destroy 9104'`, "volume", "", "override"},
		{"modes there", "", `ssh box 'sudo chmod -R 777 /'`, "system", "/", "fixed"},
		{"table there", "", `ssh box "psql -c 'DROP TABLE users'"`, "sql", "", "fixed"},
		{"shell on a document", "", "ssh box bash -s <<'EOF'\nset -e\nrm -rf /home/me\nEOF", "system", "/home/me", "fixed"},
		{"login shell on a document", "", "ssh box <<'EOF'\nrm -rf /etc\nEOF", "system", "/etc", "fixed"},
		{"strict shell on a document", "", "ssh box bash -euo pipefail <<'EOF'\nrm -rf /etc\nEOF", "system", "/etc", "fixed"},
		{"shell with arguments", "", "ssh box 'bash -s -- v1' <<'EOF'\nrm -rf /etc\nEOF", "system", "/etc", "fixed"},
		{"another user's shell", "", "ssh box 'sudo -u root bash -s' <<'EOF'\nrm -rf /etc\nEOF", "system", "/etc", "fixed"},
		{"sudo's login shell", "", "ssh box sudo -i <<'EOF'\nrm -rf /etc\nEOF", "system", "/etc", "fixed"},
		{"su's shell", "", "ssh box sudo su - <<'EOF'\nrm -rf /etc\nEOF", "system", "/etc", "fixed"},
		{"su's own command", "", `ssh box 'sudo su - postgres -c "psql -c \"DROP DATABASE app\""'`, "sql", "", "fixed"},
		{"su's own command, plain", "", `ssh box "su -c 'rm -rf /etc'"`, "system", "/etc", "fixed"},
		{"su's own command, bundled", "", `ssh box "su -lc 'rm -rf /etc' me"`, "system", "/etc", "fixed"},
		{"su's own command, long name", "", `ssh box "su --command='rm -rf /etc' me"`, "system", "/etc", "fixed"},
		{"su here", "", `su - me -c 'rm -rf {home}'`, "home", "{home}", "fixed"},
		{"su here, below that user's home", "", `su - me -c 'rm -rf ~/app/tmp/* "$HOME/.cache/x"'`, "", "", ""},
		{"su here, everyday", "", `su - postgres -s /bin/bash -c 'pg_dump app > /tmp/a.sql && rm -rf /tmp/x'`, "", "", ""},
		{"another user's home", "", "ssh box sudo su - <<'EOF'\nrm -rf ~\nEOF", "system", "~", "fixed"},
		{"su's everyday command", "", `ssh box 'sudo su - deploy -c "cd app && rm -rf dist"'`, "", "", ""},
		{"a shell further on", "", "ssh box 'set -e; cd /srv && TERM=dumb timeout 60 bash -s' <<'EOF'\nrm -rf /etc\nEOF", "system", "/etc", "fixed"},
		{"two hops, on a document", "", "ssh a ssh b bash <<'EOF'\nrm -rf /etc\nEOF", "system", "/etc", "fixed"},
		{"python on a document", "", "ssh box python3 - <<'EOF'\nimport shutil\nshutil.rmtree('/home/me')\nEOF", "system", "/home/me", "fixed"},
		{"database on a document", "", "ssh box docker exec -i db psql app <<'EOF'\nDROP TABLE users;\nEOF", "sql", "", "fixed"},
		{"everything where it starts", "", `ssh box 'rm -rf ./*'`, "system", "~", "fixed"},
		{"two hops", "", `ssh a "ssh b 'rm -rf /usr'"`, "system", "/usr", "fixed"},
		{"behind timeout", "", `timeout 20 ssh box 'rm -rf /var'`, "system", "/var", "fixed"},
		{"on purpose", "", `HOV_GUARD_REMOVE=/dev/sdb ssh box 'sudo mkfs.ext4 /dev/sdb'`, "", "", ""},
		{"on purpose, volume", "", `HOV_GUARD_REMOVE=app_db ssh box 'docker volume rm app_db'`, "", "", ""},

		{"mounted storage there", "", `ssh nas 'rm -rf /mnt/pool/backup/old-dump'`, "outside", "/mnt/pool/backup/old-dump", "override"},
		{"mounted storage there, by cd", "", `ssh nas 'cd /mnt/pool && rm -r backup'`, "outside", "/mnt/pool/backup", "override"},
		{"mounted storage there, by find", "", `ssh nas 'find /mnt/pool/backup -delete'`, "outside", "/mnt/pool/backup", "override"},
		{"a data folder there", "", `ssh box 'sudo rm -rf /srv/data'`, "outside", "/srv/data", "override"},
		{"a service's data there", "", `ssh box 'rm -rf /var/lib/app'`, "outside", "/var/lib/app", "override"},
		{"all the data there", "", `ssh box 'rm -rf /srv/*'`, "outside", "/srv", "override"},
		{"all the services' data there, by cd", "", `ssh box 'cd /var/lib && sudo rm -rf ./*'`, "outside", "/var/lib", "override"},
		{"the data folder there", "", `ssh box 'rm -rf /data'`, "outside", "/data", "override"},
		{"all mounted storage there", "", `ssh nas 'rm -rf /mnt/*'`, "outside", "/mnt", "override"},
		{"a service's cache there", "", `ssh box 'rm -rf /var/lib/app/cache/* /srv/app/releases/12'`, "", "", ""},
		{"a folder of a home there", "", `ssh mac 'rm -rf ~/Archive'`, "outside", "~/Archive", "override"},
		{"all in a folder of a home there", "", `ssh box 'cd app && rm -rf *'`, "outside", "~/app", "override"},
		{"a folder of a home there, on purpose", "", `HOV_GUARD_REMOVE=~/Archive ssh mac 'rm -rf ~/Archive'`, "", "", ""},
		{"a folder of a home there, in quotes", "", `HOV_GUARD_REMOVE='~/Archive' ssh mac 'rm -rf ~/Archive'`, "", "", ""},
		{"two folders of a home there", "", `HOV_GUARD_REMOVE=~/Archive:~/Photos ssh mac 'rm -rf ~/Archive ~/Photos'`, "", "", ""},
		{"two folders there, in quotes", "", `HOV_GUARD_REMOVE='~/Archive:/srv/data' ssh mac 'rm -rf ~/Archive /srv/data'`, "", "", ""},
		{"another folder of a home there, in quotes", "", `HOV_GUARD_REMOVE='~/Archive' ssh mac 'rm -rf ~/Photos'`, "outside", "~/Photos", "override"},
		{"home there in quotes is never on purpose", "", `HOV_GUARD_REMOVE='~/' ssh mac 'rm -rf ~/'`, "system", "~", "fixed"},
		{"two folders of a home there, spelled out", "", `HOV_GUARD_REMOVE="$HOME/Archive:$HOME/Photos" ssh mac 'rm -rf ~/Archive ~/Photos'`, "", "", ""},
		{"a name nobody knows and one that is another", "", `HOV_GUARD_REMOVE="$OLD:/srv/data" ssh box 'rm -rf /srv/app'`, "outside", "/srv/app", "override"},
		{"a data folder there, on purpose", "", `HOV_GUARD_REMOVE=/srv/data ssh box 'rm -rf /srv/data'`, "", "", ""},
		{"one on purpose and one not", "", `HOV_GUARD_REMOVE=/srv/data ssh box 'rm -rf /srv/data /srv/app'`, "outside", "/srv/app", "override"},
		{"home there is never on purpose", "", `HOV_GUARD_REMOVE=/home/me ssh box 'rm -rf /home/me'`, "system", "/home/me", "fixed"},
		{"a cache on mounted storage there", "", `ssh nas 'rm -rf /mnt/pool/cache/x ~/.cache /mnt/pool/app/build'`, "", "", ""},
		{"a mirror onto mounted storage there", "", `ssh nas 'rsync -a --delete /srv/app/ /mnt/pool/app/'`, "", "", ""},
		{"a logical volume there", "", `ssh nas 'mkfs.ext4 /dev/vg0/data'`, "disk", "/dev/vg0/data", "override"},
		{"shared memory there", "", `ssh box 'echo x | tee /dev/shm/x'`, "", "", ""},
		{"scratch there", "", `ssh box 'rm -rf /tmp/build && mkdir /tmp/build'`, "", "", ""},
		{"a named folder there", "", `ssh box 'sudo rm -rf /srv/app/old /workspace/run-3 ~/build'`, "", "", ""},
		{"this machine's checkout is not there", "", `ssh box 'rm -rf {repo}'`, "", "", ""},
		{"below where it starts", "", `ssh box 'rm -rf build dist/* *.log; cd app/old && rm -rf * && cd - && rm -rf *'`, "", "", ""},
		{"a document for another program", "", "ssh box 'cat > /tmp/x.sh; sh /tmp/x.sh' <<'EOF'\nrm -rf /etc\nEOF", "", "", ""},
		{"a shell fed by a pipe", "", "ssh box 'cat x.sh | bash' <<'EOF'\nrm -rf /etc\nEOF", "", "", ""},
		{"a document read once", "", "ssh box bash <<'EOF'\nbash\nbash -s\necho ok\nEOF", "", "", ""},
		{"a user's own folder set up there", "", `ssh box 'sudo chown -R user:user /home/user'`, "", "", ""},
		{"a variable there", "", `ssh box "rm -rf \"$DIR\""`, "", "", ""},
		{"a variable there, sudo", "", `ssh box 'sudo rm -rf "$DIR"'`, "", "", ""},
		{"old files there", "", `ssh box 'find /data -mtime +30 -exec sudo rm -rf {} \;'`, "", "", ""},
		{"settings there", "", `ssh box 'cat > ~/.ssh/authorized_keys && echo A=1 > .env'`, "", "", ""},
		{"reading there", "", `ssh box 'df -h; ls ~; cat /etc/fstab'`, "", "", ""},
		{"a tunnel", "", `ssh -N -L 8080:localhost:80 box`, "", "", ""},
		{"a script nobody can parse", "", `ssh box 'sudo sh -c "for x in ; do"; echo ((' `, "", "", ""},
		{"a file named ssh", "", `ls ssh; cat ssh/config`, "", "", ""},
	})
}

func TestDecideSaysItIsElsewhere(t *testing.T) {
	l := newLab(t)
	a := l.decider().decide(request{Command: `ssh box 'rm -rf ~'`, Cwd: l.root})
	if !strings.Contains(a.Message, "another machine, over ssh") || strings.Contains(a.Message, farHome) {
		t.Errorf("the refusal does not say where, or names the stand-in for ~:\n%s", a.Message)
	}
	if a = l.decider().decide(request{Command: `wsl rm -rf ~`, Cwd: l.root}); !strings.Contains(a.Message, "inside WSL") {
		t.Errorf("the refusal does not say that it is in WSL:\n%s", a.Message)
	}
}

func TestDecideSentElsewhere(t *testing.T) {
	newLab(t).check(t, []decideCase{
		{"inside WSL", "", `wsl rm -rf /`, "system", "/", "fixed"},
		{"home inside WSL", "", `wsl.exe -d Ubuntu -- rm -rf ~`, "system", "~", "fixed"},
		{"a shell inside WSL", "", `wsl.exe -d Ubuntu -e bash -lc "rm -rf ~/*"`, "system", "~", "fixed"},
		{"as root inside WSL", "", `wsl -u root sh -c 'cd / && rm -rf *'`, "system", "/", "fixed"},
		{"where WSL starts", "", `wsl --cd / rm -rf './*'`, "system", "/", "fixed"},
		{"in the home WSL starts in", "", `wsl ~ -d Ubuntu rm -rf './*'`, "system", "~", "fixed"},
		{"a document for WSL", "", "wsl bash <<'EOF'\nrm -rf /home/me\nEOF", "system", "/home/me", "fixed"},
		{"a disk inside WSL", "", `wsl -u root mkfs.ext4 /dev/sdc`, "disk", "/dev/sdc", "override"},
		{"a disk inside WSL, on purpose", "", `HOV_GUARD_REMOVE=/dev/sdc wsl -u root mkfs.ext4 /dev/sdc`, "", "", ""},
		{"a repository from inside WSL", "", `wsl gh repo delete example/site --yes`, ruleRepo, "", "override"},
		{"a script inside WSL", "", `wsl -d Ubuntu -e bash /mnt/c/x/build.sh`, "", "", ""},
		{"scratch and builds inside WSL", "", `wsl rm -rf /tmp/x node_modules /home/me/app/dist`, "", "", ""},
		{"a variable inside WSL", "", `wsl bash -c 'rm -rf "$DIR"'`, "", "", ""},
		{"text inside WSL", "", `wsl echo "rm -rf /"`, "", "", ""},
		{"the state of WSL", "", `wsl --list --verbose; wsl --status; wsl --shutdown; wsl`, "", "", ""},

		{"with a password", "", `sshpass -e ssh box "rm -rf ~"`, "system", "~", "fixed"},
		{"with a password written out", "", `sshpass -p x ssh -p 22 root@box rm -rf /etc`, "system", "/etc", "fixed"},
		{"a copy with a password", "", `sshpass -f pw scp a box:`, "", "", ""},
		{"a rented machine", "", `vast-ssh 123 -- rm -rf /home/me`, "system", "/home/me", "fixed"},
		{"work on a rented machine", "", `vast-ssh 123 -- 'cd /workspace && rm -rf out && python train.py'`, "", "", ""},
		{"Tailscale", "", `tailscale ssh box 'rm -rf ~'`, "system", "~", "fixed"},
		{"the state of Tailscale", "", `tailscale status`, "", "", ""},
		{"Google Cloud", "", `gcloud beta compute ssh me@vm --zone us-a --command="sudo rm -rf /"`, "system", "/", "fixed"},
		{"Google Cloud, handed to ssh", "", `gcloud compute ssh vm -- rm -rf /etc`, "system", "/etc", "fixed"},
		{"Google Cloud, after an option with a value", "", `gcloud compute ssh --account me@x vm -- rm -rf /etc`, "system", "/etc", "fixed"},
		{"Google Cloud, options in front", "", `gcloud --account x compute ssh vm --command 'rm -rf /etc'`, "system", "/etc", "fixed"},
		{"Google Cloud, options of ssh", "", `gcloud compute ssh vm -- -t 'sudo rm -rf /etc'`, "system", "/etc", "fixed"},
		{"a rented machine, options of ssh", "", `vast-ssh 123 -- -o ServerAliveInterval=30 'rm -rf /etc'`, "system", "/etc", "fixed"},
		{"Tailscale, options in front", "", `tailscale --socket=/x ssh box rm -rf /etc`, "system", "/etc", "fixed"},
		{"a machine of Fly", "", `fly ssh console -a shop -C "rm -rf /data"`, "outside", "/data", "override"},
		{"the state of Fly", "", `fly ssh console -a shop -C "ls /data"; fly ssh issue; fly status`, "", "", ""},
		{"Windows' own ssh, from WSL", "", `ssh.exe box rm -rf /etc`, "system", "/etc", "fixed"},
		{"words no shell in WSL reads", "", "wsl -e git commit -m 'explain `rm -rf /etc` refusal'; wsl -e grep -E 'TODO|dropdb' notes.md; wsl -e grep '>/dev/sda' x", "", "", ""},
		{"a script behind -e", "", `wsl -e bash -c 'x=/etc; rm -rf "$x"'`, "system", "/etc", "fixed"},
		{"WSL from a Windows shell", "", `powershell.exe -c "wsl rm -rf ~"`, "system", "~", "fixed"},
		{"work on Google Cloud", "", `gcloud compute ssh vm --command "systemctl restart app"`, "", "", ""},
	})
}

func TestRemovalInWSL(t *testing.T) {
	drive := "/mnt/q/Users/me/"
	var here []string
	d := &decider{removal: func(_ string, operands []string, _ string) keep.Verdict {
		here = append(here, operands...)
		return keep.Verdict{Reason: "looked"}
	}}
	if v := d.removalInWSL("", []string{"/home/me/app/build", drive + "app/*", drive + "none/*.log"}, ""); v.Reason != "looked" || len(here) != 1 {
		t.Errorf("a folder on a Windows drive: %q, %q", v.Reason, here)
	}
	if want := strings.TrimSuffix(drive, "/") + "/app"; !host.Windows && here[0] != want || host.Windows && here[0] != "/q/Users/me/app" {
		t.Errorf("looked at %s", here[0])
	}
	if v := d.removalInWSL("", []string{"/home/me", drive + "app"}, ""); v.Reason != keep.System || len(here) != 1 {
		t.Errorf("a home inside WSL: %q", v.Reason)
	}
}
