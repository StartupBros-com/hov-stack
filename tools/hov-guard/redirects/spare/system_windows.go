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
	securityInfo  = syscall.NewLazyDLL("advapi32.dll").NewProc("GetNamedSecurityInfoW")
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

// create makes the folder for all copies. Everybody could read what is in it until others are
// kept out, so it has another name that long.
func create(store string) error {
	if _, err := os.Lstat(host.Native(store)); err == nil {
		return fs.ErrExist
	}
	me, err := user.Current()
	if err != nil {
		return err
	}
	open, err := os.MkdirTemp(filepath.Dir(host.Native(store)), "hov-guard-new-")
	if err != nil {
		return err
	}
	defer os.Remove(open)
	if err := exec.Command(filepath.Join(os.Getenv("SystemRoot"), `System32\icacls.exe`), open,
		"/inheritance:r", "/grant:r", "*"+me.Uid+":(OI)(CI)F").Run(); err != nil {
		return err
	}
	if err := os.Rename(open, host.Native(store)); err != nil {
		if _, there := os.Lstat(host.Native(store)); there == nil {
			return fs.ErrExist
		}
		return err
	}
	return nil
}

// own reports a folder that this user made. Anybody can make one of that name first, and then
// read what is put there.
func own(store string, _ fs.FileInfo) bool {
	const file, owner = 1, 1
	name, err := syscall.UTF16PtrFromString(host.Native(store))
	if err != nil {
		return false
	}
	me, err := user.Current()
	if err != nil {
		return false
	}
	var who *syscall.SID
	var about syscall.Handle
	if failed, _, _ := securityInfo.Call(uintptr(unsafe.Pointer(name)), file, owner, uintptr(unsafe.Pointer(&who)), 0, 0, 0, uintptr(unsafe.Pointer(&about))); failed != 0 {
		return false
	}
	defer syscall.LocalFree(about)
	id, err := who.String()
	return err == nil && (id == me.Uid || id == administrators)
}

// administrators own what a program makes that runs with their rights.
const administrators = "S-1-5-32-544"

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

// disk tells a drive that is there from one that was taken off, which has no folder left to ask.
func disk(fs.FileInfo) uint64 { return 1 }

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
