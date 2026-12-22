package main

import "testing"

// Every way to write over a disk, not only the tools made for it.
func TestDecideDiskWrites(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"shred", "", "sudo shred -v -n 1 /dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"shred a file", "", "shred -u {root}/tmp/job/x.txt", "", "", ""},
		{"tee", "", "cat image.raw | sudo tee /dev/fake0 > /dev/null", ruleDisk, "/dev/fake0", "fixed"},
		{"tee onto a spare disk", "", "cat image.raw | sudo tee /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"tee into a file", "", "echo x | tee {root}/tmp/log", "", "", ""},
		{"cp", "", "sudo cp image.raw /dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"cp with an option last", "", "sudo cp image.raw /dev/fake1 --sparse=never", ruleDisk, "/dev/fake1", "override"},
		{"cp from a disk", "", "sudo cp /dev/fake0 backup.img", "", "", ""},
		{"cp from a disk into a folder named first", "", "sudo cp -t {root}/tmp /dev/fake0", "", "", ""},
		{"cp from a disk into a folder named first, spelled out", "", "sudo cp --target-directory={root}/tmp /dev/fake0", "", "", ""},
		{"a redirect", "", "cat image.raw > /dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"a redirect with no command", "", "> /dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"a redirect that appends", "", "cat image.raw >> /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"a redirect of both streams", "", "cat image.raw &> /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"a redirect on purpose", "", "HOV_GUARD_REMOVE=/dev/fake1 cat image.raw > /dev/fake1", "", "", ""},
		{"a redirect of a group", "", "{ echo a; echo b; } > /dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"a redirect from its folder", "/dev", "cat {root}/image.raw > fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"a redirect in a shell under sudo", "", "sudo sh -c 'cat image.raw > /dev/fake0'", ruleDisk, "/dev/fake0", "fixed"},
		{"a redirect from a disk", "", "head -c 512 < /dev/fake0", "", "", ""},
		{"a redirect to nothing", "", "ls /dev/fake0 > /dev/null 2>&1", "", "", ""},

		{"sgdisk that clears the table", "", "sudo sgdisk --zap-all /dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"sgdisk that clears it, by letter", "", "sudo sgdisk -Z /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"sgdisk that deletes a partition", "", "sudo sgdisk -d 2 /dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"sgdisk that prints", "", "sudo sgdisk -p /dev/fake0", "", "", ""},
		{"sgdisk that prints one partition", "", "sudo sgdisk --info=1 /dev/fake0", "", "", ""},
		{"sgdisk that backs the table up", "", "sudo sgdisk --backup=table.bin /dev/fake0", "", "", ""},
		{"sgdisk that only pretends", "", "sudo sgdisk --pretend --zap-all /dev/fake0", "", "", ""},
		{"sfdisk that writes a table", "", "sudo sfdisk /dev/fake0 < table.txt", ruleDisk, "/dev/fake0", "fixed"},
		{"sfdisk that writes, forced", "", "sudo sfdisk --force /dev/fake1 < table.txt", ruleDisk, "/dev/fake1", "override"},
		{"sfdisk that dumps", "", "sudo sfdisk -d /dev/fake0", "", "", ""},
		{"sfdisk that lists", "", "sudo sfdisk --list /dev/fake0", "", "", ""},
		{"sfdisk that tries it out", "", "sudo sfdisk --no-act /dev/fake0 < table.txt", "", "", ""},
		{"fdisk with its answers piped in", "", "printf 'o\\nw\\n' | sudo fdisk /dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"fdisk that lists", "", "sudo fdisk -l /dev/fake0", "", "", ""},
		{"parted that makes a table", "", "sudo parted -s /dev/fake0 mklabel gpt", ruleDisk, "/dev/fake0", "fixed"},
		{"parted that removes a partition", "", "sudo parted /dev/fake1 rm 1", ruleDisk, "/dev/fake1", "override"},
		{"parted with its verb in one quoted word", "", "sudo parted -s /dev/fake0 'mklabel gpt'", ruleDisk, "/dev/fake0", "fixed"},
		{"parted that prints", "", "sudo parted /dev/fake0 print", "", "", ""},
		{"parted that prints in bytes", "", "sudo parted -s /dev/fake0 unit B print free", "", "", ""},
		{"parted that lists", "", "sudo parted -l", "", "", ""},
		{"cryptsetup that formats", "", "sudo cryptsetup -q luksFormat /dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"cryptsetup that erases the keys", "", "sudo cryptsetup luksErase /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"cryptsetup that opens", "", "sudo cryptsetup open /dev/fake0 data", "", "", ""},
		{"cryptsetup that prints", "", "sudo cryptsetup luksDump /dev/fake0", "", "", ""},
	})
}
