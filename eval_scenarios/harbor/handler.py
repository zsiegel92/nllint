from eval_scenarios.transport import publish_batch
from eval_scenarios.harbor.values import size_for_harbor


def request_export(account: str, raw: str) -> tuple[str, int]:
    size = size_for_harbor(raw)
    return publish_batch(account, size)
