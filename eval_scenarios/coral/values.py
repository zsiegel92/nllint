from eval_scenarios.coral.policy import choose_coral


def size_for_coral(raw: str) -> int:
    return choose_coral(raw)
