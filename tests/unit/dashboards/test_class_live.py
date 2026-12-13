"""Class live, built from the example configuration as the build writes it (system design, sections 6.6 and 7.3).

What the class must never see is held on the dashboard's JSON, collapsed rows, hidden queries and
the Student variable included, against a classroom allow-list written here: it is never read from
the module's declarations, so a family added to a query and to the declarations together still
fails it.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from rhi import config as rhi_config
from rhi_common.engine_metrics import Kind, Quantity, metric_names
from rhi_common.pool_config import Pool
from rhi_dashboards import build, check, rules

EXAMPLE = rhi_config.load({"RHI_CONFIG": "example"})
UID = "class-live"

# The classroom allow-list: the series the class may see, by the names a query reads.
STUDENT_SERIES = frozenset(
    {
        "rhi_gateway_student_requests_total",
        "rhi_gateway_student_requests_in_flight",
        "rhi_gateway_student_input_tokens_total",
        "rhi_gateway_student_cached_input_tokens_total",
        "rhi_gateway_student_output_tokens_total",
    }
)
SCALER_GAUGES = frozenset(
    {
        "rhi_scaler_instances_requested",
        "rhi_scaler_instances_waiting",
        "rhi_scaler_instances_starting",
        "rhi_scaler_instances_in_service",
        "rhi_scaler_session_active",
    }
)
DCGM_FIELDS = frozenset({"DCGM_FI_DEV_GPU_UTIL_RATIO", "DCGM_FI_DEV_MEMORY_UTIL_RATIO", "DCGM_FI_DEV_BOARD_POWER_WATTS"})
ENGINE_QUANTITIES = (Quantity.CACHE_USAGE, Quantity.OUTPUT_TOKENS, Quantity.RUNNING_REQUESTS, Quantity.WAITING_REQUESTS)
PROMETHEUS = {"type": "prometheus", "uid": "rhi-prometheus"}
# Every student selector leaves out the empty alias and automation's.
EXCLUSIONS = frozenset({("alias", "!=", ""), ("alias", "!~", "canary|spike-[1-9][0-9]*")})
CHOSEN = ("alias", "=~", "$student")
# The one label that names a student, and the one that names a machine; and the raw identities.
NAMES = frozenset({"alias", "machine4"})
RAW = frozenset({"instance", "gpu", "machine"})
LEGEND_LABEL = re.compile(r"\{\{\s*([^}\s]*)\s*\}\}")
# A field's template reference (`${__field.…}`, `${__series.…}`, `${__data.…}`) and the only ones a
# shown text may use: the field's name, which the transformations below make from a name only, and a name's label.
FIELD_REFERENCE = re.compile(r"__(?:field|series|data)\b[^}:\s]*")
NAMING_REFERENCES = frozenset(
    {"__field.name"} | {f"__field.{labels}.{name}" for labels in ("labels", "formattedLabels") for name in NAMES}
)
# The one way a machine's name is made: the first four characters of its label, and the roster's aliases.
MACHINE4 = ("$1", "machine", "^([0-9a-f]{4}).*$")
ROSTER_ALIAS = re.compile(r"[a-z][a-z0-9_-]{0,31}")
# The Student picker's options are the alias of each result, and nothing else.
PICKED = '/alias="([^"]+)"/'
# The transformations a classroom panel may use; those that name fields name them by a name only.
TRANSFORMATIONS = frozenset({"sortBy", "rowsToFields", "labelsToFields"})
GROUPING = frozenset({"by", "without", "on", "ignoring", "group_left", "group_right"})
# The functions that write a label.
WRITERS = frozenset({"label_replace", "label_join", "count_values"})
# What the Student picker may call: each only passes on, or drops, labels of the series it reads, so
# an option is the alias of a student's series. `vector`, `absent` and the writers make a series or an alias.
PICKER_CALLS = (
    frozenset({"query_result", "max_over_time", "min_over_time", "last_over_time", "present_over_time"})
    | frozenset({"sum", "avg", "min", "max", "count", "group", "topk", "bottomk", "limitk"})
)
# A reference to a variable, as Grafana interpolates it into a query before the query runs, strings
# included. The ones a query may make: Grafana's own time ranges and a regex's capture group, which
# no variable may be named like; and, outside the picker, the Student variable. A reference closed
# right after its name is the plain value; one that holds more (a format, a field path) is not.
REFERENCE = re.compile(r"\$\{\s*(\w+)(\s*\})?|\$(\w+)()|\[\[\s*(\w+)(\s*\]\])?")
GRAFANA_OWN = frozenset(
    {"__range", "__range_s", "__range_ms", "__from", "__to", "__interval", "__interval_ms"}
    | {"__rate_interval", "__rate_interval_ms"}
)
CAPTURE = re.compile(r"\d+")

FIRST_LINE = (
    "Students active, last 5 minutes",
    "Students generating now",
    "Machines in service / booked",
    "Output tokens, time range",
)
# The panels above the pools' rows: the start of each title, its width and its height.
LAYOUT = (
    *((title, 6, 4) for title in FIRST_LINE),
    ("Who's here", 24, 7),
    ("Activity through time", 24, 8),
    ("Output tokens per minute, by student", 12, 8),
    ("Input tokens per minute, by student", 12, 8),
    ("Output per student", 9, 9),
    ("Input per student", 9, 9),
    ("Read from cache", 6, 9),
)
GPU_ROW = (
    ("Allocation", 24, 6),
    ("GPU compute busy", 6, 6),
    ("Memory bandwidth busy", 6, 6),
    ("KV cache in use", 12, 6),
    ("GPU compute busy through time", 12, 7),
    ("Output tokens a second, by machine", 12, 7),
    ("Streams running and waiting", 12, 6),
    ("Board power", 12, 6),
)
MOCK_ROW = (
    ("Allocation", 24, 6),
    ("KV cache in use", 8, 6),
    ("Output tokens a second", 16, 6),
    ("Streams", 24, 6),
)


def built() -> build.Built:
    (one,) = [one for one in build.dashboards(EXAMPLE) if one.uid == UID]
    return one


def sections(document: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, tuple[dict[str, Any], list[dict[str, Any]]]]]:
    """The panels above the first row, and each row by its title with its panels, open or collapsed."""
    top: list[dict[str, Any]] = []
    rows: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    for panel in document["panels"]:
        if panel["type"] == "row":
            rows[panel["title"]] = (panel, list(panel.get("panels") or ()))
        elif rows:
            rows[list(rows)[-1]][1].append(panel)
        else:
            top.append(panel)
    return top, rows


def sizes(panels: list[dict[str, Any]]) -> list[tuple[str, int, int]]:
    return [(panel["title"], panel["gridPos"]["w"], panel["gridPos"]["h"]) for panel in panels]


def laid_out(panels: list[dict[str, Any]], layout: tuple[tuple[str, int, int], ...]) -> bool:
    return len(panels) == len(layout) and all(
        title.startswith(start) and (w, h) == (width, height)
        for (title, w, h), (start, width, height) in zip(sizes(panels), layout, strict=True)
    )


def every_panel(document: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for _, panel in placed(document):
        yield panel


def placed(document: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Each panel, collapsed rows' included, with the title of the row it is in ("" above the first row)."""
    row = ""
    for panel in document.get("panels") or ():
        if panel.get("type") == "row":
            row = panel.get("title") or ""
        yield row, panel
        for inner in panel.get("panels") or ():
            yield row, inner


