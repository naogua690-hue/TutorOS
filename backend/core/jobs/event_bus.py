import asyncio

from .models import SSEEvent


class InMemoryEventBus:
    def __init__(self):
        self.subscribers: dict[str, set[asyncio.Queue]] = {}

    def subscribe(self, job_id):
        queue = asyncio.Queue(maxsize=256)
        self.subscribers.setdefault(job_id, set()).add(queue)
        return queue

    def unsubscribe(self, job_id, queue):
        group = self.subscribers.get(job_id)
        if group is not None:
            group.discard(queue)
            if not group:
                del self.subscribers[job_id]

    def publish(self, job_id, event_type, data):
        frame = SSEEvent(event_type=event_type, data=data)
        for queue in self.subscribers.get(job_id, ()):
            if queue.full():
                retained = []
                dropped = False
                while not queue.empty():
                    old = queue.get_nowait()
                    if not dropped and old.event_type != "job_finished":
                        dropped = True
                    else:
                        retained.append(old)
                for old in retained:
                    queue.put_nowait(old)
                if not dropped:
                    continue
            queue.put_nowait(frame)

    def close_all(self):
        for group in self.subscribers.values():
            for queue in group:
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)
        self.subscribers.clear()
