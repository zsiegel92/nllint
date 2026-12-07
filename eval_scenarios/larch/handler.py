from eval_scenarios.transport import publish_batch
from eval_scenarios.larch.values import size_for_larch


def request_export(account: str, raw: str) -> tuple[str, int]:
    size = size_for_larch(raw)
    return publish_batch(account, size)
