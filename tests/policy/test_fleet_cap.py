"""The fleet cap: a pool's group has a minimum of zero, no desired capacity, its pool's maximum and
no scheduled action (system design, sections 4.2, 5.1 and 8.4); and the agent hosts' class cap and
maximums per student stay under ceilings of their own (agent hosts design, sections 5.5 and 8.3).

A pool becomes one Auto Scaling group, and the group's maximum size is the first thing that stays
outside the scaler, so that a broken scaler cannot cost money. Schedules, ceilings and stops all
live in the scaler, so that they cannot contradict one another: the group's minimum is always
zero, and nothing in a template scales it or moves its bounds. The scaler is the only writer of
the desired capacity. A desired capacity in the template would reset the pool at every
deployment, a second writer.

A group says which pool it is by its tag `rhi-pool`, and the pool's `max_instances` is read from
the configuration the policy tests synthesize. Every group is a pool's: one without the tag, or
whose tag names no configured pool, is refused. A size counts only when the template writes it as
a number: one built from a parameter or another resource could be anything at deployment.

Every scheduled action is refused, whatever it sets, a desired capacity alone included: it would be
a second writer of the pool's size, at an hour that knows nothing of the sessions. There is no
nightly stop (section 5.1): what ends a forgotten session is its own end.

The hosts API reads the class cap, `max_vcpus`, and the maximums per student from its function's
environment, `RHI_HOSTS_SETTINGS`: the JSON text of the hosts' table. Every function that holds the
variable holds it as a literal string, for the same reason as a group's size; the settings' parser
reads it; its cap and maximums are under the ceilings written below and equal to those of the
configuration the policy tests synthesize. The hosts API's function holds the variable. These tests
read the example configuration, not the one in SSM the pipeline synthesizes from, so the parser
refuses a value above a ceiling too, and the last rule holds it to the ceilings written here:
raising one changes the parser and this file together, in one reviewed change.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

import pytest

from rhi import config
from rhi_common.host_settings import HostSettings, parse_host_settings, settings_table

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from types import ModuleType

POOL_TAG = "rhi-pool"

MINIMUM = "its minimum is not 0"
DESIRED_CAPACITY = "the template sets its desired capacity"
MAXIMUM = "its maximum is not the max_instances of its pool"
UNTAGGED = f"it does not carry one tag {POOL_TAG}"
UNKNOWN_POOL = f"its tag {POOL_TAG} names no configured pool"
SCALING_POLICY = "a scaling policy"
SCHEDULED = "a scheduled action"

GROUP = "AWS::AutoScaling::AutoScalingGroup"
SCHEDULED_ACTION = "AWS::AutoScaling::ScheduledAction"
# What scales a group from outside the scaler: a policy, or a plan, which makes policies and
# moves the group's bounds.
SCALES_A_GROUP = ("AWS::AutoScaling::ScalingPolicy", "AWS::AutoScalingPlans::ScalingPlan")


def number(value: Any) -> int | None:
    """A size as the template writes it, a number or its digits. None for anything else."""
    if type(value) is int:
        return value
    return int(value) if isinstance(value, str) and re.fullmatch(r"[0-9]+", value, re.ASCII) else None


def group_violations(properties: Mapping[str, Any], caps: Mapping[str, int]) -> list[str]:
    """What is refused in one group, given the maximum of each configured pool."""
    found = []
    if number(properties.get("MinSize")) != 0:
        found.append(MINIMUM)
    if "DesiredCapacity" in properties:
        found.append(DESIRED_CAPACITY)
    tags = properties.get("Tags")
    pools = [tag.get("Value") for tag in tags or [] if tag.get("Key") == POOL_TAG] if isinstance(tags, list) else []
    if len(pools) != 1:
        found.append(UNTAGGED)
    elif not isinstance(pools[0], str) or pools[0] not in caps:
        found.append(UNKNOWN_POOL)
    elif number(properties.get("MaxSize")) != caps[pools[0]]:
        found.append(MAXIMUM)
    return found


def violations(templates: Mapping[str, Mapping[str, Any]], caps: Mapping[str, int]) -> list[tuple[str, str, str]]:
    """Every breach of the fleet cap in the templates, as `(template path, logical ID, what)`."""
    found = []
    for path, template in templates.items():
        for logical_id, resource in template.get("Resources", {}).items():
            kind = resource.get("Type")
            properties = resource.get("Properties", {})
            if kind == GROUP:
                found += [(path, logical_id, what) for what in group_violations(properties, caps)]
            if kind in SCALES_A_GROUP:
                found.append((path, logical_id, SCALING_POLICY))
            if kind == SCHEDULED_ACTION:
                found.append((path, logical_id, SCHEDULED))
    return found


@pytest.fixture(scope="session")
def caps() -> dict[str, int]:
    """The maximum of each configured pool, in the configuration the policy tests synthesize."""
    return {pool.name: pool.max_instances for pool in config.load({"RHI_CONFIG": "example"}).pools}


def test_every_group_is_capped_by_its_pool(templates: dict[str, dict[str, Any]], caps: dict[str, int]) -> None:
    assert violations(templates, caps) == []


# The pools of the templates built below, and the template's path.
CAPS = {"small": 2, "large": 4}
BUILT = "built.template.json"


def group(cdk: ModuleType, *, tagged: bool = True, **changes: Any) -> Any:
    """A group of the pool `small`, built by the CDK in a stack of its own, with the changes."""
    tag = cdk.aws_autoscaling.CfnAutoScalingGroup.TagPropertyProperty
    tags = [tag(key="Name", value="fleet", propagate_at_launch=True)]
    if tagged:
        tags.append(tag(key=POOL_TAG, value="small", propagate_at_launch=True))
    properties = {"min_size": "0", "max_size": str(CAPS["small"]), "tags": tags} | changes
    return cdk.aws_autoscaling.CfnAutoScalingGroup(cdk.Stack(), "Group", **properties)


def found(cdk: ModuleType, construct: Any) -> list[tuple[str, str]]:
    """What is refused in the template of the construct's stack, as `(logical ID, what)`."""
    template = cdk.assertions.Template.from_stack(cdk.Stack.of(construct)).to_json()
    return [(logical_id, what) for _, logical_id, what in violations({BUILT: template}, CAPS)]