def student_variable(document: dict[str, Any]) -> dict[str, Any]:
    (variable,) = [one for one in document["templating"]["list"] if one["name"] == "student"]
    return variable


def engine_names(pool: Pool) -> frozenset[str]:
    """The four engine quantities' series, at the row of the pool's engine."""
    names = metric_names(pool.engine)
    return frozenset(names[q] + ("_total" if names[q].kind is Kind.COUNTER else "") for q in ENGINE_QUANTITIES)


def selectors(expression: str) -> list[Any]:
    return list(check._read(expression).selectors)  # The repository's reader of an expression, no rule of its.


def groupings(expression: str) -> Iterator[tuple[str, frozenset[str]]]:
    """Each grouping or matching clause of an expression, with the labels it names."""
    tokens = check._read(expression).tokens
    for at, token in enumerate(tokens[:-1]):
        if token in GROUPING and tokens[at + 1] == "(":
            end = tokens.index(")", at)
            yield token, frozenset(tokens[at + 2 : end : 2])


def renamings(expression: str) -> Iterator[str]:
    """What is wrong with each label a query writes: only a name is ever written, from its own label."""
    read = check._read(expression)
    for call in read.calls:
        if call.function == "label_join":
            yield "joins labels into one"
        if call.function == "count_values":
            yield "writes a label from sample values"
        if call.function != "label_replace":
            continue
        tail = read.tokens[call.end - 7 : call.end]
        if len(tail) != 7 or tail[1::2] != (",", ",", ",") or any(text[0] not in "\"'`" for text in tail[::2]):
            yield "rewrites a label it does not spell out"
            continue
        written, replacement, source, pattern = (check._unquoted(text) for text in tail[::2])
        if written not in NAMES:
            yield f"writes the label {written!r}"
        if written == "machine4" and (replacement, source, pattern) != MACHINE4:
            yield f"writes machine4 from {source!r} by {pattern!r}"
        # A fixed text no student and no automation can hold: a tile's caption, never an alias.
        if written == "alias" and ("$" in replacement or ROSTER_ALIAS.fullmatch(replacement)):
            yield f"writes the alias {replacement!r}"


