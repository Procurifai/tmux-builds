#!/usr/bin/env python3
"""Check this fork's tmux patches on a built binary (patches/*.patch).

Usage: verify_patches.py <path to tmux>

1. A window's cell size in pixels follows its client: a session made with no client attached keeps tmux's 16x32
   default; once a client with another cell attaches at the same size in cells, #{window_cell_width}x
   #{window_cell_height} is the client's cell.
2. An opaque Sixel image frees, with no redraw, every image of the pane whose cells it covers whole; a smaller image
   over a part frees nothing. Read from the server's -v log (image_free ... covered).
3. A user option change (`set -g @x`) and a pane title change (OSC 2) send the client no Sixel image again, and the
   status line that shows the option still follows it. Read from what the client's pty receives.
4. A redraw leaves an image the terminal still shows where it is: a floating pane opened and closed beside it, and a
   switch to another session that the image's pane is swapped into at the same cells (the frame's sidepanel), send
   it no image again; a floating pane closed after it covered the image, and `refresh-client`, do send it again.
5. A client whose terminal changes size (TIOCSWINSZ + SIGWINCH) is sent a full screen clear (ED2) and then the image
   again: the same cells at another pixel size (tmux sends the image it keeps), and fewer columns (the picture's pane
   narrows, tmux frees its image and the program draws it again). `refresh-client` clears too. An ordinary redraw
   (select-pane, a status line update, `refresh-client -S`) sends no clear, before a resize or after one, and a
   client that was never sent an image is not cleared when it resizes.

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
            "import os, sys, time\n"
            f"big, small = {big!r}, {small!r}\n"
            # Draw only once the client is attached: an image stored before it has no client pixel cell
            # yet, so it covers another number of cells and the covered count races the attach.
            "while not os.path.exists('go'):\n"
            "    time.sleep(0.05)\n"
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
    time.sleep(1)
    open(os.path.join(log_dir, "go"), "w").close()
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


def check_no_resend() -> None:
    import select
    import threading

    conf = os.path.join(tempfile.mkdtemp(), "conf")
    with open(conf, "w") as f:
        f.write("set -g status-right 'ST[#{@probe}]'\nset -as terminal-features 'xterm*:sixel'\n")
    script = os.path.join(os.path.dirname(conf), "draw.py")
    with open(script, "w") as f:
        f.write(
            "import sys, time\n"
            f"sys.stdout.write('\\x1b[2;3H' + {sixel(10 * 14, 4 * 34, 1)!r}); sys.stdout.flush()\n"
            "time.sleep(7)\n"
            "for i in range(5):\n"
            "    sys.stdout.write(f'\\x1b]2;title {i}\\x07'); sys.stdout.flush(); time.sleep(0.3)\n"
            "time.sleep(60)\n"
        )
    subprocess.run(
        [TMUX, "-L", SOCK, "-f", conf, "new-session", "-d", "-s", "r", "-x", "100", "-y", "30",
         f"{sys.executable} {script}"],
        check=True, timeout=15,
    )  # fmt: skip
    pid, fd = pty.fork()
    if pid == 0:
        fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 31, 100, 1400, 31 * 34))
        os.environ["TERM"] = "xterm-256color"
        os.execv(TMUX, [TMUX, "-L", SOCK, "-f", conf, "attach", "-t", "r"])
    received = bytearray()
    lock = threading.Lock()

    def read() -> None:
        while True:
            if select.select([fd], [], [], 0.2)[0]:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    return
                with lock:
                    received.extend(chunk)

    threading.Thread(target=read, daemon=True).start()
    time.sleep(6.5)  # the first draw, and the whole redraw tmux makes when its terminal queries time out
    with lock:
        received.clear()
    time.sleep(2.5)  # five title changes
    with lock:
        titles = bytes(received)
        received.clear()
    for i in range(5):
        subprocess.run([TMUX, "-L", SOCK, "-f", conf, "set", "-g", "@probe", f"v{i}"], check=True, timeout=15)
        time.sleep(0.3)
    time.sleep(0.5)
    with lock:
        options = bytes(received)
    os.kill(pid, 9)
    tmux("kill-server", check=False)
    print(f"images sent again: on 5 title changes {titles.count(b'\x1bP')}, on 5 option changes {options.count(b'\x1bP')}")
    if titles.count(b"\x1bP") or options.count(b"\x1bP"):
        raise SystemExit("FAIL: a title or user option change sent the Sixel image again")
    if b"ST[v4]" not in options:
        raise SystemExit("FAIL: the status line did not follow the user option")


def check_kept() -> None:
    import select
    import threading

    conf = os.path.join(tempfile.mkdtemp(), "conf")
    with open(conf, "w") as f:
        f.write("set -g status off\nset -as terminal-features 'xterm*:sixel'\n")
    script = os.path.join(os.path.dirname(conf), "draw.py")
    with open(script, "w") as f:
        f.write(
            "import sys, time\n"
            f"sys.stdout.write('\\x1b[2;3H' + {sixel(10 * 14, 4 * 34, 1)!r}); sys.stdout.flush()\n"
            "time.sleep(120)\n"
        )
    t = lambda *a: subprocess.run([TMUX, "-L", SOCK, "-f", conf, *a], check=True, timeout=15,
                                  capture_output=True, text=True).stdout.strip()  # noqa: E731
    t("new-session", "-d", "-s", "k", "-x", "100", "-y", "30", "sleep 120")
    image = t("split-window", "-hb", "-l", "20", "-P", "-F", "#{pane_id}", "-t", "k:", f"{sys.executable} {script}")
    t("new-session", "-d", "-s", "k2", "-x", "100", "-y", "30", "sleep 120")
    slot = t("split-window", "-hb", "-l", "20", "-P", "-F", "#{pane_id}", "-t", "k2:", "sleep 120")
    pid, fd = pty.fork()
    if pid == 0:
        fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 1400, 30 * 34))
        os.environ["TERM"] = "xterm-256color"
        os.execv(TMUX, [TMUX, "-L", SOCK, "-f", conf, "attach", "-t", "k"])
    received = bytearray()
    lock = threading.Lock()

    def read() -> None:
        while True:
            if select.select([fd], [], [], 0.2)[0]:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    return
                with lock:
                    received.extend(chunk)

    def images_after(*steps: tuple[str, ...]) -> int:
        with lock:
            received.clear()
        for step in steps:
            t(*step)
            time.sleep(0.6)
        with lock:
            return bytes(received).count(b"\x1bP")

    threading.Thread(target=read, daemon=True).start()
    time.sleep(6.5)  # the first draw, and the whole redraw tmux makes when its terminal queries time out
    tty = t("list-clients", "-F", "#{client_name}")
    main = t("list-panes", "-t", "k:", "-F", "#{pane_id}").split()[-1]
    beside = t("new-pane", "-d", "-P", "-F", "#{pane_id}", "-t", main, "-X", "40", "-Y", "10", "-x", "30", "-y", "8",
               "sleep 60")
    beside_sent = images_after(("kill-pane", "-t", beside))
    switch_sent = images_after(("switch-client", "-c", tty, "-t", "=k2", ";", "swap-pane", "-d", "-s", image, "-t", slot))
    shown = t("list-panes", "-t", "k2:", "-F", "#{pane_id}").split()[-1]  # the client now shows k2's window
    over = t("new-pane", "-d", "-P", "-F", "#{pane_id}", "-t", shown, "-X", "4", "-Y", "2", "-x", "6", "-y", "3",
             "sleep 60")
    time.sleep(0.6)
    over_sent = images_after(("kill-pane", "-t", over))
    refresh_sent = images_after(("refresh-client", "-t", tty))
    os.kill(pid, 9)
    tmux("kill-server", check=False)
    print(f"images sent again: floating pane beside {beside_sent}, switch with the pane swapped in {switch_sent}, "
          f"floating pane over it closed {over_sent}, refresh-client {refresh_sent}")
    if beside_sent or switch_sent:
        raise SystemExit("FAIL: a redraw sent again an image the terminal still shows")
    if not over_sent or not refresh_sent:
        raise SystemExit("FAIL: an image drawn over, or a refresh, did not send the image again")


def check_clear_on_resize() -> None:
    import select
    import signal
    import threading

    conf = os.path.join(tempfile.mkdtemp(), "conf")
    with open(conf, "w") as f:
        f.write("set -g status-right 'ST[#{@probe}]'\nset -as terminal-features 'xterm*:sixel'\n")
    script = os.path.join(os.path.dirname(conf), "draw.py")
    with open(script, "w") as f:
        f.write(
            "import signal, sys, time\n"
            # Like the frame's sidepanel dial: draw the picture, and draw it again when the pane changes size.
            "def draw(*_):\n"
            f"    sys.stdout.write('\\x1b[2;3H' + {sixel(10 * 14, 4 * 34, 1)!r}); sys.stdout.flush()\n"
            "signal.signal(signal.SIGWINCH, draw)\n"
            "draw()\n"
            "while True:\n"
            "    time.sleep(1)\n"
        )
    t = lambda *a: subprocess.run([TMUX, "-L", SOCK, "-f", conf, *a], check=True, timeout=15,
                                  capture_output=True, text=True).stdout.strip()  # noqa: E731
    t("new-session", "-d", "-s", "z", "-x", "100", "-y", "30", "sleep 120")
    t("split-window", "-hb", "-l", "20", "-t", "z:", f"{sys.executable} {script}")
    pid, fd = pty.fork()
    if pid == 0:
        fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 31, 100, 1400, 31 * 34))
        os.environ["TERM"] = "xterm-256color"
        os.execv(TMUX, [TMUX, "-L", SOCK, "-f", conf, "attach", "-t", "z"])
    received = bytearray()
    lock = threading.Lock()

    def read() -> None:
        while True:
            if select.select([fd], [], [], 0.2)[0]:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    return
                with lock:
                    received.extend(chunk)

    def after(step) -> bytes:
        with lock:
            received.clear()
        step()
        time.sleep(1)
        with lock:
            return bytes(received)

    def resize(cols: int, rows: int, cw: int, ch: int) -> None:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, cols * cw, rows * ch))
        os.kill(pid, signal.SIGWINCH)

    def clear_then_image(out: bytes) -> bool:
        clear = out.find(b"\x1b[2J")
        return clear != -1 and out.find(b"\x1bP", clear) != -1

    threading.Thread(target=read, daemon=True).start()
    time.sleep(6.5)  # the first draw, and the whole redraw tmux makes when its terminal queries time out
    panes = t("list-panes", "-t", "z:", "-F", "#{pane_id}").split()
    ordinary = {
        "select-pane": after(lambda: t("select-pane", "-t", panes[-1])),
        "status line": after(lambda: t("set", "-g", "@probe", "v1")),
        "refresh-client -S": after(lambda: t("refresh-client", "-S")),
    }
    cell = after(lambda: resize(100, 31, 16, 36))
    width = t("list-panes", "-t", "z:", "-F", "#{pane_width}").split()[0]
    ordinary["select-pane after the cell change"] = after(lambda: t("select-pane", "-t", panes[0]))
    narrower = after(lambda: resize(90, 31, 16, 36))
    ordinary["status line after the resize"] = after(lambda: t("set", "-g", "@probe", "v2"))
    refresh = after(lambda: t("refresh-client", "-t", t("list-clients", "-F", "#{client_name}")))
    # A client never sent an image: a resize is not a reason to clear it.
    t("new-session", "-d", "-s", "plain", "-x", "100", "-y", "30", "sleep 120")
    t("switch-client", "-t", "=plain")
    t("kill-session", "-t", "=z")
    time.sleep(1)
    os.kill(pid, 9)
    pid, fd = pty.fork()
    if pid == 0:
        fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 31, 100, 1400, 31 * 34))
        os.environ["TERM"] = "xterm-256color"
        os.execv(TMUX, [TMUX, "-L", SOCK, "-f", conf, "attach", "-t", "plain"])
    threading.Thread(target=read, daemon=True).start()
    time.sleep(6.5)
    ordinary["resize with no image ever sent"] = after(lambda: resize(90, 31, 16, 36))
    os.kill(pid, 9)
    tmux("kill-server", check=False)
    for name, out in ordinary.items():
        print(f"{name}: {len(out)} bytes, clears {out.count(b'\x1b[2J')}, images {out.count(b'\x1bP')}")
    for name, out in (("14x34 to 16x36 cell", cell), ("100 to 90 columns", narrower), ("refresh-client", refresh)):
        print(f"{name}: {len(out)} bytes, clears {out.count(b'\x1b[2J')}, images {out.count(b'\x1bP')}, "
              f"image after the clear {clear_then_image(out)}")
    if width != "20":
        raise SystemExit(f"FAIL: the picture's pane is {width} columns after the cell change, not 20")
    # Every step but a status-only refresh makes tmux draw something: no bytes there means nothing was observed
    # (no live client, a wrong target), never that the step sent no clear.
    unseen = [name for name, out in ordinary.items() if not out and name != "refresh-client -S"]
    if unseen:
        raise SystemExit(f"FAIL: nothing was received for {', '.join(unseen)}, so the check observed nothing")
    if any(b"\x1b[2J" in out for out in ordinary.values()):
        raise SystemExit("FAIL: an ordinary redraw cleared the screen")
    if not all(clear_then_image(out) for out in (narrower, cell, refresh)):
        raise SystemExit("FAIL: a size or cell change, or refresh-client, did not clear and then send the image")


check_pixels()
check_covered()
check_no_resend()
check_kept()
check_clear_on_resize()
print("patches verified")
