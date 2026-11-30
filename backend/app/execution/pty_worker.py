"""Runs inside the Linux sandbox. The host accesses it only through Docker exec."""

import errno
import os
import pty
import select
import socket
import sys


DEBUGGER = """
import os, pdb, sys, tokenize
script = sys.argv[1]
sys.argv = [script]
sys.path.insert(0, os.path.dirname(script))
with tokenize.open(script) as source:
    code = compile(source.read(), script, "exec")
pdb.Pdb(readrc=False).run(code, {"__name__": "__main__", "__file__": script})
"""


def run(directory, arguments, limit):
    os.mkdir(directory, mode=0o700)
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.bind(directory + "/input")
        child, terminal = pty.fork()
        if child == 0:
            os.execv(sys.executable, [sys.executable, *arguments])
        pending = b""
        count = 0
        os.set_blocking(terminal, False)
        try:
            with open(directory + "/output", "xb", buffering=0) as output:
                while True:
                    readers = [terminal] if pending else [terminal, channel]
                    ready, writable, _ = select.select(readers, [terminal] if pending else [], [])
                    if terminal in ready:
                        try:
                            data = os.read(terminal, 8192)
                        except OSError as error:
                            if error.errno != errno.EIO:
                                raise
                            break
                        if not data:
                            break
                        output.write(data[:limit - count])
                        count += len(data)
                        if count >= limit:
                            os.kill(child, 9)
                            return 125
                    if channel in ready:
                        pending = channel.recv(4096)
                    if writable:
                        try:
                            pending = pending[os.write(terminal, pending):]
                        except BlockingIOError:
                            pass
        finally:
            os.close(terminal)
        _, status = os.waitpid(child, 0)
        return os.waitstatus_to_exitcode(status)


if __name__ == "__main__":
    directory, script, limit, *arguments = sys.argv[1:]
    child_args = ["-u", *arguments] if arguments else ["-I", "-u", "-c", DEBUGGER, script]
    sys.exit(run(directory, child_args, int(limit)))
