"""Two Linux primitives for the ADR-03 platform preflight."""
import ctypes
import errno
import os
import select
import signal
import subprocess
import sys


def check_seccomp():
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.argtypes = (ctypes.c_uint32,)
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = (ctypes.c_char_p,)
    lib.seccomp_rule_add.argtypes = (
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint,
    )
    lib.seccomp_load.argtypes = (ctypes.c_void_p,)
    lib.seccomp_release.argtypes = (ctypes.c_void_p,)
    libc = ctypes.CDLL(None, use_errno=True)
    ctx = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not ctx:
        raise RuntimeError("seccomp_init")
    try:
        syscall = lib.seccomp_syscall_resolve_name(b"getppid")
        if syscall < 0 or libc.syscall(syscall) <= 0:
            raise RuntimeError("baseline getppid unavailable")
        if lib.seccomp_rule_add(ctx, 0x00050000 | errno.EPERM, syscall, 0):
            raise RuntimeError("seccomp_rule_add")
        if lib.seccomp_load(ctx):
            raise RuntimeError("seccomp_load")
        if libc.syscall(syscall) != -1 or ctypes.get_errno() != errno.EPERM:
            raise RuntimeError("seccomp expected denial missing")
        with open("/proc/self/status", encoding="ascii") as status:
            fields = dict(line.split(":", 1) for line in status if ":" in line)
        if fields["Seccomp"].strip() != "2" or fields["NoNewPrivs"].strip() != "1":
            raise RuntimeError("seccomp filter or no_new_privs not active")
    finally:
        lib.seccomp_release(ctx)


def check_pidfd():
    child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(10)"])
    pidfd = None
    try:
        pidfd = os.pidfd_open(child.pid)
        signal.pidfd_send_signal(pidfd, signal.SIGKILL)
        poll = select.poll()
        poll.register(pidfd, select.POLLIN)
        if not poll.poll(2000):
            raise RuntimeError("pidfd exit not ready")
        result = os.waitid(os.P_PIDFD, pidfd, os.WEXITED)
        if result.si_pid != child.pid or result.si_code != os.CLD_KILLED:
            raise RuntimeError("unexpected waitid result")
        child.returncode = -result.si_status
        if result.si_status != signal.SIGKILL:
            raise RuntimeError("SIGKILL not confirmed")
    finally:
        if pidfd is not None:
            os.close(pidfd)
        if child.poll() is None:
            child.kill()
            child.wait(timeout=2)


if __name__ == "__main__":
    checks = {"seccomp": check_seccomp, "pidfd": check_pidfd}
    checks[sys.argv[1]]()