def interpolations(expression: str) -> frozenset[str]:
    """The variables an expression interpolates, Grafana's own and a capture group left out."""
    named = set()
    for match in REFERENCE.finditer(expression):
        name, closed = next((name, closed) for name, closed in zip(match.groups()[::2], match.groups()[1::2], strict=True) if name)
        # A format writes its own text into the query, whatever the variable's value: `${__from:date:...}`.
        named.add(name if closed is not None else f"{name}, formatted")
    return frozenset(name for name in named - GRAFANA_OWN if not CAPTURE.fullmatch(name))


def literals(expression: str) -> list[str]:
    """The strings of an expression that are no selector's matcher: text a query can return as it is."""
    read = check._read(expression)
    matched = {at for one in read.selectors for at in range(one.start, one.end)}
    return [text for at, text in enumerate(read.tokens) if text[0] in "\"'`" and at not in matched]


def query_of(holder: dict[str, Any]) -> str:
    query = holder.get("query", holder.get("expr", ""))
    return query if isinstance(query, str) else (query or {}).get("query", (query or {}).get("expr", ""))


def unseen(document: dict[str, Any], pools: tuple[Pool, ...]) -> list[str]:
    """Everything of the dashboard the class must never see; none when it holds only what it may."""
    found: list[str] = []
    if document.get("links"):
        found.append("a dashboard link")
    expressions: list[tuple[str, str, Pool | None]] = []

    for variable in document.get("templating", {}).get("list") or ():
        where = f"the variable {variable.get('name')!r}"
        if str(variable.get("name")).startswith("__") or CAPTURE.fullmatch(str(variable.get("name"))):
            found.append(f"{where} is named like Grafana's own or a capture group")
        if variable.get("type") in {"adhoc", "datasource"}:
            found.append(f"{where} lets the viewer pick labels or a data source")
        if variable.get("type") != "query":
            continue
        if variable.get("datasource") != PROMETHEUS:
            found.append(f"{where} names another data source")
        expressions.append((where, query_of(variable), None))
        if variable.get("regex") != PICKED:
            found.append(f"{where} names its options by another label than alias")
        try:
            read = selectors(query_of(variable))
            grouped = list(groupings(query_of(variable)))
            called = {call.function for call in check._read(query_of(variable)).calls}
            written = literals(query_of(variable))
        except ValueError:
            continue  # Reported with the other expressions.
        # An option is the alias of a student's series, never a label a function wrote or a series one made.
        if called & WRITERS:
            found.append(f"{where} offers options a function wrote, by {sorted(called & WRITERS)}")
        if called - PICKER_CALLS:
            found.append(f"{where} offers options of series made by {sorted(called - PICKER_CALLS)}")
        if written:
            found.append(f"{where} offers options a string holds, {written}")
        if "student" in interpolations(query_of(variable)):
            found.append(f"{where} offers options of the variable itself")
        if any(selector.name not in STUDENT_SERIES for selector in read):
            found.append(f"{where} offers options from other series than the students'")
        if any(labels and labels != {"alias"} or kind in {"without", "ignoring"} for kind, labels in grouped):
            found.append(f"{where} offers options grouped by another label than alias")

    for annotation in (document.get("annotations") or {}).get("list") or ():
        where = f"the annotation {annotation.get('name')!r}"
        if annotation.get("datasource") != PROMETHEUS:
            found.append(f"{where} names another data source")
        expressions.append((where, query_of(annotation.get("target") or annotation), None))
        shown = [annotation.get("titleFormat"), annotation.get("textFormat")]
        if any(label not in NAMES for text in shown for label in LEGEND_LABEL.findall(text or "")):
            found.append(f"{where} is titled by another label than a name")
        if set(annotation.get("tagKeys", "").replace(",", " ").split()) - NAMES:
            found.append(f"{where} is tagged by another label than a name")

    rows = {f"Machines · {pool.name}": pool for pool in pools}
    for row, panel in placed(document):
        where = f"panel {panel.get('title')!r}"
        if panel.get("type") != "row" and panel.get("datasource") != PROMETHEUS:
            found.append(f"{where} names another data source")
        if panel.get("links"):
            found.append(f"{where} has a panel link")
        field = panel.get("fieldConfig") or {}
        if (field.get("defaults") or {}).get("links"):
            found.append(f"{where} has a data link")
        for override in field.get("overrides") or ():
            for value in override.get("properties") or ():
                if value.get("id") == "links" and value.get("value"):
                    found.append(f"{where} has a data link")
        # Every text a panel shows of its fields, display names and overrides included.
        for text in strings({"fieldConfig": field, "options": panel.get("options")}):
            references = set(FIELD_REFERENCE.findall(text)) - NAMING_REFERENCES
            if references:
                found.append(f"{where} names a field by {sorted(references)}")
        for transformation in panel.get("transformations") or ():
            raw = RAW & set(strings(transformation.get("options")))
            if raw:
                found.append(f"{where} names a field by {sorted(raw)}")
            if transformation.get("id") not in TRANSFORMATIONS:
                found.append(f"{where} transforms its data by {transformation.get('id')!r}")
            named = named_by(transformation.get("id"), transformation.get("options") or {})
            if named is None or named - NAMES:
                found.append(f"{where} names its fields by labels {sorted(named or ['every one'])}")
        for target in panel.get("targets") or ():
            if target.get("datasource") != PROMETHEUS:
                found.append(f"{where} has a query of another data source")
                continue
            legend = target.get("legendFormat") or ""
            # Without a legend of its own, Grafana names a series by its labels, every one of them.
            if legend.strip() in {"", "__auto"}:
                found.append(f"{where} names its series by all their labels")
            if any(label not in NAMES for label in LEGEND_LABEL.findall(legend)):
                found.append(f"{where} has the legend {legend!r}")
            expressions.append((where, target.get("expr") or "", rows.get(row)))

    for where, expression, pool in expressions:
        # A variable that holds a query can hold any one: only the Student variable's options are held here.
        interpolated = interpolations(expression) - {"student"}
        if interpolated:
            found.append(f"{where} interpolates the variables {sorted(interpolated)}")
        try:
            read = selectors(expression)
            found.extend(f"{where} {problem}" for problem in renamings(expression))
        except ValueError:
            found.append(f"{where} has a query that cannot be read")
            continue
        for selector in read:
            # An engine's series only in the row of its pool, and of that pool: what a matcher names never moves it.
            on_its_row = pool is not None and selector.name in engine_names(pool)
            if on_its_row and ("pool", "=", pool.name) not in selector.matchers:
                found.append(f"{where} reads {selector.name} of another pool than its row's")
            if selector.name not in STUDENT_SERIES | SCALER_GAUGES | DCGM_FIELDS and not on_its_row:
                found.append(f"{where} queries {selector.name}")
            if selector.name in STUDENT_SERIES and not EXCLUSIONS <= selector.matchers:
                found.append(f"{where} reads {selector.name} without the exclusions")
    return found