def test_detects_a_raised_cap(cdk: ModuleType) -> None:
    assert found(cdk, group(cdk)) == []
    assert found(cdk, group(cdk, max_size=str(CAPS["small"] + 1))) == [("Group", MAXIMUM)]


def test_detects_a_desired_capacity(cdk: ModuleType) -> None:
    assert found(cdk, group(cdk)) == []
    # Even zero: the next deployment would write it over the scaler's.
    assert found(cdk, group(cdk, desired_capacity="0")) == [("Group", DESIRED_CAPACITY)]
    assert found(cdk, group(cdk, desired_capacity="1")) == [("Group", DESIRED_CAPACITY)]


def test_detects_a_scheduled_action(cdk: ModuleType) -> None:
    def scheduled(**sets: int) -> Any:
        """A group with a scheduled action that sets what is given."""
        pool = group(cdk)
        action = cdk.aws_autoscaling.CfnScheduledAction
        action(pool.stack, "Action", auto_scaling_group_name=pool.ref, recurrence="0 3 * * *", **sets)
        return pool

    assert found(cdk, group(cdk)) == []
    # Even one that sets only a desired capacity, and that to zero, as the nightly stop did.
    assert found(cdk, scheduled(desired_capacity=0)) == [("Action", SCHEDULED)]
    assert found(cdk, scheduled(min_size=1)) == [("Action", SCHEDULED)]


def test_detects_an_untagged_group(cdk: ModuleType) -> None:
    assert found(cdk, group(cdk)) == []
    assert found(cdk, group(cdk, tagged=False)) == [("Group", UNTAGGED)]


def by_hand(**changes: Any) -> dict[str, Any]:
    """A group of the pool `small`, written by hand, with the changes to its properties."""
    properties = {"MinSize": "0", "MaxSize": "2", "Tags": [{"Key": POOL_TAG, "Value": "small"}]} | changes
    return {"Type": GROUP, "Properties": properties}


