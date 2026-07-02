"""One module per screen. Each exposes a `build(page, state) -> ft.Control`
function that app.py mounts into the shared content area; screens don't
know about each other or about navigation - app.py owns that."""
from __future__ import annotations
