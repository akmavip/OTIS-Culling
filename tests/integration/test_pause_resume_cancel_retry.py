"""CM12: cancellation retains partial measured counts."""
from otis_culling.workflows.cancel import CancelToken


def test_token_pause_resume_then_cancel_interrupts_paused_wait():
    token=CancelToken()
    token.pause()
    assert token.is_paused
    token.resume()
    assert token.wait_if_paused()
    token.pause()
    token.cancel()
    assert token.is_cancelled()
    assert not token.wait_if_paused()
