/* Copyright 2026 iyilang contributors. Licensed under the Apache License,
 * Version 2.0.
 *
 * extra-deny: installs the extra syscall denials of spec section 3.3, then
 * execs its arguments. It runs in front of no-egress, so the filter it
 * installs is inherited through no-egress's uid drop and exec. The vendored
 * no-egress.c is not modified; this file is ours.
 *
 * Each denial returns ENOSYS, so a probe can tell it from Docker's EPERM or a
 * missing capability. The cases:
 *   - unshare, setns, mount, umount2, pivot_root, bpf, perf_event_open,
 *     userfaultfd, keyctl, add_key, request_key: denied outright.
 *   - clone3: denied outright, so glibc falls back to clone.
 *   - clone: denied when its flags carry a CLONE_NEW* namespace bit.
 *   - socket(AF_NETLINK, _, protocol): only NETLINK_ROUTE (0) passes.
 *   - shmget, msgget, semget, mq_open: System V and POSIX IPC objects, which
 *     outlive a run and are shared by every visitor under uid 20001.
 *   - the mount API (fsopen, fsconfig, fsmount, fspick, open_tree, move_mount,
 *     mount_setattr), handle lookups (name_to_handle_at, open_by_handle_at),
 *     chroot, kernel module and kexec calls, reboot, swapon and swapoff,
 *     acct and quotactl: no capability reaches them, but each is named here so
 *     that a missing capability is never the only thing standing in the way.
 *
 * Exit codes: 70 no_new_privs, 71 filter install, 72 filter not proven,
 * 74 exec, 2 usage. Non-zero before exec means nothing ran.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/netlink.h>
#include <linux/seccomp.h>
#include <sched.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <unistd.h>

#if defined(__aarch64__)
#define GUARD_AUDIT_ARCH AUDIT_ARCH_AARCH64
#elif defined(__x86_64__)
#define GUARD_AUDIT_ARCH AUDIT_ARCH_X86_64
#else
#error "extra-deny has not been reviewed for this architecture"
#endif

#ifndef SECCOMP_RET_KILL_PROCESS
#define SECCOMP_RET_KILL_PROCESS 0x80000000U
#endif

#define EXIT_NO_NEW_PRIVS 70
#define EXIT_FILTER 71
#define EXIT_NOT_PROVEN 72
#define EXIT_EXEC 74

/* Namespace bits a clone(2) flags word may carry. CLONE_NEWTIME (0x80) is
 * left out: clone(2) reads the low byte as the exit signal, and clone3 is
 * denied outright. */
#define NEW_NS_MASK                                                            \
  (CLONE_NEWNS | CLONE_NEWUTS | CLONE_NEWIPC | CLONE_NEWUSER | CLONE_NEWPID |  \
   CLONE_NEWNET | CLONE_NEWCGROUP)

static const long denied[] = {
    __NR_unshare,
    __NR_setns,
    __NR_clone3,
    __NR_mount,
    __NR_umount2,
    __NR_pivot_root,
    __NR_bpf,
    __NR_perf_event_open,
    __NR_userfaultfd,
    __NR_keyctl,
    __NR_add_key,
    __NR_request_key,
    __NR_shmget,
    __NR_msgget,
    __NR_semget,
    __NR_mq_open,
    __NR_fsopen,
    __NR_fsconfig,
    __NR_fsmount,
    __NR_fspick,
    __NR_open_tree,
    __NR_move_mount,
    __NR_mount_setattr,
    __NR_name_to_handle_at,
    __NR_open_by_handle_at,
    __NR_chroot,
    __NR_init_module,
    __NR_finit_module,
    __NR_delete_module,
    __NR_kexec_load,
    __NR_kexec_file_load,
    __NR_reboot,
    __NR_swapon,
    __NR_swapoff,
    __NR_acct,
    __NR_quotactl,
};
#define N_DENIED (sizeof denied / sizeof denied[0])

/* Program layout, by index. Jump offsets are computed from these labels.
 *   0       load arch
 *   1       arch matches? skip to 3 : fall to 2
 *   2       kill
 *   3       load nr
 *   4..     one JEQ per denied syscall, jumping to DENY
 *   S       JEQ socket? fall to S+1 : jump to C
 *   S+1     load args[0]
 *   S+2     family == AF_NETLINK? fall to S+3 : jump to ALLOW
 *   S+3     load args[2]
 *   S+4     protocol == NETLINK_ROUTE? jump to ALLOW : fall to DENY
 *   C       JEQ clone? fall to C+1 : jump to ALLOW
 *   C+1     load args[0]
 *   C+2     flags & NEW_NS_MASK? jump to DENY : fall to ALLOW
 *   C+3     ALLOW
 *   C+4     DENY (ENOSYS) */