def named_by(kind: object, options: dict[str, Any]) -> frozenset[str] | None:
    """The labels a transformation names fields by; None when it makes a field of every label."""
    if kind == "rowsToFields":
        mappings = options.get("mappings") or ()
        return frozenset(one.get("fieldName") for one in mappings if one.get("handlerKey") == "field.name")
    if kind == "labelsToFields":
        kept = frozenset(options.get("keepLabels") or ())
        return (kept | {options["valueLabel"]} if options.get("valueLabel") else kept) or None
    return frozenset()


def strings(value: object) -> Iterator[str]:
    """Every string of a JSON value, its keys included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def test_the_dashboard_reads_the_last_hour_every_30_seconds_with_the_student_variable() -> None:
    document = built().document()
    assert (document["uid"], document["title"]) == (UID, "Class live")
    assert document["time"] == {"from": "now-1h", "to": "now"}
    assert document["refresh"] == "30s"
    variable = student_variable(document)
    assert (variable["type"], variable["label"], variable["datasource"]) == ("query", "Student", PROMETHEUS)
    assert variable["multi"] and variable["includeAll"]


def test_the_first_line_is_the_four_stats_then_the_student_panels_as_laid_out() -> None:
    top, _ = sections(built().document())
    assert [(panel["type"], panel["title"], panel["gridPos"]["y"]) for panel in top[:4]] == [
        ("stat", title, 0) for title in FIRST_LINE
    ]
    assert laid_out(top, LAYOUT), sizes(top)


def test_each_pool_has_its_row_and_only_the_default_pool_s_is_open() -> None:
    _, rows = sections(built().document())
    assert list(rows) == [f"Machines · {pool.name}" for pool in EXAMPLE.pools] == [
        "Machines · coursework",
        "Machines · mock",
    ]
    assert EXAMPLE.default_pool == "coursework"
    open_rows = [title for title, (row, _) in rows.items() if not row["collapsed"]]
    assert open_rows == ["Machines · coursework"]
    assert not rows["Machines · coursework"][0].get("panels")
    assert laid_out(rows["Machines · coursework"][1], GPU_ROW), sizes(rows["Machines · coursework"][1])
    assert laid_out(rows["Machines · mock"][1], MOCK_ROW), sizes(rows["Machines · mock"][1])


def test_the_student_variable_narrows_the_student_panels_and_never_the_machine_panels() -> None:
    top, rows = sections(built().document())
    machines = [panel for _, (_, panels) in rows.items() for panel in panels]
    machines += [panel for panel in top if panel["title"] == "Machines in service / booked"]
    for panel in top:
        for target in panel["targets"]:
            students = [one for one in selectors(target["expr"]) if one.name in STUDENT_SERIES]
            assert all(CHOSEN in one.matchers for one in students), panel["title"]
            assert bool(students) is (panel not in machines), panel["title"]
    assert "$student" not in str(machines)


def test_the_dashboard_holds_only_what_the_class_may_see() -> None:
    one = built()
    document = one.document()
    assert unseen(document, EXAMPLE.pools) == []
    assert check.violations(document, one.metrics, EXAMPLE.pools) == []


def in_a_collapsed_row(document: dict[str, Any], title: str = "") -> dict[str, Any]:
    """A panel of the mock pool's row, which is collapsed: the first, or the first whose title starts so."""
    row = next(panel for panel in document["panels"] if panel["title"] == "Machines · mock")
    assert row["collapsed"]
    return next(panel for panel in row["panels"] if panel["title"].startswith(title))


