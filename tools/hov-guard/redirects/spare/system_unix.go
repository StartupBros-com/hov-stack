//go:build unix

package spare

import (
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"syscall"
)

// How a file is opened: not one that a link leads to, and without waiting for a pipe.
const (
	plainly = syscall.O_NOFOLLOW
	atOnce  = syscall.O_NONBLOCK
)

// shared is the folder that the copies of everybody on this machine go in.
func shared() string {
	if _, err := os.Stat("/var/tmp"); err != nil {
		return os.TempDir()
	}
	return "/var/tmp"
}

func account() string { return fmt.Sprint(os.Getuid()) }

func create(store string) error { return os.Mkdir(store, 0o700) }

// own reports a folder of this user that others cannot write to, and keeps them from reading
// it as well.
func own(store string, info fs.FileInfo) bool {
	owner, ok := info.Sys().(*syscall.Stat_t)
	if !ok || int(owner.Uid) != os.Getuid() || info.Mode().Perm()&0o022 != 0 {
		return false
	}
	return info.Mode().Perm() == 0o700 || os.Chmod(store, 0o700) == nil
}

// hold takes the lock on a file, if nobody has it.
func hold(f *os.File) bool { return syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB) == nil }

// record is what tells a file from another one of that name, size and time.
func record(info fs.FileInfo) (changed int64, inode uint64) {
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok {
		return 0, 0
	}
	return changedAt(stat), uint64(stat.Ino)
}

// disk tells the disks apart.
func disk(info fs.FileInfo) uint64 {
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok {
		return 0
	}
	return uint64(stat.Dev)
}

// left is the room on the disk.
func left(store string) (int64, error) {
	var disk syscall.Statfs_t
	if err := syscall.Statfs(store, &disk); err != nil {
		return 0, err
	}
	return int64(disk.Bavail) * int64(disk.Bsize), nil
}

// apart has a program go on when the one that started it is gone.
func apart(run *exec.Cmd) { run.Dir, run.SysProcAttr = "/", &syscall.SysProcAttr{Setsid: true} }

// yield lets everything else go first.
func yield() { syscall.Setpriority(syscall.PRIO_PROCESS, 0, 19) }
