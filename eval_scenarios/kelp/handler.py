from eval_scenarios.transport import publish_batch
from eval_scenarios.kelp.values import size_for_kelp


def request_export(account: str, raw: str) -> tuple[str, int]:
    size = size_for_kelp(raw)
    return publish_batch(account, size)
