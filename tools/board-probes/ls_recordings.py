"""List /root/recordings from the MaixVision IDE, .part files included.

Run this after stopping main.py. The control page deliberately hides .part
files -- a half-written recording must never look downloadable -- so it is the
one thing the UI cannot tell you, and the one thing worth checking after a
crash: an unfinalised .part means the tracking loop's finally block never ran.
"""

import os

RECORD_DIR = "/root/recordings"


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.1f %s" % (n, unit)
        n /= 1024.0
    return "%d B" % n


def main() -> None:
    if not os.path.isdir(RECORD_DIR):
        print("%s does not exist -- main.py has never recorded here" % RECORD_DIR)
        return

    names = sorted(os.listdir(RECORD_DIR))
    if not names:
        print("%s is empty" % RECORD_DIR)
        return

    unfinished = 0
    for name in names:
        path = os.path.join(RECORD_DIR, name)
        size = os.path.getsize(path)
        flag = ""
        if name.endswith(".part"):
            unfinished += 1
            flag = "   <-- UNFINALISED"
        elif size == 0:
            flag = "   <-- EMPTY"
        print("%-24s %10s%s" % (name, human(size), flag))

    st = os.statvfs(RECORD_DIR)
    print("\n%d file(s), %s free" % (len(names), human(st.f_bavail * st.f_frsize)))
    if unfinished:
        print("WARNING: %d unfinalised .part file(s) -- the recorder did not "
              "close cleanly. Rename to .mjpeg; the footage is still playable."
              % unfinished)


if __name__ == "__main__":
    main()
