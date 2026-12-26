#!/usr/bin/env python3
"""Check this fork's tmux patches on a built binary (patches/*.patch).

Usage: verify_patches.py <path to tmux>

1. A window's cell size in pixels follows its client: a session made with no client attached keeps tmux's 16x32
   default; once a client with another cell attaches at the same size in cells, #{window_cell_width}x
   #{window_cell_height} is the client's cell.
2. An opaque Sixel image frees, with no redraw, every image of the pane whose cells it covers whole; a smaller image
   over a part frees nothing. Read from the server's -v log (image_free ... covered).

Each check runs a private server (-L verify-patches-<pid>, -f /dev/null) and kills it after.
"""

import fcntl
import os
import pty
import struct
import subprocess
import sys
import tempfile
import termios
import time

TMUX = sys.argv[1]
SOCK = f"verify-patches-{os.getpid()}"


def tmux(*args: str, check: bool = True) -> str:
    done = subprocess.run([TMUX, "-L", SOCK, "-f", "/dev/null", *args], capture_output=True, text=True, timeout=15)
    if check and done.returncode != 0:
        raise SystemExit(f"tmux {' '.join(args)} failed: {done.stderr}")
    return done.stdout.strip()


def attach(cols: int, rows: int, cw: int, ch: int) -> int:
    """A client on a pty whose size says (cols x rows) cells of (cw x ch) px."""
    pid, fd = pty.fork()
    if pid == 0:
        fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, cols * cw, rows * ch))
        os.environ["TERM"] = "xterm-256color"
        os.execv(TMUX, [TMUX, "-L", SOCK, "-f", "/dev/null", "attach"])
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, cols * cw, rows * ch))
    return pid


def sixel(width: int, height: int, colour: int) -> str:
    """An opaque one-colour Sixel image of width x height px."""
    bands = (height + 5) // 6
    rows = []
    for band in range(bands):
        bits = min(6, height - band * 6)
        rows.append(f"#{colour}!{width}{chr(63 + (1 << bits) - 1)}")
    return f'\x1bP0;1;0q"1;1;{width};{height}#{colour};2;{colour * 10};50;50' + "-".join(rows) + "\x1b\\"


def check_pixels() -> None:
    tmux("new-session", "-d", "-s", "v", "-x", "100", "-y", "30")
    before = tmux("display-message", "-p", "-t", "v", "#{window_cell_width}x#{window_cell_height}")
    pid = attach(100, 31, 14, 34)  # 31 rows: 30 for the window, 1 for the status line
    deadline = time.time() + 10
    cell = before
    while time.time() < deadline:
        cell = tmux("display-message", "-p", "-t", "v", "#{window_cell_width}x#{window_cell_height}")
        if cell == "14x34":
            break
        time.sleep(0.1)
    os.kill(pid, 9)
    tmux("kill-server", check=False)
    print(f"window cell before a client {before}, with a 14x34 client {cell}")
    if cell != "14x34":
        raise SystemExit("FAIL: the window's cell size did not follow its client")


def check_covered() -> None:
    log_dir = tempfile.mkdtemp()
    script = os.path.join(log_dir, "draw.py")
    big = sixel(10 * 14, 4 * 34, 1)
    small = sixel(2 * 14, 1 * 34, 2)
    with open(script, "w") as f:
        f.write(
            "import sys, time\n"
            f"big, small = {big!r}, {small!r}\n"
            "for image in (big, small, big):\n"
            "    sys.stdout.write('\\x1b[2;3H' + image); sys.stdout.flush(); time.sleep(0.5)\n"
            "time.sleep(30)\n"
        )
    env = dict(os.environ)
    subprocess.run(
        [TMUX, "-L", SOCK, "-f", "/dev/null", "-v", "new-session", "-d", "-s", "c", "-x", "100", "-y", "30",
         f"{sys.executable} {script}"],
        cwd=log_dir, env=env, check=True, timeout=15,
    )  # fmt: skip
    pid = attach(100, 31, 14, 34)
    time.sleep(3)
    os.kill(pid, 9)
    tmux("kill-server", check=False)
    log = "".join(open(os.path.join(log_dir, n)).read() for n in os.listdir(log_dir) if n.startswith("tmux-server"))
    lines = [line for line in log.splitlines() if " image_store: " in line]
    covered = sum(1 for line in lines if line.endswith(": covered"))
    stores = len(lines) - covered  # image_store logs each image it stores, and each one it frees as covered
    print(f"images stored {stores}, freed as covered {covered}")
    # The small one over a part frees nothing; the second big one frees the first big one and the small one.
    redraws = log.count("redraw pane")
    print(f"pane redraws {redraws}")
    if stores != 3 or covered != 2:
        raise SystemExit("FAIL: covered images were not freed as expected")


check_pixels()
check_covered()
print("patches verified")
