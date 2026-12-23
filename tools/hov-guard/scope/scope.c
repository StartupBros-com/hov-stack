// Linux experiment helper. The driver pins one private directory before spawn.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/landlock.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/sysmacros.h>
#include <unistd.h>

static void fail(const char *what) {
    perror(what);
    exit(125);
}

static void permit(int rules, int fd, uint64_t rights) {
    const struct landlock_path_beneath_attr path = {
        .allowed_access = rights, .parent_fd = fd,
    };
    if (syscall(SYS_landlock_add_rule, rules, LANDLOCK_RULE_PATH_BENEATH,
                &path, 0) < 0)
        fail("landlock_add_rule");
}

int main(int argc, char **argv) {
    const uint64_t remove = LANDLOCK_ACCESS_FS_REMOVE_FILE |
        LANDLOCK_ACCESS_FS_REMOVE_DIR | LANDLOCK_ACCESS_FS_REFER;
    const uint64_t write = LANDLOCK_ACCESS_FS_WRITE_FILE | LANDLOCK_ACCESS_FS_TRUNCATE;
    const uint64_t create = LANDLOCK_ACCESS_FS_MAKE_REG | LANDLOCK_ACCESS_FS_MAKE_DIR |
        LANDLOCK_ACCESS_FS_MAKE_SYM | LANDLOCK_ACCESS_FS_MAKE_FIFO |
        LANDLOCK_ACCESS_FS_MAKE_SOCK | LANDLOCK_ACCESS_FS_MAKE_CHAR |
        LANDLOCK_ACCESS_FS_MAKE_BLOCK;
    if (argc < 4 || (strcmp(argv[1], "remove") && strcmp(argv[1], "scratch")) ||
        argv[3][0] != '/') {
        fputs("expected remove|scratch, directory fd and absolute executable\n", stderr);
        return 125;
    }
    char *end;
    errno = 0;
    long fd = strtol(argv[2], &end, 10);
    if (errno || *end || fd < 3 || fd > INT_MAX) {
        fputs("invalid scratch fd\n", stderr);
        return 125;
    }
    struct stat st;
    if (fstat((int)fd, &st) < 0)
        fail("scratch fd");
    if (!S_ISDIR(st.st_mode) || st.st_uid != geteuid() || (st.st_mode & 077)) {
        fputs("expected a private scratch directory\n", stderr);
        return 125;
    }

    long abi = syscall(SYS_landlock_create_ruleset, NULL, 0, LANDLOCK_CREATE_RULESET_VERSION);
    if (abi < 0)
        fail("Landlock ABI");
    if (abi < 3) {
        fputs("Landlock ABI 3 or newer required\n", stderr);
        return 125;
    }
    int scratch = !strcmp(argv[1], "scratch");
    const struct landlock_ruleset_attr attr = {
        .handled_access_fs = scratch ? remove | write | create : remove,
    };
    int rules = (int)syscall(SYS_landlock_create_ruleset, &attr, sizeof(attr), 0);
    if (rules < 0)
        fail("landlock_create_ruleset");
    permit(rules, (int)fd, attr.handled_access_fs);
    close((int)fd);
    if (scratch) {
        // Git opens the null device read/write; Bash redirects with O_TRUNC.
        int nullfd = open("/dev/null", O_PATH | O_CLOEXEC | O_NOFOLLOW);
        if (nullfd < 0 || fstat(nullfd, &st) < 0)
            fail("/dev/null");
        if (!S_ISCHR(st.st_mode) || st.st_rdev != makedev(1, 3)) {
            fputs("unexpected null device\n", stderr);
            return 125;
        }
        permit(rules, nullfd, write);
        close(nullfd);
    }
    if (prctl(PR_SET_NO_NEW_PRIVS, 1L, 0L, 0L, 0L) < 0)
        fail("no_new_privs");
    if (syscall(SYS_landlock_restrict_self, rules, 0) < 0)
        fail("landlock_restrict_self");
    close(rules);
    execv(argv[3], &argv[3]);
    fail("execv");
}
