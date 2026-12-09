"""GUI fixture (PRD-01 SPK-04, PRD-10 TEST-03): a counter window with an editable text field.

The counter ticks once a second, so a frozen or restarted process shows as a stalled or reset value.
The text field is never saved by the app itself: it stands for unsaved work. Every key and click
goes to an input log. After each change the whole state is written atomically to the file named on
the command line, which is how tests query it without touching the window.

    python counter.py STATE_FILE
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

TITLE = "wd-fixture"


@dataclass
class CounterState:
    pid: int = field(default_factory=os.getpid)
    counter: int = 0
    text: str = ""
    inputs: list[str] = field(default_factory=list)

    def save(self, path: Path) -> None:
        partial = path.with_name(path.name + ".partial")
        partial.write_text(json.dumps(asdict(self)), encoding="utf-8")
        partial.replace(path)

    @classmethod
    def load(cls, path: Path) -> CounterState:
        return cls(**json.loads(path.read_text(encoding="utf-8")))


def main(argv: list[str]) -> int:
    import tkinter as tk

    path = Path(argv[1])
    state = CounterState()
    root = tk.Tk(className=TITLE)
    root.title(TITLE)
    label = tk.Label(root, font=("monospace", 24))
    entry = tk.Entry(root, width=40)
    label.pack(padx=16, pady=8)
    entry.pack(padx=16, pady=8)

    def changed() -> None:
        label.configure(text=str(state.counter))
        state.text = entry.get()
        state.save(path)

    def tick() -> None:
        state.counter += 1
        changed()
        root.after(1000, tick)

    def key(event: tk.Event[tk.Misc]) -> None:
        state.inputs.append(f"key:{event.keysym}")
        root.after_idle(changed)

    def click(event: tk.Event[tk.Misc]) -> None:
        state.inputs.append(f"click:{event.num}")
        changed()

    root.bind_all("<Key>", key)
    root.bind_all("<Button>", click)
    entry.focus_set()
    tick()
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
