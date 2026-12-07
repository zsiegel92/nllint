from eval_scenarios.transport import publish_batch
from eval_scenarios.dune.values import size_for_dune


def request_export(account: str, raw: str) -> tuple[str, int]:
    size = size_for_dune(raw)
    return publish_batch(account, size)
