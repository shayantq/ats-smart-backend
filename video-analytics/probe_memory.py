"""تشخیص محلی مصرف حافظه؛ آزادسازی آزمایشی فقط پس از تمام اندازه گیری ها انجام می شود."""

import contextlib
import ctypes
import gc
import json
import os
import sys
import tracemalloc

from verify_output import fixture, memory

from app.video_analytics import __main__ as video


def info(n):
    stats = memory()
    stats.update(n=n, heap=round(tracemalloc.get_traced_memory()[0] / 1048576, 3), objs=len(gc.get_objects()))
    print(json.dumps(stats), flush=True)


def profile(mode, runs, reuse):
    assert __debug__ and mode in ("none", "face", "pose", "facepose")
    clip = fixture(False)
    sys.argv = ["video", str(clip), "--fps", "5"]
    if "face" in mode:
        sys.argv.extend(["--face-model", "/models/face_landmarker.task"])
    if "pose" in mode:
        sys.argv.extend(["--pose-model", "/models/pose_landmarker_lite.task"])
    session = video.ModelSession() if reuse else contextlib.nullcontext()
    with open(os.devnull, "w") as silent, session as models:
        for i in range(1, runs + 1):
            with contextlib.redirect_stdout(silent):
                code = video.main(models) if reuse else video.main()
                assert code == 0
            if i == 1:
                tracemalloc.start(1)
            info(i)
            if memory()["memory.current"] > 400:
                break
    info("closed")
    gc.collect()
    info("gc")
    # فقط ابزار تشخیصی در ایمیج لینوکسی؛ مسیر عادی به این فراخوانی نیاز ندارد.
    ctypes.CDLL(None).malloc_trim(0)
    info("trim")


if __name__ == "__main__":
    profile(sys.argv[1], int(sys.argv[2]), sys.argv[3] == "reuse")
