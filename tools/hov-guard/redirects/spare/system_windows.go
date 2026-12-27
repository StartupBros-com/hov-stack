package spare

import (
	"io/fs"
	"os"
	"os/exec"
	"os/user"
	"path/filepath"
	"strings"
	"syscall"
	"unsafe"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
)

// A link is opened as what it leads to here; whether the file is a plain one was asked before.
const (
	plainly = 0
	atOnce  = 0
)

var (
	kernel        = syscall.NewLazyDLL("kernel32.dll")
	lockFileEx    = kernel.NewProc("LockFileEx")
	freeSpace     = kernel.NewProc("GetDiskFreeSpaceExW")
	priorityClass = kernel.NewProc("SetPriorityClass")
)

// shared is the folder that programs keep data of everybody on this machine in.
func shared() string {
	if dir := os.Getenv("ProgramData"); filepath.IsAbs(dir) {
		return host.Unix(dir)
	}
	return host.Unix(os.TempDir())
}

func account() string {
	me, err := user.Current()
	if err != nil {
		return "me"
	}
	return me.Uid[strings.LastIndex(me.Uid, "-")+1:]
}

// shut keeps others out of a new folder: what is in there is for everybody to read otherwise.
func shut(store string) error {
	me, err := user.Current()
	if err != nil {
		return err
	}
	return exec.Command(filepath.Join(os.Getenv("SystemRoot"), `System32\icacls.exe`), host.Native(store),
		"/inheritance:r", "/grant:r", "*"+me.Uid+":(OI)(CI)F").Run()
}

func own(string, fs.FileInfo) bool { return true }

func hold(f *os.File) bool {
	const now, alone = 1, 2
	var at syscall.Overlapped
	ok, _, _ := lockFileEx.Call(f.Fd(), now|alone, 0, 1, 0, uintptr(unsafe.Pointer(&at)))
	return ok != 0
}

func record(info fs.FileInfo) (changed int64, inode uint64) {
	if about, ok := info.Sys().(*syscall.Win32FileAttributeData); ok {
		return about.CreationTime.Nanoseconds(), 0
	}
	return 0, 0
}

func left(store string) (int64, error) {
	name, err := syscall.UTF16PtrFromString(host.Native(store))
	if err != nil {
		return 0, err
	}
	var free uint64
	if ok, _, err := freeSpace.Call(uintptr(unsafe.Pointer(name)), uintptr(unsafe.Pointer(&free)), 0, 0); ok == 0 {
		return 0, err
	}
	return int64(free), nil
}

func apart(run *exec.Cmd) {
	const noWindow, ownGroup = 0x08000000, 0x00000200
	run.Dir, run.SysProcAttr = os.TempDir(), &syscall.SysProcAttr{HideWindow: true, CreationFlags: noWindow | ownGroup}
}

func yield() {
	const idle = 0x40
	me, _ := syscall.GetCurrentProcess()
	priorityClass.Call(uintptr(me), idle)
}
