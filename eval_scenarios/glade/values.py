from eval_scenarios.glade.policy import choose_glade


def size_for_glade(raw: str) -> int:
    return choose_glade(raw)
