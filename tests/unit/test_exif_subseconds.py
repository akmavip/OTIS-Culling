from pathlib import Path

from PIL import Image

from otis_culling.sources.exif import inspect_jpeg


def _jpeg(path, subsec=None):
    exif = Image.Exif()
    ifd = exif.get_ifd(34665)
    ifd[36867], ifd[36881] = "2026:11:01 10:00:00", "+07:00"
    if subsec is not None:
        ifd[37521] = subsec
    Image.new("RGB", (8, 8)).save(path, exif=exif)
    return Path(path)


def test_subseconds_added(tmp_path):
    whole = inspect_jpeg(_jpeg(tmp_path / "a.jpg"), 0).captured_at_utc.timestamp()
    assert inspect_jpeg(_jpeg(tmp_path / "b.jpg", "45"), 0).captured_at_utc.timestamp() == whole + .45
    assert inspect_jpeg(_jpeg(tmp_path / "c.jpg", "7"), 0).captured_at_utc.timestamp() == whole + .7
    assert inspect_jpeg(_jpeg(tmp_path / "d.jpg", " x "), 0).captured_at_utc.timestamp() == whole
