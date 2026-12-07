from eval_scenarios.transport import publish_batch
from eval_scenarios.elm.values import size_for_elm


def request_export(account: str, raw: str) -> tuple[str, int]:
    size = size_for_elm(raw)
    return publish_batch(account, size)