@pytest.mark.parametrize(
    ("resources", "expected"),
    [
        pytest.param({"Group": by_hand(MinSize="1")}, [("Group", MINIMUM)], id="a minimum above 0"),
        pytest.param(
            {"Group": by_hand(MinSize={"Ref": "Minimum"})}, [("Group", MINIMUM)], id="a minimum of a parameter"
        ),
        pytest.param({"Group": by_hand(MaxSize=1)}, [("Group", MAXIMUM)], id="a maximum below the pool's"),
        pytest.param(
            {"Group": by_hand(MaxSize={"Ref": "Maximum"})}, [("Group", MAXIMUM)], id="a maximum of a parameter"
        ),
        pytest.param(
            {"Group": by_hand(MaxSize="4")}, [("Group", MAXIMUM)], id="the maximum of another pool than the tag's"
        ),
        pytest.param(
            {"Group": by_hand(Tags=[{"Key": POOL_TAG, "Value": "unknown"}])},
            [("Group", UNKNOWN_POOL)],
            id="a tag that names no configured pool",
        ),
        pytest.param(
            {"Group": by_hand(Tags=[{"Key": POOL_TAG, "Value": {"Ref": "Pool"}}])},
            [("Group", UNKNOWN_POOL)],
            id="a tag of a parameter",
        ),
        pytest.param(
            {"Group": by_hand(), "Policy": {"Type": "AWS::AutoScaling::ScalingPolicy", "Properties": {}}},
            [("Policy", SCALING_POLICY)],
            id="a scaling policy",
        ),
        pytest.param(
            {"Group": by_hand(), "Plan": {"Type": "AWS::AutoScalingPlans::ScalingPlan", "Properties": {}}},
            [("Plan", SCALING_POLICY)],
            id="a scaling plan",
        ),
        pytest.param(
            {"Group": by_hand(), "Action": {"Type": SCHEDULED_ACTION, "Properties": {"MaxSize": 8}}},
            [("Action", SCHEDULED)],
            id="a scheduled maximum",
        ),
        pytest.param(
            {"Group": by_hand(), "Action": {"Type": SCHEDULED_ACTION, "Properties": {"DesiredCapacity": 0}}},
            [("Action", SCHEDULED)],
            id="a scheduled desired capacity",
        ),
        pytest.param(
            {"Group": by_hand(), "Action": {"Type": SCHEDULED_ACTION}},
            [("Action", SCHEDULED)],
            id="a scheduled action that sets nothing",
        ),
        pytest.param(
            {"Group": by_hand(MinSize="1", MaxSize="3", DesiredCapacity="1")},
            [("Group", MINIMUM), ("Group", DESIRED_CAPACITY), ("Group", MAXIMUM)],
            id="every breach of one group",
        ),
    ],
)
def test_detects_each_breach(resources: dict[str, Any], expected: list[tuple[str, str]]) -> None:
    assert violations({BUILT: {"Resources": {"Group": by_hand()}}}, CAPS) == []
    assert [
        (logical_id, what) for _, logical_id, what in violations({BUILT: {"Resources": resources}}, CAPS)
    ] == expected


# The agent hosts' ceilings: the class cap, and the most hosts of each size a student may have at
# once. Written here, not read from the module.
MAX_VCPUS_CEILING = 96
MAX_PER_STUDENT_CEILINGS = {"small": 3, "medium": 2, "large": 1, "xlarge": 1}

HOSTS_SETTINGS = "RHI_HOSTS_SETTINGS"
# The module that creates the hosts API's function (src/rhi/hosts/api.py), as `created_by` names it.
HOSTS_API = "hosts_api"
FUNCTION = "AWS::Lambda::Function"

NOT_LITERAL = f"its {HOSTS_SETTINGS} is not a literal string"
UNREADABLE = f"its {HOSTS_SETTINGS} is a text the settings' parser refuses"
OVER_CEILING = f"its {HOSTS_SETTINGS} holds max_vcpus or a maximum per student above its ceiling"
NOT_CONFIGURED = f"its {HOSTS_SETTINGS} holds other max_vcpus or maximums per student than the configuration's"
NO_HOSTS_SETTINGS = f"the hosts API's function does not hold {HOSTS_SETTINGS}"
REFUSES_THE_CEILINGS = "the settings' parser refuses the ceilings"
ADMITS_ABOVE_A_CEILING = "the settings' parser admits a value above its ceiling"


def over_a_ceiling(max_vcpus: object, maximums: object) -> bool:
    """Whether a cap or a maximum per student, as written, is a whole number above its ceiling."""
    numbers = [(max_vcpus, MAX_VCPUS_CEILING)]
    if isinstance(maximums, dict):
        numbers += [(maximums.get(size), ceiling) for size, ceiling in MAX_PER_STUDENT_CEILINGS.items()]
    return any(type(value) is int and value > ceiling for value, ceiling in numbers)


def settings_violations(value: Any, configured: HostSettings) -> list[str]:
    """What is refused in one function's `RHI_HOSTS_SETTINGS`, given the configured settings."""
    if not isinstance(value, str):
        return [NOT_LITERAL]
    try:
        table = json.loads(value)
    except ValueError:
        return [UNREADABLE]
    try:
        settings = parse_host_settings(table)
    except ValueError:  # A HostSettingsError: what the text writes is still held to the ceilings.
        entries = table if isinstance(table, dict) else {}
        over = over_a_ceiling(entries.get("max_vcpus"), entries.get("max_per_student"))
        return [UNREADABLE, *([OVER_CEILING] if over else [])]
    found = []
    if over_a_ceiling(settings.max_vcpus, settings.max_per_student):
        found.append(OVER_CEILING)
    if (settings.max_vcpus, settings.max_per_student) != (configured.max_vcpus, configured.max_per_student):
        found.append(NOT_CONFIGURED)
    return found


