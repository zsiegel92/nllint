from eval_scenarios.transport import publish_batch
from eval_scenarios.iris.values import size_for_iris


def request_export(account: str, raw: str) -> tuple[str, int]:
    size = size_for_iris(raw)
    return publish_batch(account, size)
