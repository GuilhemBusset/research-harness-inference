"""The hosts' alarms, which work when Grafana is down: four CloudWatch alarms that act on the
stage's alerts topic (agent hosts design, sections 5.1, 7 and 17).

Three read what the sweeper publishes at the end of each completed run, in the namespace `rhi/hosts`,
with no dimension (`rhi_hosts.cloudwatch`); the fourth reads what Lambda counts of the hosts API's
function:

| Alarm | Reads | Fires when | Missing data |
| --- | --- | --- | --- |
| `SweeperRunCompleted` | `RunCompleted`, its sum per minute | below 1 in each of `sweeper_alarm_minutes` one-minute periods | breaches |
| `OldestInstanceAge` | `OldestInstanceAgeSeconds`, its maximum per minute | above `OLDEST_INSTANCE_ALARM` in one period | does not breach |
| `VcpusInUse` | `VcpusInUse`, its average over one period of a day | above half of `max_vcpus` | does not breach |
| `ApiErrors` | `Errors` of `AWS/Lambda`, for the hosts API's function by its name | its sum over 5 minutes above 0 | does not breach |

The first two guard money from outside the sweeper, so that a broken sweeper cannot cost money
unseen (section 5.1): the first sees a sweeper that publishes nothing, missing data being what it
alarms on, and the second a sweeper that runs and fails to end a host. Both evaluate a wall-clock
window of whole minutes, as the scaler's alarm does (`rhi.guardrails.alarms_fleet.WALL_CLOCK`). The
second and the third do not breach on missing data: the first already says the sweeper publishes
nothing. The third reads the average, never a sum, so that it does not depend on how many times the
sweeper ran. The fourth counts the function's own failures, an invocation that raised: a refusal
with a cause is an answer, not an error.

Every alarm acts on the alerts topic (`rhi.guardrails.alerts`, whose policy lets CloudWatch publish
to it) when it fires, and on nothing when it clears, as every alarm of the stage does. The only
dimension any of them reads is the function's name: nothing that identifies a student (section 6.6).
The construct creates alarms only, which hold no role and no IAM action. A parked stage holds none
of them (section 8.5): nothing runs to watch.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from aws_cdk import aws_cloudwatch as cloudwatch
from constructs import Construct

from rhi.guardrails.alarms_fleet import WALL_CLOCK
from rhi_common.host_settings import OLDEST_INSTANCE_ALARM
from rhi_hosts.cloudwatch import NAMESPACE, OLDEST_INSTANCE_AGE, RUN_COMPLETED, VCPUS_IN_USE

if TYPE_CHECKING:
    from rhi_common.host_settings import HostSettings

PERIOD_SECONDS = 60
DAY_SECONDS = 86_400
API_ERRORS_SECONDS = 300
LAMBDA_NAMESPACE = "AWS/Lambda"
FUNCTION_DIMENSION = "FunctionName"


class HostsAlarms(Construct):
    """The four alarms, as `sweeper`, `oldest_instance`, `vcpus` and `api_errors`, from the
    settings `hosts_settings`, over the hosts API's function named `api_function_name`, each acting
    on the topic of `topic_arn` when it fires."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        hosts_settings: HostSettings,
        api_function_name: str,
        topic_arn: str,
    ) -> None:
        super().__init__(scope, construct_id)
        actions = [topic_arn]
        minutes = hosts_settings.sweeper_alarm_minutes
        self.sweeper = cloudwatch.CfnAlarm(
            self,
            "SweeperRunCompleted",
            alarm_description=f"The sweeper has completed no run for {minutes} minutes.",
            namespace=NAMESPACE,
            metric_name=RUN_COMPLETED,
            statistic="Sum",
            period=PERIOD_SECONDS,
            evaluation_periods=minutes,
            datapoints_to_alarm=minutes,
            comparison_operator="LessThanThreshold",
            threshold=1,
            treat_missing_data="breaching",
            evaluation_window=WALL_CLOCK,
            alarm_actions=actions,
        )
        hours, rest = divmod(int(OLDEST_INSTANCE_ALARM.total_seconds()) // 60, 60)
        self.oldest_instance = cloudwatch.CfnAlarm(
            self,
            "OldestInstanceAge",
            alarm_description=f"An instance tagged rhi-host has been running for more than {hours} hours and {rest} minutes.",
            namespace=NAMESPACE,
            metric_name=OLDEST_INSTANCE_AGE,
            statistic="Maximum",
            period=PERIOD_SECONDS,
            evaluation_periods=1,
            comparison_operator="GreaterThanThreshold",
            threshold=OLDEST_INSTANCE_ALARM.total_seconds(),
            treat_missing_data="notBreaching",
            evaluation_window=WALL_CLOCK,
            alarm_actions=actions,
        )
        half = hosts_settings.max_vcpus / 2
        self.vcpus = cloudwatch.CfnAlarm(
            self,
            "VcpusInUse",
            alarm_description=f"The hosts' vCPUs in use, averaged over 24 hours, are above {half:g}, half the class cap.",
            namespace=NAMESPACE,
            metric_name=VCPUS_IN_USE,
            statistic="Average",
            period=DAY_SECONDS,
            evaluation_periods=1,
            comparison_operator="GreaterThanThreshold",
            threshold=half,
            treat_missing_data="notBreaching",
            alarm_actions=actions,
        )
        self.api_errors = cloudwatch.CfnAlarm(
            self,
            "ApiErrors",
            alarm_description="The hosts API's function has failed an invocation in the last 5 minutes.",
            namespace=LAMBDA_NAMESPACE,
            metric_name="Errors",
            dimensions=[cloudwatch.CfnAlarm.DimensionProperty(name=FUNCTION_DIMENSION, value=api_function_name)],
            statistic="Sum",
            period=API_ERRORS_SECONDS,
            evaluation_periods=1,
            comparison_operator="GreaterThanThreshold",
            threshold=0,
            treat_missing_data="notBreaching",
            alarm_actions=actions,
        )