def branches(value: Any) -> list[Any]:
    """What a template's `Fn::If` may give at deployment: both branches of each, or the value itself."""
    condition = value.get("Fn::If") if isinstance(value, dict) and len(value) == 1 else None
    if isinstance(condition, list) and len(condition) == 3:
        return branches(condition[1]) + branches(condition[2])
    return [value]


def variable_maps(properties: Any) -> list[Any]:
    """Each map of environment variables a function may get, whichever branch its conditions take."""
    maps = []
    for chosen in branches(properties):
        for environment in branches(chosen.get("Environment") if isinstance(chosen, dict) else None):
            maps += branches(environment.get("Variables") if isinstance(environment, dict) else None)
    return maps


def hosts_violations(
    templates: Mapping[str, Mapping[str, Any]], created_by: Mapping[tuple[str, str], str], configured: HostSettings
) -> list[tuple[str, str, str]]:
    """Every function that holds the hosts' settings out of their ceilings or unlike the
    configuration's, and the hosts API's function without them, as `(template path, logical ID, what)`.
    A condition's every branch is held, since any of them may be the one deployed."""
    found = []
    for path, template in templates.items():
        for logical_id, resource in template.get("Resources", {}).items():
            if resource.get("Type") != FUNCTION:
                continue
            reasons = []
            for variables in variable_maps(resource.get("Properties")):
                if isinstance(variables, dict) and HOSTS_SETTINGS in variables:
                    reasons += settings_violations(variables[HOSTS_SETTINGS], configured)
                elif created_by.get((path, logical_id)) == HOSTS_API:
                    reasons.append(NO_HOSTS_SETTINGS)
            found += [(path, logical_id, what) for what in dict.fromkeys(reasons)]
    return found


def parser_violations(parse: Callable[[object], object]) -> list[tuple[str, str]]:
    """Where a settings' parser does not hold the ceilings, as `(what, why)`: it accepts the
    ceilings, and refuses `max_vcpus` and each size's maximum one above its ceiling, in turn."""
    at_the_ceilings = {"max_vcpus": MAX_VCPUS_CEILING, "max_per_student": MAX_PER_STUDENT_CEILINGS}
    found = []
    try:
        parse(at_the_ceilings)
    except ValueError:
        found.append(("the ceilings", REFUSES_THE_CEILINGS))
    above = [("max_vcpus", at_the_ceilings | {"max_vcpus": MAX_VCPUS_CEILING + 1})]
    above += [
        (
            f"max_per_student {size}",
            at_the_ceilings | {"max_per_student": MAX_PER_STUDENT_CEILINGS | {size: ceiling + 1}},
        )
        for size, ceiling in MAX_PER_STUDENT_CEILINGS.items()
    ]
    for what, table in above:
        try:
            parse(table)
        except ValueError:
            continue
        found.append((what, ADMITS_ABOVE_A_CEILING))
    return found


@pytest.fixture(scope="session")
def configured_hosts() -> HostSettings:
    """The hosts' settings of the configuration the policy tests synthesize."""
    return config.load({"RHI_CONFIG": "example"}).hosts


def test_every_function_holds_the_hosts_settings_under_their_ceilings(
    templates: dict[str, dict[str, Any]], created_by: dict[tuple[str, str], str], configured_hosts: HostSettings
) -> None:
    assert hosts_violations(templates, created_by, configured_hosts) == []


def written(max_vcpus: int | None = None, **maximums: int) -> Callable[[dict[str, Any]], str]:
    """The configured table as JSON text, with the cap and the maximums given."""

    def text(table: dict[str, Any]) -> str:
        changed = table | {"max_per_student": table["max_per_student"] | maximums}
        return json.dumps(changed if max_vcpus is None else changed | {"max_vcpus": max_vcpus})

    return text


def function(module: str, value: Callable[[dict[str, Any]], Any] | None, table: dict[str, Any]) -> tuple[Any, ...]:
    """A template of one function, written by hand, and the module that created it; its
    `RHI_HOSTS_SETTINGS` is the value given, made from the configured table, or none."""
    variables = {"OTHER": "value"} if value is None else {"OTHER": "value", HOSTS_SETTINGS: value(table)}
    resource = {"Type": FUNCTION, "Properties": {"Environment": {"Variables": variables}}}
    return {BUILT: {"Resources": {"Function": resource}}}, {(BUILT, "Function"): module}


