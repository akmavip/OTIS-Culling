"""Bounded in-memory versioned metrics snapshots, not source photo storage."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class MetricsKey:
    asset_id: str
    fingerprint: str
    decoder_version: str
    model_version: str


class MetricsCache:
    def __init__(self,max_items:int=10000):
        self._entries=OrderedDict()
        self.max_items=max(1,max_items)

    def get(self,key:MetricsKey):
        result=self._entries.get(key)
        if result is not None:
            self._entries.move_to_end(key)
        return result

    def put(self,key:MetricsKey,value:Any):
        self._entries[key]=value
        self._entries.move_to_end(key)
        while len(self._entries)>self.max_items:
            self._entries.popitem(last=False)

    def invalidate(self,asset_id:str):
        for key in tuple(self._entries):
            if key.asset_id==asset_id:
                del self._entries[key]

    def __len__(self):
        return len(self._entries)
