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
		{"cp with an option last, its value apart", "", "sudo cp image.raw /dev/fake1 --sparse never", ruleDisk, "/dev/fake1", "override"},
		{"cp with a suffix last", "", "sudo cp image.raw /dev/fake1 -bS .txt", ruleDisk, "/dev/fake1", "override"},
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
		{"sfdisk that writes, a value against its letter", "", "sudo sfdisk -wnever -Xgpt /dev/fake1 < table.txt", ruleDisk, "/dev/fake1", "override"},
		{"sfdisk that tries it out, by letter", "", "sudo sfdisk -nXgpt /dev/fake1 < table.txt", "", "", ""},
		{"fdisk without its search for partitions", "", "printf 'o\\nw\\n' | sudo fdisk -n -tdos /dev/fake1", ruleDisk, "/dev/fake1", "override"},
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
		{"a FAT file system", "", "sudo mkdosfs -I /dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"cryptsetup that formats", "", "sudo cryptsetup -q luksFormat /dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"cryptsetup that erases the keys", "", "sudo cryptsetup luksErase /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"cryptsetup that opens", "", "sudo cryptsetup open /dev/fake0 data", "", "", ""},
		{"cryptsetup that prints", "", "sudo cryptsetup luksDump /dev/fake0", "", "", ""},
	})
}

// A disk whose name only shows once the command runs is not judged by a guess: the
// command is refused until the name is written out. An image and a loop device are left
// alone, and so is a command that only reads a disk.
func TestDecideDisksPickedWhileItRuns(t *testing.T) {
	l := newLab(t)
	for _, command := range []string{
		`sudo dd if=/dev/zero of="$(findmnt -no SOURCE /)" bs=1M count=200`,
		`sudo dd if=image.iso "of=$(findmnt -no SOURCE /)"`,
		`sudo mkfs.ext4 "$(findmnt -no SOURCE /)"`,
		`sudo wipefs -a "$(lsblk -no PATH | head -n1)"`,
		`sudo blkdiscard $(df / --output=source | tail -1)`,
		`D=$(findmnt -no SOURCE /); sudo dd if=/dev/zero of=$D bs=1M`,
		`D=$(sudo blkid -L data) && sudo mkfs.ext4 "$D"`,
		`D=$(mount | awk '$3=="/"{print $1}'); sudo mkfs.ext4 "${D}"`,
		`D=$(awk '$2=="/"{print $1}' /proc/mounts); sudo mkfs.ext4 "$D"`,
		`D=$(readlink -f /dev/disk/by-id/ata-x); sudo sgdisk -Z "$D"`,
		`D=$(findmnt -no SOURCE /); P=$(echo "$D" | sed 's/[0-9]*$//'); sudo wipefs -a "$P"`,
		`for d in sdb sdc; do sudo wipefs -a /dev/$d; done`,
		`for d in /dev/sdb /dev/sdc; do sudo wipefs -a "$d"; done`,
		`for d in $(lsblk -dnpo NAME); do sudo wipefs -a "$d"; done`,
		`lsblk -dno NAME | while read -r d; do sudo wipefs -a "/dev/$d"; done`,
		`while read -r d _; do sudo mkfs.ext4 "$d"; done < <(lsblk -dnpo NAME,SIZE)`,
		`while read -r d _; do sudo mkfs.ext4 "$d"; done < /proc/mounts`,
		`mapfile -t DS < <(lsblk -dnpo NAME); sudo wipefs -a "${DS[0]}"`,
		`mapfile -t DS < <(lsblk -dnpo NAME); for d in "${DS[@]}"; do sudo wipefs -a "$d"; done`,
		`DS=(/dev/sdb /dev/sdc); sudo mdadm --create /dev/md0 "${DS[@]}"`,
		`lsblk -dnpo NAME | xargs -n1 sudo wipefs -a`,
		`lsblk -dno NAME | xargs -I{} sudo dd if=/dev/zero of=/dev/{} bs=1M count=1`,
		`sudo wipefs -a /dev/sd*`,
		`sudo mkfs.ext4 "${DISK:-/dev/sdb}"`,
		`cat /dev/zero > "$(findmnt -no SOURCE /)"`,
		`sudo tee "$(findmnt -no SOURCE /)" < /dev/zero`,
		`sudo cp image.raw "$(findmnt -no SOURCE /)"`,
		`sudo shred -n1 "$(findmnt -no SOURCE /)"`,
		`ssh web-1 'sudo mkfs.ext4 $(findmnt -no SOURCE /data)'`,
		`bash -c 'sudo mkfs.ext4 "$(findmnt -no SOURCE /)"'`,
		`f() { sudo mkfs.ext4 "$D"; }; D=$(findmnt -no SOURCE /); f`,
	} {
		l.check(t, []decideCase{{"a disk picked while it runs", "", command, ruleDisk, "", "override"}})
	}
	for _, command := range []string{
		`LOOP=$(sudo losetup -f --show disk.img); sudo mkfs.ext4 "$LOOP"`,
		`sudo mkfs.ext4 "$(sudo losetup -f --show disk.img)"`,
		`IMG=$(mktemp); truncate -s 1G "$IMG"; mkfs.ext4 "$IMG"`,
		`dd if=/dev/zero of="$(mktemp)" bs=1M count=10`,
		`dd if=/dev/zero of="$TMPDIR/blob" bs=1M count=10`,
		`dd if="$(findmnt -no SOURCE /)" of=backup.img bs=1M`,
		`D=$(findmnt -no SOURCE /); sudo dd if=$D of="$HOME/backup.img"`,
		`D=$(findmnt -no SOURCE /); sudo smartctl -a "$D" > "$D.txt"`,
		`D=$(findmnt -no SOURCE /); echo "$D" | tee disk.txt`,
		`for d in $(lsblk -dno NAME); do sudo smartctl -a "/dev/$d" > "smart-$d.txt"; done`,
		`for d in $(lsblk -dno NAME); do sudo smartctl -a "/dev/$d" | tee "$d.log"; done`,
		`M=$(findmnt -no TARGET /data); echo ok > "$M/flag"`,
		`df -h / | tail -1 | tee -a "$LOG"`,
		`df -h > "$OUT"`,
		`echo hi > "/dev/shm/$X"`,
		`for n in 0 1; do sudo mkfs.ext4 "/dev/loop$n"; done`,
		`sudo wipefs "$(findmnt -no SOURCE /)"`,
		`sudo parted "$(findmnt -no SOURCE /)" print`,
		`lsblk -dnpo NAME | xargs -n1 sudo smartctl -H`,
		`sudo sfdisk -d "$(findmnt -no SOURCE /)" > table.txt`,
		`FREE=$(df --output=avail / | tail -1); echo "$FREE" > free.txt`,
	} {
		l.check(t, []decideCase{{"no disk is written to", "", command, "", "", ""}})
	}
}
