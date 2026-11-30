# events.py — One hook for pushing live messages (tag reads, activity) to WebSocket clients.
# api.py installs the publisher at startup; worker threads and request handlers call publish().

_publisher = None


def set_publisher(fn) -> None:
    global _publisher
    _publisher = fn


def publish(message: dict) -> None:
    if _publisher:
        _publisher(message)
