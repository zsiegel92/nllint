from eval_scenarios.dune.policy import choose_dune


def size_for_dune(raw: str) -> int:
    return choose_dune(raw)
