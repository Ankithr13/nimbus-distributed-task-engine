import json

from botocore.exceptions import BotoCoreError, ClientError

from .domain import canonical, valid_id


def envelope(job_id):
    return canonical({"version": 1, "jobId": job_id}).decode("ascii")


def message_job_id(body):
    try:
        item = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        return None
    if (isinstance(item, dict) and item.keys() == {"version", "jobId"}
            and type(item["version"]) is int and item["version"] == 1 and valid_id(item["jobId"])):
        return item["jobId"]
    return None


class QueueMonitor:
    def __init__(self, client, source_url, dead_letter_url):
        self.client = client
        self.source_url = source_url
        self.dead_letter_url = dead_letter_url

    def _depth(self, url):
        names = {"visible": "ApproximateNumberOfMessages", "inFlight": "ApproximateNumberOfMessagesNotVisible",
                 "delayed": "ApproximateNumberOfMessagesDelayed"}
        try:
            response = self.client.get_queue_attributes(QueueUrl=url, AttributeNames=list(names.values()))
        except (BotoCoreError, ClientError):
            return None
        attributes = response.get("Attributes", {})
        counts = {}
        for key, name in names.items():
            raw = attributes.get(name, "")
            counts[key] = int(raw) if raw.isdecimal() else None
        return counts

    def snapshot(self):
        return {"work": self._depth(self.source_url), "deadLetter": self._depth(self.dead_letter_url)}


class Queue:
    def __init__(self, client, url):
        self.client = client
        self.url = url

    def send(self, job_id):
        self.client.send_message(QueueUrl=self.url, MessageBody=envelope(job_id))

    def receive(self, count=1, wait=2):
        return self.client.receive_message(
            QueueUrl=self.url, MaxNumberOfMessages=count, WaitTimeSeconds=wait,
            MessageSystemAttributeNames=["ApproximateReceiveCount"],
        ).get("Messages", [])

    def acknowledge(self, message):
        self.client.delete_message(QueueUrl=self.url, ReceiptHandle=message["ReceiptHandle"])