def hidden_cloudwatch_query(document: dict[str, Any]) -> None:
    source = {"type": "cloudwatch", "uid": rules.CLOUDWATCH_UID}
    in_a_collapsed_row(document)["targets"].append({"refId": "Z", "hide": True, "datasource": source})


def family_outside_the_allow_list(document: dict[str, Any]) -> None:
    expr = 'sum by (alias) (rhi_gateway_student_errors_total{alias!="", alias!~"canary|spike-[1-9][0-9]*"})'
    target = {"refId": "Z", "datasource": PROMETHEUS, "expr": expr, "legendFormat": "{{alias}}"}
    in_a_collapsed_row(document)["targets"].append(target)


def series_of_hosts(document: dict[str, Any]) -> None:
    """The class sees nothing of the agent hosts (agent hosts, section 6.6), even by a name."""
    expr = 'sum by (alias) (rhi_hosts_student_hosts{alias!="", alias!~"canary|spike-[1-9][0-9]*"})'
    target = {"refId": "Z", "datasource": PROMETHEUS, "expr": expr, "legendFormat": "{{alias}}"}
    in_a_collapsed_row(document)["targets"].append(target)


def unrestricted_picker(document: dict[str, Any]) -> None:
    variable = student_variable(document)
    variable["query"] = variable["query"].replace('alias!="", alias!~"canary|spike-[1-9][0-9]*"', 'alias=~".+"')


