"""The ``computer.*`` tools: one action per tool, so any model's function calling can drive a desktop.

Coordinates are pixels of the latest screenshot (the actor scales them to the real screen). Every
tool leases ``desktop:<n>``; the actor runs the call on its single worker and returns an
observation after each action. Handlers raise ``NeedsApproval`` when the safety gate says the
founder must see this particular action first, and the runtime calls them again with
``ctx.approved=True`` after the founder says yes.
"""
from __future__ import annotations

from typing import Any

from ff.tools.spec import Hints, ToolContext, ToolSpec

from .actor import MAX_TEXT, DesktopActor
from .backend import BUTTONS, DIRECTIONS

GROUP = "computer"

READ = Hints(read_only=True, destructive=False, idempotent=True, open_world=False)
POINTER = Hints(read_only=False, destructive=False, idempotent=False, open_world=True)
ACTS = Hints(read_only=False, destructive=True, idempotent=False, open_world=True)

_POINT = {
    "type": "array",
    "items": {"type": "integer", "minimum": 0},
    "minItems": 2,
    "maxItems": 2,
}

_OBSERVATION_NOTE = (
    " Returns the new screenshot (PNG, base64) with numbered marks over the controls the "
    "accessibility tree names, the active window, the cursor and the marks list."
)


def _schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = required
    return schema


def _point(description: str) -> dict[str, Any]:
    return {**_POINT, "description": description}


