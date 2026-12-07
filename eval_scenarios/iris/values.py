from eval_scenarios.iris.policy import choose_iris


def size_for_iris(raw: str) -> int:
    return choose_iris(raw)
