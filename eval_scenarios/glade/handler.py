from eval_scenarios.transport import publish_batch
from eval_scenarios.glade.values import size_for_glade


def request_export(account: str, raw: str) -> tuple[str, int]:
    size = size_for_glade(raw)
    return publish_batch(account, size)
