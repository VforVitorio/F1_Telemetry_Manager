"""Check the actual frame argument of each HTTP and MCP agent call."""

import ast
from pathlib import Path

import pytest


def _is_scope_call(node: ast.AST) -> bool:
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_scope_to_race"
    ):
        return False

    state = (
        node.args[1]
        if len(node.args) > 1
        else next((keyword.value for keyword in node.keywords if keyword.arg == "lap_state"), None)
    )
    explicit_gp = next(
        (keyword.value for keyword in node.keywords if keyword.arg == "gp_name"), None
    )
    if explicit_gp is not None and not _is_empty_literal(explicit_gp):
        return True
    if state is None or _is_empty_literal(state):
        return False
    if not isinstance(state, ast.Dict):
        return not isinstance(state, (ast.Constant, ast.List, ast.Tuple, ast.Set))

    session_meta = next(
        (
            value
            for key, value in zip(state.keys, state.values)
            if isinstance(key, ast.Constant) and key.value == "session_meta"
        ),
        None,
    )
    if session_meta is None or _is_empty_literal(session_meta):
        return False
    if not isinstance(session_meta, ast.Dict):
        return True
    gp_name = next(
        (
            value
            for key, value in zip(session_meta.keys, session_meta.values)
            if isinstance(key, ast.Constant) and key.value == "gp_name"
        ),
        None,
    )
    return gp_name is not None and not _is_empty_literal(gp_name)


def _is_empty_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return node.value is None or node.value == ""
    if isinstance(node, ast.Dict):
        return not node.keys
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "dict"
        and not node.args
        and not node.keywords
    )


def _is_scoped(frame: ast.AST, call: ast.Call, parents: dict[ast.AST, ast.AST]) -> bool:
    if _is_scope_call(frame):
        return True
    if not isinstance(frame, ast.Name):
        return False

    statement = parents[call]
    while not isinstance(statement, ast.stmt):
        statement = parents[statement]
    # Accept a local assignment in the same block. A conditional write or a later
    # reassignment in that block cannot establish that the frame is scoped.
    for _, siblings in ast.iter_fields(parents[statement]):
        if not isinstance(siblings, list) or statement not in siblings:
            continue
        for earlier in reversed(siblings[: siblings.index(statement)]):
            if not any(
                isinstance(node, ast.Name)
                and isinstance(node.ctx, (ast.Store, ast.Del))
                and node.id == frame.id
                for node in ast.walk(earlier)
            ):
                continue
            return (
                isinstance(earlier, ast.Assign)
                and isinstance(earlier.targets[0], ast.Name)
                and earlier.targets[0].id == frame.id
                and _is_scope_call(earlier.value)
            )
    return False


def test_every_web_entry_point_scopes_before_calling_an_agent():
    backend = Path(__file__).resolve().parents[1] / "backend"
    examined = 0
    unscoped = []
    for path in (backend / "api/v1/endpoints/strategy.py", backend / "mcp_tools.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call):
                continue
            name = getattr(call.func, "id", getattr(call.func, "attr", ""))
            if not name.endswith("_from_state"):
                continue
            frame = next((kw.value for kw in call.keywords if kw.arg == "laps_df"), None)
            if frame is None and len(call.args) >= 2:
                frame = call.args[1]
            if frame is None and name == "run_pace_agent_from_state":
                continue
            examined += 1
            if frame is None or not _is_scoped(frame, call, parents):
                unscoped.append(f"{path.name}:{call.lineno} {name}")

    assert not unscoped, f"Agent calls without a scoped laps frame: {unscoped}"
    assert examined == 10, (
        f"Expected 10 frame-passing calls, found {examined}; review the call sites"
    )


@pytest.mark.parametrize(
    "expression",
    [
        "_scope_to_race(laps_df, None)",
        "_scope_to_race(laps_df, {})",
        "_scope_to_race(laps_df, dict())",
        "_scope_to_race(laps_df, {'session_meta': {}})",
        "_scope_to_race(laps_df, {'session_meta': None})",
        "_scope_to_race(laps_df, {'session_meta': {'gp_name': ''}})",
        "_scope_to_race(laps_df, {'session_meta': {'gp_name': None}})",
    ],
)
def test_unresolvable_literal_state_does_not_count_as_race_scoping(expression):
    call = ast.parse(expression, mode="eval").body
    assert not _is_scope_call(call)


def test_explicit_gp_can_scope_without_a_lap_state():
    call = ast.parse("_scope_to_race(laps_df, None, gp_name='Lusail')", mode="eval").body
    assert _is_scope_call(call)


def test_tire_range_assigns_a_gp_filtered_decision_prefix_to_the_agent():
    path = Path(__file__).resolve().parents[1] / "backend/api/v1/endpoints/strategy.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    route = next(
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "predict_tire_range"
    )
    frame_assignments = [
        node
        for node in ast.walk(route)
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Attribute)
            and target.attr == "laps_df"
            and isinstance(target.value, ast.Name)
            and target.value.id == "agent"
            for target in node.targets
        )
    ]
    assert len(frame_assignments) == 1
    frame = frame_assignments[0].value
    assert ast.unparse(frame) == "_decision_weather_frame(observed, request.driver, lap, request.year)"
    prefix = next(
        node for node in ast.walk(route)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "observed" for target in node.targets)
    )
    assert ast.unparse(prefix.value) == "_observed_laps(gp_df, lap, request.year)"

    race_assignments = [
        node
        for node in ast.walk(route)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "gp_df" for target in node.targets)
    ]
    assert len(race_assignments) == 1
    race_filter = ast.unparse(race_assignments[0].value)
    assert "GP_Name" in race_filter
    assert "_resolve_gp_key" in race_filter
    assert "request.gp" in race_filter
    assert race_assignments[0].lineno < prefix.lineno < frame_assignments[0].lineno