def specs(actor: DesktopActor) -> list[ToolSpec]:
    res = (actor.resource,)

    def screenshot(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return actor.screenshot(ctx)

    def zoom(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return actor.zoom(ctx, args["region"])

    def cursor(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return actor.cursor(ctx)

    def elements(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return actor.elements(ctx, args.get("query"))

    def click(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return actor.click(
            ctx, coordinate=args.get("coordinate"), mark=args.get("mark"),
            button=args.get("button", "left"), count=args.get("count", 1),
            modifiers=args.get("modifiers", []),
        )

    def drag(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return actor.drag(ctx, args["start"], args["end"])

    def move(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return actor.move(ctx, args["coordinate"])

    def scroll(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return actor.scroll(ctx, direction=args["direction"], amount=args.get("amount", 3),
                            coordinate=args.get("coordinate"))

    def type_(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return actor.type(ctx, args["text"])

    def key(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return actor.key(ctx, args["keys"], args.get("repeat", 1))

    def hold_key(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return actor.hold_key(ctx, args["key"], args["seconds"])

    def wait(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return actor.wait(ctx, args["seconds"])

    def open_app(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return actor.open_app(ctx, args["name"])

    return [
        ToolSpec(
            name="computer.screenshot", group=GROUP, tier="T0",
            description=(
                "See the screen. Coordinates for every other computer tool are pixels of this "
                "picture, with (0, 0) at the top left." + _OBSERVATION_NOTE
            ),
            input_schema=_schema({}), handler=screenshot, hints=READ, resources=res,
        ),
        ToolSpec(
            name="computer.zoom", group=GROUP, tier="T0",
            description=(
                "Look closer at part of the screen: region [x0, y0, x1, y1] in screenshot pixels "
                "(x1, y1 exclusive) is returned enlarged. Use it to read small text. Do not click "
                "with coordinates from the zoomed picture."
            ),
            input_schema=_schema({
                "region": {
                    "type": "array", "items": {"type": "integer", "minimum": 0},
                    "minItems": 4, "maxItems": 4,
                    "description": "[x0, y0, x1, y1] in screenshot pixels.",
                },
            }, ["region"]),
            handler=zoom, hints=READ, resources=res,
        ),
        ToolSpec(
            name="computer.cursor", group=GROUP, tier="T0",
            description="Where the mouse pointer is, in screenshot pixels, and whether the desktop is paused.",
            input_schema=_schema({}), handler=cursor, hints=READ, resources=res,
        ),
        ToolSpec(
            name="computer.elements", group=GROUP, tier="T0",
            description=(
                "List the controls the accessibility tree names (buttons, fields, links, menu "
                "items) as numbered marks with role, name and bbox [x, y, width, height] in "
                "screenshot pixels. Optional query keeps marks whose role or name contains every "
                "word. The numbers replace those on earlier screenshots. Empty when the app or "
                "platform exposes no tree."
            ),
            input_schema=_schema({
                "query": {"type": "string", "maxLength": 200, "description": "Words to filter by, e.g. 'save button'."},
            }),
            handler=elements, hints=READ, resources=res,
        ),
        ToolSpec(
            name="computer.click", group=GROUP, tier="T1",
            description=(
                "Click at a screenshot coordinate [x, y] or on a numbered mark from the latest "
                "screenshot; give exactly one of the two. count 2 double-clicks, 3 triple-clicks "
                "(selects a line). modifiers are held during the click (ctrl, alt, shift, super/cmd). "
                "Clicks on send, pay, delete, sign-in, accept-terms or quit controls wait for the "
                "founder's yes." + _OBSERVATION_NOTE
            ),
            input_schema=_schema({
                "coordinate": _point("[x, y] in screenshot pixels."),
                "mark": {"type": "integer", "minimum": 1, "description": "A mark number from the latest screenshot."},
                "button": {"type": "string", "enum": list(BUTTONS), "default": "left"},
                "count": {"type": "integer", "minimum": 1, "maximum": 3, "default": 1},
                "modifiers": {
                    "type": "array", "maxItems": 4, "uniqueItems": True,
                    "items": {"type": "string", "enum": ["ctrl", "alt", "shift", "super", "cmd"]},
                    "default": [],
                },
            }),
            handler=click, hints=ACTS, resources=res,
        ),
        ToolSpec(
            name="computer.drag", group=GROUP, tier="T1",
            description=(
                "Press the left button at start, move to end and release (move a window, select "
                "text, drag a file). Both are [x, y] in screenshot pixels." + _OBSERVATION_NOTE
            ),
            input_schema=_schema({
                "start": _point("[x, y] where the drag starts."),
                "end": _point("[x, y] where the drag ends."),
            }, ["start", "end"]),
            handler=drag, hints=ACTS, resources=res,
        ),
        ToolSpec(
            name="computer.move", group=GROUP, tier="T1",
            description="Move the pointer to [x, y] without clicking (to hover a menu or tooltip)." + _OBSERVATION_NOTE,
            input_schema=_schema({"coordinate": _point("[x, y] in screenshot pixels.")}, ["coordinate"]),
            handler=move, hints=POINTER, resources=res,
        ),
        ToolSpec(
            name="computer.scroll", group=GROUP, tier="T1",
            description=(
                "Scroll with the mouse wheel at [x, y] (default: where the pointer is). amount is "
                "wheel clicks, about three lines each." + _OBSERVATION_NOTE
            ),
            input_schema=_schema({
                "coordinate": _point("[x, y] in screenshot pixels to scroll over."),
                "direction": {"type": "string", "enum": list(DIRECTIONS)},
                "amount": {"type": "integer", "minimum": 1, "maximum": 20, "default": 3},
            }, ["direction"]),
            handler=scroll, hints=POINTER, resources=res,
        ),
        ToolSpec(
            name="computer.type", group=GROUP, tier="T1",
            description=(
                f"Type text (up to {MAX_TEXT} characters) into the focused field, as keystrokes. "
                "Click the field first. A newline presses Enter. Identity and bank numbers are "
                "refused; password fields wait for the founder's yes." + _OBSERVATION_NOTE
            ),
            input_schema=_schema({"text": {"type": "string", "minLength": 1, "maxLength": MAX_TEXT}}, ["text"]),
            handler=type_, hints=ACTS, resources=res,
        ),
        ToolSpec(
            name="computer.key", group=GROUP, tier="T1",
            description=(
                "Press keys or shortcuts: 'enter', 'ctrl+s', 'ctrl+shift+t', 'alt+tab', or several "
                "separated by spaces ('ctrl+a delete'). Names: ctrl, alt, shift, super (cmd), enter, "
                "escape, tab, backspace, delete, home, end, pageup, pagedown, up, down, left, right, "
                "space, f1-f24, or one character. repeat presses the whole sequence again. Quit, "
                "close-window and permanent-delete shortcuts wait for the founder's yes." + _OBSERVATION_NOTE
            ),
            input_schema=_schema({
                "keys": {"type": "string", "minLength": 1, "maxLength": 200},
                "repeat": {"type": "integer", "minimum": 1, "maximum": 100, "default": 1},
            }, ["keys"]),
            handler=key, hints=ACTS, resources=res,
        ),
        ToolSpec(
            name="computer.hold_key", group=GROUP, tier="T1",
            description=(
                "Hold one key down for up to 10 seconds (a long press, moving in a game). To hold "
                "shift or ctrl during a click, use computer.click's modifiers instead." + _OBSERVATION_NOTE
            ),
            input_schema=_schema({
                "key": {"type": "string", "minLength": 1, "maxLength": 20},
                "seconds": {"type": "number", "exclusiveMinimum": 0, "maximum": 10},
            }, ["key", "seconds"]),
            handler=hold_key, hints=POINTER, resources=res,
        ),
        ToolSpec(
            name="computer.wait", group=GROUP, tier="T0",
            description="Wait for the screen to change (a page loading, an app starting), then take a screenshot." + _OBSERVATION_NOTE,
            input_schema=_schema({"seconds": {"type": "number", "minimum": 0, "maximum": 30}}, ["seconds"]),
            handler=wait, hints=READ, resources=res,
        ),
        ToolSpec(
            name="computer.open_app", group=GROUP, tier="T1",
            description=(
                "Start an installed program by name (e.g. 'firefox', 'gedit', 'Calculator' on "
                "macOS). Programs not on the founder's allowed list wait for the founder's yes." + _OBSERVATION_NOTE
            ),
            input_schema=_schema({
                "name": {"type": "string", "minLength": 1, "maxLength": 64, "pattern": r"^[A-Za-z0-9][A-Za-z0-9 ._+\-]*$"},
            }, ["name"]),
            handler=open_app, hints=ACTS, resources=res,
        ),
    ]
