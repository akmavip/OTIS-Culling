from types import SimpleNamespace
from hashlib import sha256

from PIL import Image, ImageCms, ImageDraw
import pytest

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.culling.pixel_identity import _verified_raster
from otis_culling.culling.variants import compare_variants
from otis_culling.engine import PhotoAnalysis, analyze_folder
from otis_culling.sources.fingerprints import capture_source_fingerprints


def portrait():
    image = Image.new('RGB', (240,320), '#86bad4')
    brush = ImageDraw.Draw(image)
    brush.ellipse((65,32,175,180), fill='#edbb94')
    brush.ellipse((90,85,98,90), fill='black')
    brush.ellipse((141,85,149,90), fill='black')
    brush.arc((103,105,140,136), 0, 160, fill='brown', width=3)
    brush.polygon([(38,319),(67,185),(162,178),(214,319)], fill='#438596')
    return image


def write(image, path, comment, *, orientation=1, profile=None):
    exif = Image.Exif()
    exif[274] = orientation
    exif[270] = comment
    image.save(path, exif=exif, icc_profile=profile)


def item(path, companions=()):
    r = PhotoAnalysis(PhotoAsset(path.stem,path,path.parent,path.name,companions=companions),PhotoDecision(path.stem),
                      phash=bytes(32), color_signature=(123.,55.,100.), eye_status='UNKNOWN', face_count=1)
    r.source_fingerprints=capture_source_fingerprints([path,*companions])
    return r


@pytest.mark.parametrize('extension', ['jpg','png'])
def test_metadata_only_portraits_keep_one_without_hand_inference(tmp_path, extension):
    paths = [tmp_path / f'portrait-{i}.{extension}' for i in range(3)]
    image = portrait()
    for i,path in enumerate(paths):
        write(image,path,f'Camera note {i}')
    assert len({sha256(p.read_bytes()).digest() for p in paths})==3
    face = SimpleNamespace(analyze=lambda rgb: {'face_count':1,'eye_status':'UNKNOWN','face_regions':[[.27,.10,.46,.46]]})
    rows = analyze_folder(tmp_path,CullingSettings(workflow_version=3),face_analyzer=face)
    assert all(r.face_count == 1 for r in rows)
    assert len(rows)==3 and len({r.decision.group_id for r in rows})==1
    assert sum(r.decision.is_kept for r in rows)==1
    assert all(r.quality_evidence['burst_v3']['state']=='CONFIRMED' for r in rows)
    before = _verified_raster.cache_info().misses
    for a,b in [(rows[0],rows[1]),(rows[1],rows[2]),(rows[0],rows[2])]:
        assert 'điểm ảnh' in compare_variants(a,b).reason
    assert _verified_raster.cache_info().misses == before


def test_equal_preview_with_different_original_family_requires_review(tmp_path):
    jpeg = tmp_path/'a.jpg'; duplicate = tmp_path/'b.jpg'; changed = tmp_path/'c.jpg'
    image=portrait(); write(image,jpeg,'Original'); duplicate.write_bytes(jpeg.read_bytes()); write(image,changed,'Exported')
    raw_a=tmp_path/'a.cr3'; raw_b=tmp_path/'b.cr3'; raw_a.write_bytes(b'raw one'); raw_b.write_bytes(b'raw two')
    sidecar=tmp_path/'a.xmp'; sidecar.write_bytes(b'<xmp/>')
    a=item(jpeg,(raw_a,)); identical=item(duplicate,(raw_a,))
    assert compare_variants(a,identical).state=='CONFIRMED'
    for b in [item(duplicate,(raw_b,)),item(changed,(sidecar,)),item(changed)]:
        assert compare_variants(a,b).state=='REVIEW'
        assert 'tệp' in compare_variants(a,b).reason


def test_one_changed_finger_pixel_or_rendering_metadata_cannot_use_shortcut(tmp_path):
    image=portrait(); a=tmp_path/'a.png'; b=tmp_path/'b.png'
    write(image,a,'source'); original = item(a)
    for kw in [{'orientation':3},{'profile':ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()}]:
        write(image,b,'copy',**kw)
        assert compare_variants(original,item(b)).state=='REVIEW'
    modified=image.copy(); modified.putpixel((169,241),(2,3,4)); write(modified,b,'new finger position')
    assert compare_variants(original,item(b)).state=='REVIEW'
    write(image,b,'unchanged pose'); other=item(b)
    assert compare_variants(original,other).state=='CONFIRMED'
    write(modified,b,'changed after fingerprint capture')
    assert compare_variants(original,other).state=='REVIEW'

@pytest.mark.parametrize("change_during_read", [False, True])
def test_handle_and_path_timestamps_are_compared_in_their_own_domain(tmp_path, monkeypatch, change_during_read):
    import os
    from otis_culling.culling.pixel_identity import _source_raster

    path = tmp_path / "portrait.png"
    write(portrait(), path, "original")
    record = item(path)
    real_fstat = os.fstat
    observed = []

    def native_handle_stat(fd):
        stat = real_fstat(fd)
        observed.append(fd)
        return SimpleNamespace(st_dev=stat.st_dev, st_ino=stat.st_ino, st_size=stat.st_size,
                               st_mtime_ns=stat.st_mtime_ns,
                               st_ctime_ns=12345 + int(change_during_read and len(observed) > 1))

    monkeypatch.setattr(os, "fstat", native_handle_stat)
    assert (_source_raster(record) is not None) is (not change_during_read)
