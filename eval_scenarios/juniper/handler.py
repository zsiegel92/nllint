from eval_scenarios.transport import publish_batch
from eval_scenarios.juniper.values import size_for_juniper


def request_export(account: str, raw: str) -> tuple[str, int]:
    size = size_for_juniper(raw)
    return publish_batch(account, size)
