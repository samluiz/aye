"""List and operate the controls of the active window through AT-SPI.

Runs as its own process with the system Python, which has the GObject bindings that the
vox2ai environment does not. It reads one JSON request per line and answers the same way.
Only accessibility.py starts it.
"""

import json
import sys
import time
from typing import Any

_MAX_NODES, _MAX_SECONDS, _MAX_LINES = 4000, 3.0, 220
_WINDOWS = {"frame", "dialog", "window", "alert", "file chooser"}
_CONTROLS = {
    "button", "push button", "toggle button", "check box", "radio button", "switch", "entry",
    "password text", "link", "menu item", "check menu item", "radio menu item", "combo box",
    "page tab", "list item", "tree item", "spin button", "slider", "menu", "text", "option",
}  # fmt: skip
_TEXTS = {"label", "static", "heading"}
_CLICKS = ("click", "press", "activate", "jump", "switch", "open", "toggle", "check", "select")
# Web pages put fields inside labels, and close buttons inside tabs.
_WITH_CONTROLS_INSIDE = {"menu", "list item", "tree item", "combo box", "page tab"}


def repeats(text: str, lines: list[str]) -> bool:
    """Return True when one of the last lines already says *text*."""
    return any(text in line for line in lines[-2:])


class Helper:
    def __init__(self, atspi: Any) -> None:
        self.atspi = atspi
        self.ids: dict[Any, int] = {}
        self.nodes: dict[int, Any] = {}

    def active_window(self) -> tuple[Any, Any]:
        desktop = self.atspi.get_desktop(0)
        for i in range(desktop.get_child_count()):
            app = desktop.get_child_at_index(i)
            if app is None or app.get_name() == "gnome-shell":
                continue
            for j in range(app.get_child_count()):
                window = app.get_child_at_index(j)
                if window is None or window.get_role_name() not in _WINDOWS:
                    continue
                if window.get_state_set().contains(self.atspi.StateType.ACTIVE):
                    return app, window
        return None, None

    def text(self, node: Any, limit: int = 200) -> str:
        if node.get_text_iface() is None:
            return ""
        # Firefox returns nothing when the end is past the text.
        end = min(limit, self.atspi.Text.get_character_count(node))
        return str(self.atspi.Text.get_text(node, 0, end)).replace("\ufffc", "").strip()

    def identify(self, node: Any) -> int:
        if node not in self.ids:
            self.ids[node] = len(self.ids) + 1
            self.nodes[self.ids[node]] = node
        return self.ids[node]

    def describe(self, node: Any, role: str, states: Any) -> str:
        """Return one line for a control or a text, or an empty string to skip it."""
        kinds = self.atspi.StateType
        name = " ".join((node.get_name() or "").split())[:100]
        if role in _TEXTS:
            name = name or " ".join(self.text(node).split())
            return f'text "{name}"' if name else ""
        editable = role != "password text" and states.contains(kinds.EDITABLE)
        if role == "text" and not editable:
            name = name or " ".join(self.text(node).split())
            return f'text "{name}"' if name else ""
        name = name or (node.get_description() or "")[:100]
        if not name and not editable and role != "password text":
            return ""
        line = f'[{self.identify(node)}] {role} "{name}"'
        if role == "password text":
            return line + " (only the user may fill this)"
        if editable:
            line += f" = {json.dumps(' '.join(self.text(node, 300).split()), ensure_ascii=False)}"
        flags = {
            "checked": kinds.CHECKED, "pressed": kinds.PRESSED, "selected": kinds.SELECTED,
            "expanded": kinds.EXPANDED, "focused": kinds.FOCUSED,
        }  # fmt: skip
        on = [flag for flag, state in flags.items() if states.contains(state)]
        if not states.contains(kinds.SENSITIVE) and not states.contains(kinds.ENABLED):
            on.append("disabled")
        return line + (f" ({', '.join(on)})" if on else "")

    def read(self) -> dict[str, Any]:
        app, window = self.active_window()
        if window is None:
            return {"error": "No active window exposes its controls."}
        lines: list[str] = []
        stack, seen, start = [window], 0, time.monotonic()
        controls, cut = 0, False
        while stack:
            if seen >= _MAX_NODES or len(lines) >= _MAX_LINES:
                cut = True
                break
            if time.monotonic() - start > _MAX_SECONDS:
                cut = True
                break
            node = stack.pop()
            seen += 1
            try:
                states, role = node.get_state_set(), node.get_role_name()
                if node is not window and not states.contains(self.atspi.StateType.SHOWING):
                    continue
                line = self.describe(node, role, states) if role in _CONTROLS | _TEXTS else ""
                if line and not (role in _TEXTS and repeats(line[6:-1], lines)):
                    lines.append(line)
                    controls += line.startswith("[")
                    if line.startswith("[") and role not in _WITH_CONTROLS_INSIDE:
                        continue  # The children only repeat the label.
                for k in reversed(range(min(node.get_child_count(), 300))):
                    child = node.get_child_at_index(k)
                    if child is not None:
                        stack.append(child)
            except Exception:  # The control disappeared while it was read.
                continue
        unique = [line for i, line in enumerate(lines) if i == 0 or line != lines[i - 1]]
        return {
            "app": app.get_name(),
            "title": window.get_name(),
            "lines": unique,
            "controls": controls,
            "cut": cut,
        }

    def node(self, number: int) -> Any:
        node = self.nodes.get(number)
        if node is None:
            raise ValueError(f"There is no control {number}. Read the window again.")
        states = node.get_state_set()
        if states.contains(self.atspi.StateType.DEFUNCT):
            raise ValueError(f"Control {number} is gone. Read the window again.")
        return node

    def name(self, number: int) -> dict[str, Any]:
        node = self.node(number)
        return {
            "name": node.get_name() or node.get_description() or "",
            "role": node.get_role_name(),
        }

    def press(self, number: int) -> dict[str, Any]:
        node = self.node(number)
        action = node.get_action_iface()
        names = [action.get_action_name(i) for i in range(action.get_n_actions())] if action else []
        for wanted in _CLICKS:
            for i, name in enumerate(names):
                if name.lower().startswith(wanted):
                    action.do_action(i)
                    return {"pressed": True}
        if not self.focus(node):
            raise ValueError(f"Control {number} cannot be pressed this way. Use screen and mouse.")
        return {"pressed": False}  # It has the focus now, so a key can press it.

    def focus(self, node: Any) -> bool:
        try:
            if node.grab_focus():
                return True
        except Exception:  # Some toolkits do not support moving the focus.
            pass
        return bool(node.get_state_set().contains(self.atspi.StateType.FOCUSED))

    def shows(self, node: Any, text: str) -> bool:
        wanted = " ".join(text.split())[:100]
        for _ in range(6):
            if " ".join(self.text(node).split())[:100] == wanted:
                return True
            time.sleep(0.05)
        return False

    def fill(self, number: int, text: str) -> dict[str, Any]:
        node = self.node(number)
        if node.get_role_name() == "password text":
            raise ValueError("Only the user may fill a password. Use wait_for_user.")
        if node.get_editable_text_iface() is None:
            raise ValueError(f"Control {number} is not a text field.")
        focused = self.focus(node)
        try:
            filled = self.atspi.EditableText.set_text_contents(node, text)
            # Firefox can accept this and leave the field as it was.
            filled = filled and self.shows(node, text)
        except Exception:  # Some editors only accept typing.
            filled = False
        if not filled and not focused:
            raise ValueError(f"Control {number} did not accept the text. Click it and type.")
        return {"filled": bool(filled)}


def main() -> None:
    try:
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi

        Atspi.init()
        Atspi.set_timeout(800, 2000)
    except (ImportError, ValueError):
        print(json.dumps({"error": "unavailable"}), flush=True)
        return
    helper = Helper(Atspi)
    print(json.dumps({"ready": True}), flush=True)
    for line in sys.stdin:
        request = json.loads(line)
        try:
            operation = request.pop("do")
            if operation not in {"read", "name", "press", "fill"}:
                raise ValueError("Unknown request")
            reply = getattr(helper, operation)(**request)
        except Exception as exc:
            reply = {"error": str(exc)[:200]}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
