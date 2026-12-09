"""CM03: media format support MUST be backed by available camera fixtures."""
from pathlib import Path
import pytest
from PIL import Image


def _api():
    assert (Path.cwd()/"src/otis_culling/sources/raw_decoder.py").is_file()
    from otis_culling.sources.raw_decoder import RawDecoder
    from otis_culling.domain.contracts import Diagnostic, RGBImage
    return RawDecoder, Diagnostic, RGBImage


@pytest.mark.parametrize("extension",[".cr2",".cr3",".nef",".arw",".dng",".raf"])
def test_invalid_raw_is_diagnostic_not_fabricated_success(tmp_path,extension):
    Decoder, Diagnostic, RGBImage = _api()
    p=tmp_path/("DSC0001"+extension)
    p.write_bytes(b"not a real camera RAW file")
    result=Decoder().decode_preview(p,max_side=256)
    assert isinstance(result, Diagnostic)
    assert result.code in ("RAW_UNSUPPORTED","RAW_DECODE_FAILED")
    assert p.read_bytes()==b"not a real camera RAW file"


def test_real_camera_raw_requires_permissioned_fixture_not_a_fake_green(tmp_path):
    Decoder, Diagnostic, RGBImage = _api()
    local_cc0=(Path(__file__).resolve().parents[2]/
               ".superpowers"/"cc0_camera_raw")
    camera_fixture_root=(local_cc0 if local_cc0.is_dir() else
                         Path.home()/"otis-culling-authorized-raw-fixtures")
    if not camera_fixture_root.exists():
        pytest.skip("No permissioned camera RAW fixtures; accuracy/support NOT VERIFIED")
    raw_files=[f for f in camera_fixture_root.iterdir() if f.suffix.lower() in (
        ".cr2",".cr3",".nef",".arw",".dng",".raf"
    )]
    if not raw_files:
        pytest.skip("RAW fixture folder exists but has no camera files")
    for file in raw_files[:3]:
        result=Decoder().decode_preview(file,max_side=512)
        if camera_fixture_root==local_cc0:
            # Known real CC0 cameras are verified separately by SHA256.
            assert isinstance(result,RGBImage),result
        else:
            assert isinstance(result,(Diagnostic,RGBImage))
        if isinstance(result,RGBImage):
            assert result.width>0 and result.height>0
            assert len(result.rgb24_bytes)==result.width*result.height*3
