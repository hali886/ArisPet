"""Short, non-looping reactions layered over the selected idle/work scene."""
from dataclasses import dataclass
import time


REACTIONS = {
    'poke': {'label': '戳一下', 'duration': 2.4, 'priority': 30, 'cooldown': 2.5},
    'celebrate': {'label': '开心庆祝', 'duration': 3.2, 'priority': 40, 'cooldown': 4},
    'error': {'label': '失落一下', 'duration': 3.0, 'priority': 50, 'cooldown': 4},
    'drink': {'label': '喝口水', 'duration': 4.4, 'priority': 10, 'cooldown': 900},
    'stretch': {'label': '伸个懒腰', 'duration': 4.8, 'priority': 10, 'cooldown': 1200},
    'think': {'label': '思考片刻', 'duration': 3.8, 'priority': 10, 'cooldown': 600},
}


def scene_for(state):
    return 'work' if state == 'work' or state.endswith('_work') else 'idle'


@dataclass(frozen=True)
class Reaction:
    name: str
    base: str
    started: float
    ends: float

    @property
    def clip(self):
        return self.name + '_' + self.base


class ReactionController:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.active = None
        self.last_started = {}

    def current(self):
        if self.active and self.clock() >= self.active.ends:
            self.active = None
        return self.active

    def start(self, name, base, explicit=False):
        if name not in REACTIONS:
            return None
        now = self.clock()
        spec = REACTIONS[name]
        previous = self.current()
        if not explicit:
            if now - self.last_started.get(name, float('-inf')) < spec['cooldown']:
                return None
            if previous and spec['priority'] <= REACTIONS[previous.name]['priority']:
                return None
        self.active = Reaction(name, scene_for(base), now, now + spec['duration'])
        self.last_started[name] = now
        return self.active

    def cancel(self):
        self.active = None

    def visual_state(self, base):
        active = self.current()
        return active.clip if active else base
