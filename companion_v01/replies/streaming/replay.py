"""Suppress already emitted voice content across recovery stages."""
from __future__ import annotations


class VoiceEventReplay:
    """Suppress a replayed leading stage while retaining positional repetition."""
    def __init__(self):
        self.previous = []
        self.current = []
        self.seen = set()
        self.next_index = 0
        self.delivered = []

    def begin_stage(self):
        if self.current:
            self.previous.append(self.current)
        self.current = []
        self.seen.clear()

    def accept(self, event):
        key = (str(event.get("style") or ""), "".join(str(event.get("text") or "").split()))
        identity = (event.get("index"), key)
        if identity in self.seen:
            return None
        self.seen.add(identity)
        self.current.append(key)
        if any(stage[:len(self.current)] == self.current for stage in self.previous):
            return None
        accepted = {**event, "index": self.next_index}
        self.delivered.append(key)
        self.next_index += 1
        return accepted

    def begin_final(self, events):
        """The canonical reply can span retry stages, excluding tool prefaces."""
        keys = [(str(event.get("style") or ""), "".join(str(event.get("text") or "").split()))
                for event in events]
        prefix = []
        for start in range(len(self.delivered)):
            suffix = self.delivered[start:]
            if keys[:len(suffix)] == suffix:
                prefix = suffix
                break
        self.previous = [prefix] if prefix else []
        self.current = []
        self.seen.clear()
