"""CloudWatch monitoring construct for WellApi apps.

Provides ``WellApiMonitoring`` — SNS topic + Discord forwarder lambda +
alarms for API Gateway 5XX/4XX, SQS message age, Lambda errors/timeouts.
"""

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
    body = json.dumps({"embeds": [embed]}).encode()
    req = urllib.request.Request(
        os.environ["DISCORD_WEBHOOK_URL"],
        data=body,
        headers={"Content-Type": "application/json"},
    )
    urllib.request.urlopen(req, timeout=10)
'''
