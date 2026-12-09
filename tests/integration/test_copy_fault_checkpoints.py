"""CM15: published-but-not-committed dest never masquerades as absent."""
from hashlib import sha256
from otis_culling.transfers.plan import prepare_copy_plan
from otis_culling.transfers.copy_transaction import VerifiedCopyService


def test_postpublish_exception_is_partial_and_never_removes_source(tmp_path):
    root=tmp_path/"original"
    root.mkdir()
    image=root/"portrait.JPG"
    image.write_bytes(b"original photo"*1024)
    expected=sha256(image.read_bytes()).hexdigest()
    dest=tmp_path/"output"
    plan=prepare_copy_plan(root,dest,["portrait.JPG"])
    def inject(stage,member):
        if stage=="PUBLISHED":
            raise RuntimeError("AFTER_PUBLISH_FAILURE")
    result=VerifiedCopyService(tmp_path/"journal",fault_hook=inject).commit(plan)
    assert result.status=="PARTIAL"
    assert result.copied==("portrait.JPG",)
    assert sha256(image.read_bytes()).hexdigest()==expected
    assert sha256((dest/"portrait.JPG").read_bytes()).hexdigest()==expected
    journal=list((tmp_path/"journal").glob("*.jsonl"))
    assert len(journal)==1
    body=journal[0].read_text()
    assert '"stage": "PUBLISHED"' in body
    assert '"stage": "PARTIAL"' in body
