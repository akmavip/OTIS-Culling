from types import SimpleNamespace

from otis_culling.desktop import large_review


class FakeModel:
    def __init__(self, ids):
        self.ids = list(ids)
        self.hidden = set()

    def _visible(self):
        return [i for i in self.ids if i not in self.hidden]

    def visible_index(self, asset_id):
        rows = self._visible()
        return SimpleNamespace(isValid=lambda: asset_id in rows, row=lambda: rows.index(asset_id))

    def rowCount(self):
        return len(self._visible())

    def index(self, row, _col):
        return row

    def get(self, index):
        key = self._visible()[index] if isinstance(index, int) else None
        return None if key is None else SimpleNamespace(asset=SimpleNamespace(asset_id=key),
                                                        decision=SimpleNamespace(override=None),
                                                        status="OK")


def test_decide_moves_to_next_even_when_current_leaves_filter(monkeypatch):
    model = FakeModel(["a", "b", "c"])
    window = SimpleNamespace(model=model)
    window.set_manual_choice = lambda key, keep: model.hidden.add(key)
    page = SimpleNamespace(review=window, active_asset_id="a", refresh=lambda: None)
    monkeypatch.setattr(large_review, "displayed_outcome", lambda record: None)
    large_review.LargeReview._decide(page, True)
    assert page.active_asset_id == "b"