def picker_offering_an_excluded_alias(document: dict[str, Any]) -> None:
    variable = student_variable(document)
    offered = 'label_replace(vector(1), "alias", "canary", "", ".*")'
    variable["query"] = variable["definition"] = f"{variable['query'][:-1]} or on (alias) {offered})"


def query_of_an_annotation(document: dict[str, Any]) -> None:
    target = {"refId": "Z", "expr": "rhi_gateway_student_errors_total > 0"}
    annotation = {"name": "Errors", "enable": True, "hide": True, "datasource": PROMETHEUS, "target": target}
    document["annotations"] = {"list": [annotation]}


def hidden_variable(document: dict[str, Any]) -> None:
    query = "query_result(rhi_gateway_student_errors_total)"
    document["templating"]["list"].append(
        {"name": "errors", "type": "query", "hide": 2, "datasource": PROMETHEUS, "query": query, "regex": ""}
    )


def series_named_by_all_their_labels(document: dict[str, Any]) -> None:
    in_a_collapsed_row(document)["targets"][0]["legendFormat"] = ""


def machine4_of_the_full_machine(document: dict[str, Any]) -> None:
    target = next(one for one in in_a_collapsed_row(document, "Output tokens a second")["targets"])
    target["expr"] = f'label_replace(({target["expr"]}), "machine4", "$1", "machine", "(.*)")'


def legend_of_the_instance(document: dict[str, Any]) -> None:
    in_a_collapsed_row(document)["targets"][0]["legendFormat"] = "{{instance}}"


def display_name_of_the_gpu(document: dict[str, Any]) -> None:
    in_a_collapsed_row(document)["fieldConfig"]["defaults"]["displayName"] = "GPU ${__field.labels.gpu}"


def display_name_of_the_full_machine(document: dict[str, Any]) -> None:
    panel = in_a_collapsed_row(document, "Output tokens a second")
    panel["fieldConfig"]["defaults"]["displayName"] = "${__field.formattedLabels.machine}"


def picker_offering_sample_values(document: dict[str, Any]) -> None:
    variable = student_variable(document)
    offered = 'count_values("alias", vector(5))'
    variable["query"] = variable["definition"] = f"{variable['query'][:-1]} or on (alias) {offered})"


def picker_offering_grouped_sample_values(document: dict[str, Any]) -> None:
    variable = student_variable(document)
    offered = 'count_values by (alias) ("alias", vector(5))'
    variable["query"] = variable["definition"] = f"{variable['query'][:-1]} or on (alias) {offered})"


def picker_offering_an_absent_series(document: dict[str, Any]) -> None:
    variable = student_variable(document)
    offered = 'absent(rhi_gateway_student_requests_total{alias!="",alias!~"canary|spike-[1-9][0-9]*",alias="canary"})'
    variable["query"] = variable["definition"] = f"{variable['query'][:-1]} or on (alias) {offered})"


def picker_offering_a_string(document: dict[str, Any]) -> None:
    variable = student_variable(document)
    variable["query"] = variable["definition"] = """query_result('alias="canary"')"""


def picker_offering_an_interpolated_branch(document: dict[str, Any]) -> None:
    branch = 'absent(rhi_gateway_student_requests_total{alias!="",alias!~"canary|spike-[1-9][0-9]*",alias="canary"})'
    extra = {"type": "constant", "name": "extra", "hide": 2, "query": branch, "current": {"value": branch}}
    document["templating"]["list"].insert(0, extra)
    variable = student_variable(document)
    variable["query"] = variable["definition"] = f"{variable['query'][:-1]} or on (alias) ${{extra:raw}})"


def picker_offering_a_formatted_time(document: dict[str, Any]) -> None:
    """Grafana's own variable, but its date format writes the bracketed text into the query as it is."""
    variable = student_variable(document)
    branch = '${__range_ms:date:[count_values by (alias) ("alias", vector(5))]}'
    variable["query"] = variable["definition"] = f"{variable['query'][:-1]} or on (alias) {branch})"


