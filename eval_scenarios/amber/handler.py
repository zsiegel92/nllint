from eval_scenarios.transport import publish_batch
from eval_scenarios.amber.values import size_for_amber


def request_export(account: str, raw: str) -> tuple[str, int]:
    size = size_for_amber(raw)
    return publish_batch(account, size)
