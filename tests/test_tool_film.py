"""The check of the film: how long the picture stands still. The clips are made here, in seconds, and pay nothing."""

import re
import shutil
import subprocess

import pytest

from scripts import check_film

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")
MOVING = "testsrc2=s=640x480:r=30:d=2,noise=alls=30:all_seed=7"


def clip(path, graph):
    """Encoded like the film, so with a picture drawn anew every 250 frames."""
    x264 = ["-c:v", "libx264", "-crf", "20", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-filter_complex", graph, "-map", "[v]", *x264, path], check=True)
    return path


def look(film):
    said = check_film.look_for_stills(film)
    seconds = float(
        check_film.run("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", film).stdout
    )
    return said, [end - start for start, end in check_film.stills(said, check_film.redrawn(film), seconds)]


@needs_ffmpeg
@pytest.mark.parametrize("after", [True, False], ids=["then it moves", "until the end"])
def test_fifteen_still_seconds_are_one_still_though_key_frames_fall_into_them(tmp_path, after):
    still = f"{MOVING},tpad=stop_mode=clone:stop_duration=15"
    graph = f"{still}[a];{MOVING}[b];[a][b]concat[v]" if after else f"{still}[v]"
    said, found = look(clip(tmp_path / "still.mp4", graph))
    assert len(found) == 1 and found[0] == pytest.approx(15, abs=0.5)
    assert found[0] > check_film.MOST_FROZEN_S
    assert len(re.findall("freeze_start", said)) > 1, "no key frame broke this still, so the test shows nothing"


@needs_ffmpeg
def test_a_movement_between_two_stills_keeps_them_apart(tmp_path):
    """Two pictures, five seconds each: the second one comes at once, as a page does after a press."""
    one = "color=white:s=640x480:r=30:d=5,drawbox=x=40:y=40:w=60:h=60:c=black:t=fill"
    two = "color=white:s=640x480:r=30:d=5,drawbox=x=400:y=300:w=60:h=60:c=black:t=fill"
    _, found = look(clip(tmp_path / "two.mp4", f"{one}[a];{two}[b];[a][b]concat[v]"))
    assert found == [pytest.approx(5, abs=0.1)] * 2


@pytest.mark.parametrize("cut", ["8.333333", "8.33333", "105.833333", "105.833"])
def test_a_key_frame_is_found_however_many_digits_ffmpeg_writes(cut):
    """Version 6 writes six digits, version 9 six decimals; ffprobe gives the key frame with six decimals in both."""
    key = {"8": 8.333333, "105": 105.833333}[cut.split(".")[0]]
    said = f"freeze_start: 2.5 freeze_end: {cut} freeze_start: {cut} freeze_end: 110"
    assert check_film.stills(said, [key], 120) == [[2.5, 110]]
    assert len(check_film.stills(said, [], 120)) == 2, "without a key frame there the picture did change"


def test_the_limit_is_seven_seconds():
    assert check_film.MOST_FROZEN_S == 7
