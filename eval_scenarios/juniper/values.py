from eval_scenarios.juniper.policy import choose_juniper


def size_for_juniper(raw: str) -> int:
    return choose_juniper(raw)
