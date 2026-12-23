package main

import "testing"

// The less common tools that write over a disk. Each has a reading use that stays free.
func TestDecideDiskErasers(t *testing.T) {
	newLab(t).check(t, []decideCase{
		{"ddrescue onto a disk", "", "sudo ddrescue -f -n image.raw /dev/fake0 map.log", ruleDisk, "/dev/fake0", "fixed"},
		{"ddrescue onto a spare disk, a value apart", "", "sudo ddrescue -f -r 3 image.raw /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"ddrescue onto a disk, a file for an option", "", "sudo ddrescue -f -m domain.map image.raw /dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"ddrescue from a disk, a file for an option", "", "sudo ddrescue --domain-mapfile domain.map /dev/fake0 image.raw", "", "", ""},
		{"ddrescue from a disk", "", "sudo ddrescue -d -r 3 /dev/fake0 image.raw map.log", "", "", ""},
		{"badblocks that writes", "", "sudo badblocks -wsv /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"badblocks that reads", "", "sudo badblocks -sv -o w.txt /dev/fake1", "", "", ""},
		{"nvme that formats", "", "sudo nvme format /dev/fake0 --ses=1", ruleDisk, "/dev/fake0", "fixed"},
		{"nvme that sanitizes", "", "sudo nvme sanitize -a 2 /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"nvme that looks", "", "sudo nvme smart-log /dev/fake0", "", "", ""},
		{"sg_format", "", "sudo sg_format --format /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"sg_format that only asks", "", "sudo sg_format /dev/fake1", "", "", ""},
		{"hdparm that erases", "", "sudo hdparm --user-master u --security-erase x /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"hdparm that reads", "", "sudo hdparm -I /dev/fake0", "", "", ""},
		{"mdadm that takes disks into an array", "", "sudo mdadm --create /dev/md0 --level=1 --raid-devices=2 /dev/fake0 /dev/fake1", ruleDisk, "/dev/fake0", "fixed"},
		{"mdadm that clears a member", "", "sudo mdadm --zero-superblock /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"mdadm that looks", "", "sudo mdadm --examine /dev/fake0", "", "", ""},
		{"nwipe", "", "sudo nwipe --autonuke --nogui /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"scrub", "", "sudo scrub -p dod /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"wipe", "", "sudo wipe -kq /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"wipe a file", "", "wipe {root}/tmp/job/x.txt", "", "", ""},
		{"a disk there, by its controller", "", `ssh box 'sudo nvme format /dev/nvme0'`, ruleDisk, "/dev/nvme0n1", "override"},
	})
}

// Formatting a controller erases every disk behind it, not only the first.
func TestDecideEveryDiskOfAController(t *testing.T) {
	defer func(was func(string) []string) { namespaces = was }(namespaces)
	namespaces = func(name string) []string {
		if name != "nvme0" {
			t.Errorf("asked for the disks of %q", name)
		}
		return []string{"/dev/nvme0n1", "/dev/fake0"}
	}
	newLab(t).check(t, []decideCase{
		{"the second is in use", "", "sudo nvme format /dev/nvme0", ruleDisk, "/dev/fake0", "fixed"},
	})
}

// macOS names its disks another way and has one tool for all of it.
func TestDecideDiskutil(t *testing.T) {
	newLab(t).check(t, []decideCase{
		{"a disk", "", "diskutil eraseDisk JHFS+ Spare /dev/disk4", ruleDisk, "/dev/disk4", "override"},
		{"a disk there, by its short name", "", "ssh mac 'diskutil eraseDisk APFS Spare disk4'", ruleDisk, "disk4", "override"},
		{"a new table", "", "diskutil partitionDisk disk4 GPT APFS Spare 0b", ruleDisk, "disk4", "override"},
		{"a volume by where it is mounted", "", "diskutil eraseVolume APFS Spare /Volumes/Data", ruleDisk, "/Volumes/Data", "override"},
		{"an APFS container", "", "diskutil apfs deleteContainer disk4s2", ruleDisk, "disk4s2", "override"},
		{"on purpose", "", "HOV_GUARD_REMOVE=disk4 diskutil eraseDisk APFS Spare disk4", "", "", ""},
		{"another on purpose", "", "HOV_GUARD_REMOVE=disk5 diskutil eraseDisk APFS Spare disk4", ruleDisk, "disk4", "override"},
		{"looking", "", "diskutil list; diskutil info disk4; diskutil apfs list; diskutil unmount disk4s1", "", "", ""},
	})
}

func TestDecideSubvolume(t *testing.T) {
	newLab(t).check(t, []decideCase{
		{"a subvolume", "", `sudo btrfs subvolume delete -c /mnt/data/@home`, ruleVolume, "", "override"},
		{"a subvolume, in short", "", `sudo btrfs sub del /mnt/data/@home /mnt/data/.snapshots/1`, ruleVolume, "", "override"},
		{"a subvolume, quietly", "", `sudo btrfs -q subvolume delete /mnt/data/@home`, ruleVolume, "", "override"},
		{"a subvolume there", "", `ssh nas 'btrfs subvolume delete /mnt/data/@home'`, ruleVolume, "", "override"},
		{"on purpose", "", `HOV_GUARD_REMOVE=/mnt/data/@old btrfs subvolume delete /mnt/data/@old`, "", "", ""},
		{"a snapshot", "", `sudo btrfs subvolume delete /mnt/data/.snapshots/12/snapshot`, "", "", ""},
		{"looking", "", `btrfs subvolume list /mnt/data; btrfs scrub start /mnt/data; btrfs device usage /mnt/data`, "", "", ""},
	})
}

func TestDecideShrunkVolume(t *testing.T) {
	newLab(t).check(t, []decideCase{
		{"cut short", "", `sudo lvreduce -L 5G vg0/data`, ruleVolume, "", "override"},
		{"cut short by lvresize", "", `sudo lvresize --size -5G vg0/data`, ruleVolume, "", "override"},
		{"cut short through lvm", "", `sudo lvm lvreduce -L -5G vg0/data`, ruleVolume, "", "override"},
		{"on purpose", "", `HOV_GUARD_REMOVE=vg0/data sudo lvreduce -L 5G vg0/data`, "", "", ""},
		{"its file system first", "", `sudo lvreduce -r -L 5G vg0/data; sudo lvresize --resizefs -L -5G vg0/data`, "", "", ""},
		{"grown", "", `sudo lvresize -L +5G vg0/data; sudo lvresize -l +100%FREE vg0/data`, "", "", ""},
		{"tried out", "", `sudo lvreduce --test -L 5G vg0/data`, "", "", ""},
	})
}