def picker_admitting_canary_by_an_escape(document: dict[str, Any]) -> None:
    # PromQL decodes `\a` as a bell, so the regex no longer leaves out `canary`.
    variable = student_variable(document)
    variable["query"] = variable["definition"] = variable["query"].replace('!~"canary', r'!~"c\anary')


def metric_named_like_an_aggregation(document: dict[str, Any]) -> None:
    in_a_collapsed_row(document, "Output tokens a second")["targets"][0]["expr"] = "sum"


def another_pool_s_engine_in_a_row(document: dict[str, Any]) -> None:
    coursework = next(panel for panel in document["panels"] if panel["title"] == "Streams running and waiting")
    in_a_collapsed_row(document, "Streams")["targets"] = coursework["targets"]


def field_named_by_the_machine(document: dict[str, Any]) -> None:
    rename = {"id": "organize", "options": {"renameByName": {"machine": "Machine"}}}
    in_a_collapsed_row(document).setdefault("transformations", []).append(rename)


def field_named_by_a_copy_of_the_machine(document: dict[str, Any]) -> None:
    panel = in_a_collapsed_row(document, "Output tokens a second")
    target = panel["targets"][0]
    target["expr"] = f'label_replace(({target["expr"]}), "device", "$1", "machine", "(.*)")'
    transformation = {"id": "labelsToFields", "options": {"valueLabel": "device", "keepLabels": ["device"]}}
    panel.setdefault("transformations", []).append(transformation)


def picker_offering_instances(document: dict[str, Any]) -> None:
    variable = student_variable(document)
    offered = "group by (instance) (DCGM_FI_DEV_GPU_UTIL_RATIO)"
    variable["query"] = variable["definition"] = f"{variable['query'][:-1]} or on (alias) {offered})"
    variable["regex"] = '/(?:alias=|instance[=])"([^"]+)"/'


def dashboard_link(document: dict[str, Any]) -> None:
    document["links"] = [{"title": "Fleet", "type": "link", "url": "/grafana/d/fleet"}]


def panel_link(document: dict[str, Any]) -> None:
    in_a_collapsed_row(document)["links"] = [{"title": "Fleet", "url": "/grafana/d/fleet"}]


def data_link(document: dict[str, Any]) -> None:
    in_a_collapsed_row(document)["fieldConfig"]["defaults"]["links"] = [{"title": "Fleet", "url": "/grafana/d/fleet"}]


@pytest.mark.parametrize(
    "change",
    [
        hidden_cloudwatch_query,
        family_outside_the_allow_list,
        series_of_hosts,
        unrestricted_picker,
        picker_offering_an_excluded_alias,
        query_of_an_annotation,
        hidden_variable,
        series_named_by_all_their_labels,
        machine4_of_the_full_machine,
        legend_of_the_instance,
        display_name_of_the_gpu,
        display_name_of_the_full_machine,
        picker_offering_sample_values,
        picker_offering_grouped_sample_values,
        picker_offering_an_absent_series,
        picker_offering_a_string,
        picker_offering_an_interpolated_branch,
        picker_offering_a_formatted_time,
        picker_admitting_canary_by_an_escape,
        metric_named_like_an_aggregation,
        another_pool_s_engine_in_a_row,
        field_named_by_the_machine,
        field_named_by_a_copy_of_the_machine,
        picker_offering_instances,
        dashboard_link,
        panel_link,
        data_link,
    ],
)
def test_what_the_class_must_never_see_fails_the_dashboard(change: Callable[[dict[str, Any]], None]) -> None:
    document = copy.deepcopy(built().document())
    change(document)
    assert unseen(document, EXAMPLE.pools) != []


def test_a_family_outside_the_allow_list_fails_even_when_declared() -> None:
    """The repository's own check passes it once declared; the classroom's allow-list does not."""
    one = built()
    document = copy.deepcopy(one.document())
    family_outside_the_allow_list(document)
    declared = (*one.metrics, rules.EmittedBy("rhi_gateway_student_errors", "services/gateway/rhi_gateway/metrics.py"))
    assert check.violations(document, declared, EXAMPLE.pools) == []
    assert unseen(document, EXAMPLE.pools) == ["panel 'Allocation' queries rhi_gateway_student_errors_total"]
