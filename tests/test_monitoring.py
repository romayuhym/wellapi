from types import SimpleNamespace

import aws_cdk as core
import pytest
from aws_cdk import (
    aws_apigateway as apigw,
)
from aws_cdk import (
    aws_lambda as _lambda,
)
from aws_cdk import (
    aws_logs as logs,
)
from aws_cdk import (
    aws_sqs as sqs,
)
from aws_cdk.assertions import Match, Template

from wellapi.build.monitoring import WellApiMonitoring


def _synth(**monitoring_kwargs) -> Template:
    app = core.App()
    stack = core.Stack(app, "TestStack")
    api = apigw.RestApi(stack, "Api")
    api.root.add_method("GET")
    functions = [
        _lambda.Function(
            stack,
            f"Fn{i}",
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="index.handler",
            code=_lambda.Code.from_inline("def handler(event, context): pass"),
            log_group=logs.LogGroup(stack, f"FnLog{i}"),
        )
        for i in range(2)
    ]
    queues = [sqs.Queue(stack, "Q0", queue_name="TestQueue")]
    WellApiMonitoring(
        stack,
        "Monitoring",
        wellapi=SimpleNamespace(api=api, functions=functions, queues=queues),
        discord_webhook_url="https://discord.test/hook",
        prefix="Test",
        **monitoring_kwargs,
    )
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def template() -> Template:
    return _synth()


def test_topic_and_forwarder_wiring(template):
    template.resource_count_is("AWS::SNS::Topic", 1)
    template.has_resource_properties(
        "AWS::SNS::Topic", {"TopicName": "TestAlarms"}
    )
    template.resource_count_is("AWS::SNS::Subscription", 1)
    template.has_resource_properties(
        "AWS::SNS::Subscription", {"Protocol": "lambda"}
    )
    template.has_resource_properties(
        "AWS::Lambda::Function",
        Match.object_like(
            {
                "Handler": "index.handler",
                "Environment": {
                    "Variables": {
                        "DISCORD_WEBHOOK_URL": "https://discord.test/hook"
                    }
                },
            }
        ),
    )


def test_alarm_count_and_actions(template):
    # 1 черга + 5XX + 4XX rate + lambda errors + lambda timeouts = 5
    template.resource_count_is("AWS::CloudWatch::Alarm", 5)
    for alarm in template.find_resources("AWS::CloudWatch::Alarm").values():
        props = alarm["Properties"]
        assert props["AlarmActions"], "alarm has no alarm actions"
        assert props["OKActions"], "alarm has no ok actions"
        assert props["TreatMissingData"] == "notBreaching"


def test_sqs_message_age_alarm(template):
    template.has_resource_properties(
        "AWS::CloudWatch::Alarm",
        Match.object_like(
            {
                "Namespace": "AWS/SQS",
                "MetricName": "ApproximateAgeOfOldestMessage",
                "Statistic": "Maximum",
                "Period": 300,
                "Threshold": 300,
                "EvaluationPeriods": 1,
                "ComparisonOperator": "GreaterThanOrEqualToThreshold",
            }
        ),
    )


def test_api_5xx_alarm(template):
    template.has_resource_properties(
        "AWS::CloudWatch::Alarm",
        Match.object_like(
            {
                "Namespace": "AWS/ApiGateway",
                "MetricName": "5XXError",
                "Statistic": "Sum",
                "Threshold": 3,
                "EvaluationPeriods": 1,
            }
        ),
    )


def test_api_4xx_rate_alarm_uses_metric_math(template):
    template.has_resource_properties(
        "AWS::CloudWatch::Alarm",
        Match.object_like(
            {
                "Threshold": 30,
                "EvaluationPeriods": 3,
                "ComparisonOperator": "GreaterThanThreshold",
                "Metrics": Match.array_with(
                    [
                        Match.object_like(
                            {
                                "Expression": Match.string_like_regexp(
                                    r"IF\(FILL\(cnt,0\) >= 20.*"
                                )
                            }
                        )
                    ]
                ),
            }
        ),
    )


def test_lambda_errors_alarm_is_region_aggregate(template):
    template.has_resource_properties(
        "AWS::CloudWatch::Alarm",
        Match.object_like(
            {
                "Namespace": "AWS/Lambda",
                "MetricName": "Errors",
                "Threshold": 3,
                "Dimensions": Match.absent(),
            }
        ),
    )


