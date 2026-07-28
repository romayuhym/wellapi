"""CloudWatch monitoring construct for WellApi apps.

Provides ``WellApiMonitoring`` — SNS topic + Discord forwarder lambda +
alarms for API Gateway 5XX/4XX, SQS message age, Lambda errors/timeouts.
"""

from typing import TYPE_CHECKING

from aws_cdk import (
    Duration,
)
from aws_cdk import (
    aws_cloudwatch as cloudwatch,
)
from aws_cdk import (
    aws_cloudwatch_actions as cw_actions,
)
from aws_cdk import (
    aws_lambda as _lambda,
)
from aws_cdk import (
    aws_logs as logs,
)
from aws_cdk import (
    aws_sns as sns,
)
from aws_cdk import (
    aws_sns_subscriptions as sns_subs,
)
from constructs import Construct

if TYPE_CHECKING:
    from wellapi.build.cdk import WellApiCDK

FORWARDER_CODE = '''\
import json
import os
import urllib.parse
import urllib.request

COLOR_ALARM = 0xE74C3C
COLOR_OK = 0x2ECC71


def handler(event, context):
    for record in event.get("Records", []):
        message = json.loads(record["Sns"]["Message"])
        _post(message)


def _post(message):
    name = message.get("AlarmName", "unknown")
    state = message.get("NewStateValue", "UNKNOWN")
    is_alarm = state != "OK"
    embed = {
        "title": ("\\U0001f534 " if is_alarm else "\\U0001f7e2 ")
        + f"{state}: {name}",
        "description": message.get("NewStateReason", ""),
        "color": COLOR_ALARM if is_alarm else COLOR_OK,
    }
    stamp = message.get("StateChangeTime")
    if stamp:
        embed["footer"] = {"text": stamp}
    arn = message.get("AlarmArn", "")
    parts = arn.split(":")
    if len(parts) > 3 and parts[3]:
        region = parts[3]
        embed["url"] = (
            f"https://{region}.console.aws.amazon.com/cloudwatch/home"
            f"?region={region}#alarmsV2:alarm/"
            + urllib.parse.quote(name, safe="")
        )
    req = urllib.request.Request(
        os.environ["DISCORD_WEBHOOK_URL"],
        data=json.dumps({"embeds": [embed]}).encode(),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "aws-lambda-firehose-alerts/1.0",
        },
        method="POST",
    )
    urllib.request.urlopen(req, timeout=10)
'''


class WellApiMonitoring(Construct):
    """CloudWatch alarms + Discord notifications for a WellApiCDK app.

    Creates an SNS topic, an inline lambda that forwards alarm state
    changes to a Discord webhook, and alarms for: SQS message age
    (per queue), API Gateway 5XX sum and 4XX rate, aggregated Lambda
    errors and timeouts.
    """

    def __init__(
        self,
        scope: Construct,
        id_: str,
        *,
        wellapi: "WellApiCDK",
        discord_webhook_url: str,
        prefix: str = "",
        api_5xx_threshold: int = 3,
        api_4xx_rate_percent: float = 30.0,
        api_4xx_min_requests: int = 20,
        sqs_message_age_seconds: int = 300,
        lambda_errors_threshold: int = 3,
        lambda_timeouts_threshold: int = 1,
    ) -> None:
        super().__init__(scope, id_)

        period = Duration.minutes(5)

        self.topic = sns.Topic(
            self, "AlarmTopic", topic_name=f"{prefix}Alarms"
        )
        forwarder = _lambda.Function(
            self,
            "DiscordForwarder",
            runtime=_lambda.Runtime.PYTHON_3_12,  # type: ignore
            handler="index.handler",
            code=_lambda.Code.from_inline(FORWARDER_CODE),
            timeout=Duration.seconds(30),
            environment={"DISCORD_WEBHOOK_URL": discord_webhook_url},
        )
        self.topic.add_subscription(sns_subs.LambdaSubscription(forwarder))

        self.alarms: list[cloudwatch.Alarm] = []

        # Logical ID походить від node.id черги, НЕ від індексу ітерації:
        # індексні ID пересуваються при зміні порядку реєстрації черг, і
        # CFN падає з "already exists", бо create нового logical ID іде
        # раніше за delete старого з тим самим фізичним імʼям. Фізичний
        # префікс SqsAge- (а не SqsMessageAge-) — щоб міграція з індексної
        # епохи створювала аларми під новими іменами без цього ж конфлікту.
        for queue in wellapi.queues:
            self.alarms.append(
                cloudwatch.Alarm(
                    self,
                    f"SqsMessageAge-{queue.node.id}",
                    alarm_name=f"{prefix}SqsAge-{queue.queue_name}",
                    metric=queue.metric_approximate_age_of_oldest_message(
                        statistic="Maximum", period=period
                    ),
                    threshold=sqs_message_age_seconds,
                    comparison_operator=(
                        cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD
                    ),
                    evaluation_periods=1,
                    treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
                )
            )

        self.alarms.append(
            cloudwatch.Alarm(
                self,
                "Api5xx",
                alarm_name=f"{prefix}Api5xx",
                metric=wellapi.api.metric_server_error(
                    statistic="Sum", period=period
                ),
                threshold=api_5xx_threshold,
                comparison_operator=(
                    cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD
                ),
                evaluation_periods=1,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            )
        )

        rate = cloudwatch.MathExpression(
            expression=(
                f"IF(FILL(cnt,0) >= {api_4xx_min_requests},"
                " 100 * FILL(err,0) / cnt, 0)"
            ),
            using_metrics={
                "err": wellapi.api.metric_client_error(
                    statistic="Sum", period=period
                ),
                "cnt": wellapi.api.metric_count(
                    statistic="Sum", period=period
                ),
            },
            label="4xx rate %",
            period=period,
        )
        self.alarms.append(
            cloudwatch.Alarm(
                self,
                "Api4xxRate",
                alarm_name=f"{prefix}Api4xxRate",
                metric=rate,
                threshold=api_4xx_rate_percent,
                comparison_operator=(
                    cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD
                ),
                evaluation_periods=3,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            )
        )

        self.alarms.append(
            cloudwatch.Alarm(
                self,
                "LambdaErrors",
                alarm_name=f"{prefix}LambdaErrors",
                metric=cloudwatch.Metric(
                    namespace="AWS/Lambda",
                    metric_name="Errors",
                    statistic="Sum",
                    period=period,
                ),
                threshold=lambda_errors_threshold,
                comparison_operator=(
                    cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD
                ),
                evaluation_periods=1,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            )
        )

        timeout_namespace = f"{prefix}/Lambda" if prefix else "WellApi/Lambda"
        for fn in wellapi.functions:
            logs.MetricFilter(
                self,
                f"TimeoutFilter-{fn.node.id}",
                log_group=fn.log_group,
                filter_pattern=logs.FilterPattern.literal('"Task timed out"'),
                metric_namespace=timeout_namespace,
                metric_name="Timeouts",
                metric_value="1",
            )
        self.alarms.append(
            cloudwatch.Alarm(
                self,
                "LambdaTimeouts",
                alarm_name=f"{prefix}LambdaTimeouts",
                metric=cloudwatch.Metric(
                    namespace=timeout_namespace,
                    metric_name="Timeouts",
                    statistic="Sum",
                    period=period,
                ),
                threshold=lambda_timeouts_threshold,
                comparison_operator=(
                    cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD
                ),
                evaluation_periods=1,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            )
        )

        for alarm in self.alarms:
            alarm.add_alarm_action(cw_actions.SnsAction(self.topic))
            alarm.add_ok_action(cw_actions.SnsAction(self.topic))