@pytest.mark.parametrize(
    ("module", "value", "expected"),
    [
        pytest.param(HOSTS_API, written(max_vcpus=97), [UNREADABLE, OVER_CEILING], id="max_vcpus 97"),
        pytest.param(HOSTS_API, written(small=4), [UNREADABLE, OVER_CEILING], id="a small maximum of 4"),
        pytest.param("hosts_other", written(xlarge=2), [UNREADABLE, OVER_CEILING], id="an xlarge maximum of 2"),
        pytest.param(
            HOSTS_API,
            lambda table: {"Fn::Join": ["", ['{"max_vcpus": ', {"Ref": "Cap"}, "}"]]},
            [NOT_LITERAL],
            id="a value built by Fn::Join",
        ),
        pytest.param(HOSTS_API, lambda table: "max_vcpus = 96", [UNREADABLE], id="a text that is not JSON"),
        pytest.param(
            HOSTS_API, lambda table: json.dumps(table | {"surprise": 1}), [UNREADABLE], id="an entry the parser refuses"
        ),
        pytest.param(HOSTS_API, written(max_vcpus=64), [NOT_CONFIGURED], id="a cap other than the configuration's"),
        pytest.param(HOSTS_API, written(large=0), [NOT_CONFIGURED], id="a maximum other than the configuration's"),
        pytest.param(HOSTS_API, None, [NO_HOSTS_SETTINGS], id="the hosts API's function without the variable"),
    ],
)
def test_detects_a_hosts_setting_over_its_ceiling(
    configured_hosts: HostSettings, module: str, value: Callable[[dict[str, Any]], Any] | None, expected: list[str]
) -> None:
    table = settings_table(configured_hosts)
    # The configuration's table passes, in the hosts API's function or another; so does another
    # module's function without the variable.
    for passing in ((HOSTS_API, written()), ("hosts_other", written()), ("hosts_other", None)):
        assert hosts_violations(*function(*passing, table), configured_hosts) == []
    assert [what for _, _, what in hosts_violations(*function(module, value, table), configured_hosts)] == expected


def test_detects_a_hosts_setting_in_either_branch_of_a_condition(configured_hosts: HostSettings) -> None:
    table = settings_table(configured_hosts)

    def conditional(module: str, first: Any, second: Any, *, level: str = "Variables") -> list[str]:
        """What is refused in a function whose variables, or environment, a condition chooses."""
        maps = [{HOSTS_SETTINGS: text(table)} if text else {"OTHER": "value"} for text in (first, second)]
        if level == "Environment":
            environment = {"Fn::If": ["Chosen", *({"Variables": variables} for variables in maps)]}
        else:
            environment = {"Variables": {"Fn::If": ["Chosen", *maps]}}
        resource = {"Type": FUNCTION, "Properties": {"Environment": environment}}
        templates = {BUILT: {"Resources": {"Function": resource}}}
        return [what for _, _, what in hosts_violations(templates, {(BUILT, "Function"): module}, configured_hosts)]

    assert conditional(HOSTS_API, written(), written()) == []
    assert conditional("hosts_other", written(), None) == []
    assert conditional("hosts_other", written(max_vcpus=64), written(max_vcpus=80)) == [NOT_CONFIGURED]
    assert conditional("hosts_other", written(), written(max_vcpus=97), level="Environment") == [
        UNREADABLE,
        OVER_CEILING,
    ]
    assert conditional(HOSTS_API, written(), None) == [NO_HOSTS_SETTINGS]


def test_the_settings_parser_holds_the_ceilings() -> None:
    assert parser_violations(parse_host_settings) == []

    def admits_a_cap_of_97(table: Any) -> object:
        return HostSettings(max_vcpus=97) if table["max_vcpus"] == 97 else parse_host_settings(table)

    def admits_a_small_maximum_of_4(table: Any) -> object:
        return HostSettings() if table["max_per_student"]["small"] == 4 else parse_host_settings(table)

    def refuses_the_ceilings(table: Any) -> object:
        # Its cap's ceiling is one below the test's.
        if table["max_vcpus"] >= MAX_VCPUS_CEILING:
            raise ValueError
        return parse_host_settings(table)

    assert parser_violations(admits_a_cap_of_97) == [("max_vcpus", ADMITS_ABOVE_A_CEILING)]
    assert parser_violations(admits_a_small_maximum_of_4) == [("max_per_student small", ADMITS_ABOVE_A_CEILING)]
    assert parser_violations(refuses_the_ceilings) == [("the ceilings", REFUSES_THE_CEILINGS)]
