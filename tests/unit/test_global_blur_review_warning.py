"""CM07: global blur is an abstaining review hint, never a face blur claim."""
import cv2
import numpy as np

from otis_culling.media.global_blur import measure_global_blur


def _texture_and_blur():
    rng=np.random.default_rng(20261121)
    coarse=rng.integers(20,235,size=(12,18),dtype=np.uint8)
    pattern=cv2.resize(coarse,(384,256),interpolation=cv2.INTER_NEAREST)
    # Preserve broad recognizable structure after defocus: a totally
    # flattened Gaussian-noise frame is UNKNOWN, not evidence of defocus.
    sharp=np.stack([pattern]*3,axis=-1)
    soft=cv2.GaussianBlur(sharp,(0,0),sigmaX=9.0)
    return sharp,soft


def test_texture_blur_is_suspected_without_auto_rejection():
    sharp,soft=_texture_and_blur()
    clean=measure_global_blur(sharp,67)
    hazy=measure_global_blur(soft,67)
    assert clean.status=="OK"
    assert hazy.status=="SUSPECTED",hazy
    assert hazy.issue_code=="BLUR_SUSPECTED_GLOBAL"
    assert not hazy.auto_reject
    assert hazy.laplacian_variance < clean.laplacian_variance


def test_flat_dark_and_linear_gradient_abstain_instead_of_false_blur():
    gray=np.zeros((270,430,3),dtype=np.uint8)
    slope=np.tile(np.linspace(40,180,430,dtype=np.uint8),(270,1))
    gradient=np.repeat(slope[:,:,None],3,axis=2)
    for image in (gray,gradient):
        result=measure_global_blur(image,67)
        assert result.status=="UNKNOWN"
        assert result.issue_code is None
        assert not result.auto_reject


def test_sensitivity_zero_disables_suspected_global_blur():
    _,soft=_texture_and_blur()
    result=measure_global_blur(soft,0)
    assert result.status=="DISABLED"
    assert result.issue_code is None
