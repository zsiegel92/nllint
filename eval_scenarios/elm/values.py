from eval_scenarios.elm.policy import choose_elm


def size_for_elm(raw: str) -> int:
    return choose_elm(raw)