#define S_IDX (4 + N_DENIED)
#define C_IDX (S_IDX + 5)
#define ALLOW_IDX (C_IDX + 3)
#define DENY_IDX (C_IDX + 4)
#define PROG_LEN (C_IDX + 5)

static struct sock_filter stmt(uint16_t code, uint32_t k) {
  struct sock_filter s = {code, 0, 0, k};
  return s;
}

static struct sock_filter jump(uint16_t code, uint32_t k, size_t jt,
                               size_t jf) {
  struct sock_filter s = {code, (uint8_t)jt, (uint8_t)jf, k};
  return s;
}

static void build(struct sock_filter f[PROG_LEN]) {
  size_t i = 0;
  f[i++] = stmt(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, arch));
  f[i++] = jump(BPF_JMP | BPF_JEQ | BPF_K, GUARD_AUDIT_ARCH, 1, 0);
  f[i++] = stmt(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS);
  f[i++] = stmt(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr));
  for (size_t k = 0; k < N_DENIED; k++) {
    f[i] = jump(BPF_JMP | BPF_JEQ | BPF_K, (uint32_t)denied[k],
                DENY_IDX - (i + 1), 0);
    i++;
  }

  /* socket: NETLINK_ROUTE only. Every other socket call goes on to the
   * no-egress rules, which decide the internet families themselves. */
  f[i] = jump(BPF_JMP | BPF_JEQ | BPF_K, __NR_socket, 0, C_IDX - (i + 1));
  i++;
  f[i++] =
      stmt(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, args[0]));
  f[i] = jump(BPF_JMP | BPF_JEQ | BPF_K, AF_NETLINK, 0, ALLOW_IDX - (i + 1));
  i++;
  f[i++] =
      stmt(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, args[2]));
  f[i] = jump(BPF_JMP | BPF_JEQ | BPF_K, NETLINK_ROUTE, ALLOW_IDX - (i + 1),
              DENY_IDX - (i + 1));
  i++;

  /* clone: only the namespace flags deny it; every other clone passes. */
  f[i] = jump(BPF_JMP | BPF_JEQ | BPF_K, __NR_clone, 0, ALLOW_IDX - (i + 1));
  i++;
  f[i++] =
      stmt(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, args[0]));
  f[i] = jump(BPF_JMP | BPF_JSET | BPF_K, NEW_NS_MASK, DENY_IDX - (i + 1), 0);
  i++;

  f[i++] = stmt(BPF_RET | BPF_K, SECCOMP_RET_ALLOW);
  f[i++] =
      stmt(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | (ENOSYS & SECCOMP_RET_DATA));
}

/* Proves the filter in this process. ENOSYS is this filter's answer: without
 * it, unshare and mount fail with EPERM or EFAULT, so the errno separates a
 * filter in force from one that never took effect. */
static int prove(void) {
  errno = 0;
  if (syscall(__NR_unshare, CLONE_NEWNET) == 0)
    return -1;
  if (errno != ENOSYS)
    return -1;
  errno = 0;
  if (syscall(__NR_mount, 0, 0, 0, 0, 0) == 0)
    return -1;
  if (errno != ENOSYS)
    return -1;
  return 0;
}

int main(int argc, char **argv) {
  if (argc < 3 || strcmp(argv[1], "--") != 0) {
    fprintf(stderr, "usage: extra-deny -- <command> [args...]\n");
    return 2;
  }

  if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0) {
    fprintf(stderr, "extra-deny: could not set no_new_privs\n");
    return EXIT_NO_NEW_PRIVS;
  }

  struct sock_filter f[PROG_LEN];
  build(f);
  struct sock_fprog prog = {(unsigned short)PROG_LEN, f};
  if (syscall(SYS_seccomp, SECCOMP_SET_MODE_FILTER, 0, &prog) != 0) {
    fprintf(stderr, "extra-deny: could not install the filter\n");
    return EXIT_FILTER;
  }

  if (prove() != 0) {
    fprintf(stderr,
            "extra-deny: extra denials not in force, refusing to run\n");
    return EXIT_NOT_PROVEN;
  }

  execvp(argv[2], &argv[2]);
  fprintf(stderr, "extra-deny: could not exec %s\n", argv[2]);
  return EXIT_EXEC;
}
