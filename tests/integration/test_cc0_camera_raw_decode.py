"""CM03: real camera RAW coverage using external CC0 files + pinned checksums.

Input files are kept in an ignored research directory, never committed.
Public source: github.com/tellodaniel/revelraw-sample-raw-files (CC0).
"""
from hashlib import sha256
from pathlib import Path

import pytest
from otis_culling.sources.raw_decoder import RawDecoder
from otis_culling.domain.contracts import RGBImage


ROOT=Path(__file__).resolve().parents[2]/".superpowers"/"cc0_camera_raw"
KNOWN=("Canon-EOS-R.CR3","Canon-5D-Mark-IV.CR2","Ricoh-GR-III.DNG",
       "Nikon-Z6.NEF","Sony-a7III.ARW","Fujifilm-X-T4.RAF")


def _checksum(name):
    mapping={}
    for row in (ROOT/"SHA256SUMS.txt").read_text(encoding="ascii").splitlines():
        checksum,filename=row.split(None,1)
        mapping[filename.strip()]=checksum
    return mapping[name]


@pytest.mark.parametrize("filename",KNOWN)
def test_real_cc0_camera_raw_decode_and_original_integrity(filename):
    file=ROOT/filename
    if not file.is_file() or not (ROOT/"SHA256SUMS.txt").is_file():
        pytest.skip("CC0 camera fixture not downloaded on this machine")
    expected=_checksum(filename)
    assert sha256(file.read_bytes()).hexdigest()==expected
    result=RawDecoder().decode_preview(file,max_side=512)
    assert isinstance(result,RGBImage),result
    assert 32<result.width<=512
    assert 32<result.height<=512
    assert len(result.rgb24_bytes)==result.width*result.height*3
    assert len(set(result.rgb24_bytes))>20
    assert sha256(file.read_bytes()).hexdigest()==expected
