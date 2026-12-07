from eval_scenarios.transport import publish_batch
from eval_scenarios.birch.values import size_for_birch


def request_export(account: str, raw: str) -> tuple[str, int]:
    size = size_for_birch(raw)
    return publish_batch(account, size)