def test_lambda_timeout_filters_and_alarm(template):
    template.resource_count_is("AWS::Logs::MetricFilter", 2)
    template.has_resource_properties(
        "AWS::Logs::MetricFilter",
        {
            "FilterPattern": '"Task timed out"',
            "MetricTransformations": [
                Match.object_like(
                    {
                        "MetricNamespace": "Test/Lambda",
                        "MetricName": "Timeouts",
                        "MetricValue": "1",
                    }
                )
            ],
        },
    )
    template.has_resource_properties(
        "AWS::CloudWatch::Alarm",
        Match.object_like(
            {
                "Namespace": "Test/Lambda",
                "MetricName": "Timeouts",
                "Threshold": 1,
            }
        ),
    )


def _synth_with_order(queue_ids: list[str], fn_ids: list[str]) -> Template:
    """Синтезує стек з чергами/функціями у заданому порядку реєстрації."""
    app = core.App()
    stack = core.Stack(app, "TestStack")
    api = apigw.RestApi(stack, "Api")
    api.root.add_method("GET")
    functions = [
        _lambda.Function(
            stack,
            fid,
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="index.handler",
            code=_lambda.Code.from_inline("def handler(event, context): pass"),
            log_group=logs.LogGroup(stack, f"{fid}Log"),
        )
        for fid in fn_ids
    ]
    queues = [sqs.Queue(stack, qid, queue_name=f"{qid}Name") for qid in queue_ids]
    WellApiMonitoring(
        stack,
        "Monitoring",
        wellapi=SimpleNamespace(api=api, functions=functions, queues=queues),
        discord_webhook_url="https://discord.test/hook",
        prefix="Test",
    )
    return Template.from_stack(stack)


def _alarm_ids_by_queue(template: Template) -> dict:
    """Мапа logical ID -> черга (з AlarmName) для SqsMessageAge-алармів."""
    result = {}
    for lid, res in template.find_resources("AWS::CloudWatch::Alarm").items():
        name = res["Properties"].get("AlarmName")
        if isinstance(name, dict):  # Fn::Join з GetAtt на QueueName
            result[lid] = str(name)
    return result


def test_logical_ids_stable_under_registration_order():
    """Logical ID алармів/фільтрів не залежить від порядку реєстрації.

    Індексні ID (SqsMessageAge0, TimeoutFilter0, ...) ламали re-deploy:
    зміна порядку сканування handlers/ пересувала індекси, CFN намагався
    створити аларм з фізичним імʼям, яке ще існує під старим logical ID,
    і падав з "already exists".
    """
    forward = _synth_with_order(["QA", "QB"], ["FnA", "FnB"])
    reverse = _synth_with_order(["QB", "QA"], ["FnB", "FnA"])

    assert _alarm_ids_by_queue(forward) == _alarm_ids_by_queue(reverse)

    fwd_filters = sorted(forward.find_resources("AWS::Logs::MetricFilter"))
    rev_filters = sorted(reverse.find_resources("AWS::Logs::MetricFilter"))
    assert fwd_filters == rev_filters


def test_sqs_alarm_name_uses_sqsage_prefix():
    """Фізичне імʼя — SqsAge- (не SqsMessageAge-): міграція з індексної
    епохи має створювати аларми під новими іменами, інакше CFN конфліктує
    зі ще не видаленими старими алармами (create-before-delete)."""
    template = _synth()
    (alarm,) = (
        res
        for res in template.find_resources("AWS::CloudWatch::Alarm").values()
        if isinstance(res["Properties"].get("AlarmName"), dict)
    )
    joined = alarm["Properties"]["AlarmName"]["Fn::Join"][1]
    assert joined[0] == "TestSqsAge-"


def test_thresholds_are_overridable():
    template = _synth(
        sqs_message_age_seconds=600,
        api_4xx_min_requests=50,
    )
    template.has_resource_properties(
        "AWS::CloudWatch::Alarm",
        Match.object_like(
            {
                "Namespace": "AWS/SQS",
                "Threshold": 600,
            }
        ),
    )
    template.has_resource_properties(
        "AWS::CloudWatch::Alarm",
        Match.object_like(
            {
                "Metrics": Match.array_with(
                    [
                        Match.object_like(
                            {
                                "Expression": Match.string_like_regexp(
                                    r"IF\(FILL\(cnt,0\) >= 50.*"
                                )
                            }
                        )
                    ]
                )
            }
        ),
    )
