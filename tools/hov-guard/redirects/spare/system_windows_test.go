package spare

import (
	"errors"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
)

// The copies are in a folder everybody can make folders in.
func TestOnlyThisUserCanRead(t *testing.T) {
	store := host.Unix(filepath.Join(t.TempDir(), "store"))
	if err := create(store); err != nil {
		t.Fatal(err)
	}
	if err := create(store); !errors.Is(err, fs.ErrExist) {
		t.Errorf("a second time: %v", err)
	}
	if !own(store, nil) {
		t.Error("it is not this user's own")
	}
	said, err := exec.Command("icacls", host.Native(store)).Output()
	if err != nil {
		t.Fatal(err)
	}
	all := strings.Count(string(said), ":(")
	for _, who := range []string{`NT AUTHORITY\SYSTEM:(`, `BUILTIN\Administrators:(`} { // who can open any folder
		all -= strings.Count(string(said), who)
	}
	if all != 1 {
		t.Errorf("others can get at it: %s", said)
	}
	if own(host.Unix(os.Getenv("SystemRoot")), nil) {
		t.Error("a folder of the system counts as this user's own")
	}
}
