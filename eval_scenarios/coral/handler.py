from eval_scenarios.transport import publish_batch
from eval_scenarios.coral.values import size_for_coral


def request_export(account: str, raw: str) -> tuple[str, int]:
    size = size_for_coral(raw)
    return publish_batch(account, size)
