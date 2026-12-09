from hashlib import sha256
from types import SimpleNamespace
from PIL import Image, ImageDraw
from otis_culling.culling.source_detail import check_source_detail


def item(path):
    return SimpleNamespace(asset=SimpleNamespace(path=path,media_type='OTHER'),
                           source_fingerprints={str(path):{'sha256':sha256(path.read_bytes()).hexdigest()}})


def test_small_mark_in_same_thumbnail_cell_preserves_a_product_variant(tmp_path):
    variants=[]
    for i,segment in enumerate(((10,15,24,15),(17,8,17,22),(10,15,24,15))):
        image=Image.new('RGB',(1024,1024),'white')
        ImageDraw.Draw(image).line(segment,fill='black',width=2)
        path=tmp_path/f'part-{i}.png';image.save(path)
        variants.append(item(path))
    assert check_source_detail(variants[0],variants[1]) is False
    assert check_source_detail(variants[0],variants[2]) is True
